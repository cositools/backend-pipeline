# Instrument housekeeping files, one set per UTC day, from the per-APID HK telemetry:
#
#   csYYYYMMDDgct_gen_hk.fits   GCT_HK_HVPS         <- 0x0C6 adc0  hvps_qXY_{imon,vmon}_qQ_C
#                               GCT_HK_DIB          <- 0x0ED rm_hsk dibNN_temp
#   csYYYYMMDDacs_gen_hk.fits   DETECTOR_HK_ACS     <- 0x0EC sm_hsk scbS_sipmK_{v,i,t}
#   csYYYYMMDDbto_gen_hk.fits   BTO_HSK             <- 0x0D8 bto_op_hsk, packets of the BTO1 unit
#   csYYYYMMDDgct_cryo_hk.fits  DETECTOR_HK_CRYO    <- 0x0F3 compressed cryocooler phase samples,
#

from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import os
import re
import struct
import tarfile
import tempfile
import warnings
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

import numpy as np
from astropy.io import fits
from openpyxl import load_workbook

from sdcExceptions import CheckMode, EndOfData
from .sdc_tools import load
from . import fitsbase

_decoder = load("sdcDecodeCTM")
_BitReader, sdcDecodeCTM = _decoder._BitReader, _decoder.sdcDecodeCTM
sdcReadStreamCCSDS = load("sdcReadStreamCCSDS").sdcReadStreamCCSDS

log = logging.getLogger(__name__)

CREATOR = "cosi_auxiliary icd_hk"
GPS_TO_UNIX = 315964800 - 18
SUBSEC_HZ = 40_000_000
L0_HEADER = struct.Struct(">IHHIII")
COSI_IDENTIFIER = 0x434F5349
APIDS = {"hvps": 0x0C6, "dib": 0x0ED, "acs": 0x0EC, "bto": 0x0D8}
CRYO_APID = 0x0F3
N_DETECTORS = 16
DIB_NO_READING_C = 440.25   # DIB_TEMP conversion of raw 0


# CTM decoding and conversions

class Ctm:
    def __init__(self, path: Path | str):
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            self._rows = list(workbook["Telemetry"].iter_rows(min_col=1, max_col=15, values_only=True))
            self._conversions = {
                str(row[0]).strip(): row
                for row in workbook["Conversions"].iter_rows(min_row=2, values_only=True)
                if row[0]
            }
        finally:
            workbook.close()
        self._starts = {
            str(row[0]).strip(): index
            for index, row in enumerate(self._rows)
            if row[0] is not None and str(row[0]).strip()
        }
        self._order = sorted(self._starts.values())
        self._decoders: dict[int, tuple[sdcDecodeCTM, dict[str, str]]] = {}
        self.path = str(path)
        self.out_of_domain: dict[str, int] = defaultdict(int)

    def _block(self, name: str):
        start = self._starts[name]
        end = min((index for index in self._order if index > start), default=len(self._rows))
        return self._rows[start:end]

    def _telemetry_rows(self, apid: int) -> list:
        pending = [f"apid_0x{apid:03X}"]
        selected = set()
        rows = []
        while pending:
            name = pending.pop()
            if name in selected:
                continue
            if name not in self._starts:
                raise ValueError(f"CTM telemetry block {name!r} is missing")
            selected.add(name)
            block = self._block(name)
            rows.extend(block)
            for row in block:
                if str(row[2] or "").strip() == "ref" and row[7]:
                    pending.append(str(row[7]).strip())
        return rows

    def decoder(self, apid: int):
        if apid not in self._decoders:
            rows = self._telemetry_rows(apid)
            conversions = {str(row[1]): str(row[14]).strip() for row in rows if row[1] and row[14]}
            with tempfile.TemporaryDirectory() as directory:
                csv_path = Path(directory) / f"apid_0x{apid:03X}.csv"
                with csv_path.open("w", newline="", encoding="cp1252") as handle:
                    csv.writer(handle).writerows(rows)
                self._decoders[apid] = (sdcDecodeCTM(str(csv_path)), conversions)
        return self._decoders[apid]

    def convert(self, conversion: str, raw):
        row = self._conversions[conversion]
        expression = row[4]
        coefficients = row[5:10]
        if expression:
            try:
                return eval(str(expression), {"math": math, "x": raw, "__builtins__": {}})
            except (ValueError, ZeroDivisionError):
                self.out_of_domain[conversion] += 1
                return math.nan
        return sum((c or 0) * raw ** k for k, c in enumerate(coefficients))


def _payloads(path: Path):
    if path.name.endswith((".tar.gz", ".tgz")):
        with tarfile.open(path) as archive:
            for member in sorted(archive.getmembers(), key=lambda m: m.name):
                if member.isfile() and member.name.endswith((".bin", ".dat")):
                    yield member.name, archive.extractfile(member).read()
    else:
        yield path.name, path.read_bytes()


def _strip_l0_header(data):
    view = memoryview(data)
    if len(view) >= L0_HEADER.size and L0_HEADER.unpack_from(view)[0] == COSI_IDENTIFIER:
        view = view[L0_HEADER.size:-2]
    return view


def _map_files(worker, paths, workers: int | None = None, max_workers: int | None = None) -> list:
    paths = [str(path) for path in paths]
    if not workers:
        workers = min(len(paths), os.cpu_count() or 1)
        if max_workers:
            workers = min(workers, max_workers)
    if workers > 1 and len(paths) > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(worker, paths))
    return [worker(path) for path in paths]


def _report_early_times(apid: int, count: int, what: str = "packets") -> None:
    if count:
        print(f"[icd_hk] APID 0x{apid:03X}: dropped {count} {what} with a time before 2025-01-01")


def read_packets(paths, apid: int):
    for path in paths:
        for name, data in _payloads(Path(path)):
            stream = sdcReadStreamCCSDS(_strip_l0_header(data), streamingFormat=True, sequenceCheck=CheckMode.NONE)
            try:
                for packet in stream.packets():
                    if packet.apid != apid or len(packet.data) < 8:
                        continue
                    seconds, subseconds = struct.unpack_from(">II", packet.data)
                    yield seconds + subseconds / SUBSEC_HZ + GPS_TO_UNIX, packet.data
            except EndOfData:
                log.warning("instr_hk.truncated_capture", extra={"file": name})


@dataclass
class Series:
    # Converted samples of one APID, sorted by time, duplicates removed.
    time: np.ndarray                 # Unix seconds
    values: dict[str, np.ndarray]    # "<block>.<field>" or "bto_id" -> converted values


def decode_reference(paths, apid: int, ctm: Ctm, fields: dict[str, list[str]]) -> Series:
    # Per-packet decoding with sdcDecodeCTM
    decoder, conversions = ctm.decoder(apid)
    message = decoder.messages[f"apid_0x{apid:03X}"]
    samples: dict[float, dict] = {}
    invalid_time = 0
    for t, data in read_packets(paths, apid):
        if t < fitsbase.MISSION_EPOCH_UNIX:
            invalid_time += 1  
            continue
        if t in samples:
            continue   # the same packet in overlapping captures
        decoded = decoder._decodeFields(message, _BitReader(data))
        if "_truncated" in decoded:
            raise ValueError(f"APID 0x{apid:03X} packet at {t} truncated at {decoded['_truncated']}")
        row = {}
        if "bto_id" in decoded:
            row["bto_id"] = decoded["bto_id"]
        for block, names in fields.items():
            for name in names:
                raw = decoded[block][name]
                conversion = conversions.get(name)
                row[f"{block}.{name}"] = ctm.convert(conversion, raw) if conversion else raw
        samples[t] = row
    if invalid_time:
        log.warning("instr_hk.invalid_packet_time", extra={"apid": hex(apid), "packets": invalid_time})
    _report_early_times(apid, invalid_time)
    times = np.array(sorted(samples), dtype=np.float64)
    keys = next(iter(samples.values())).keys() if samples else []
    return Series(time=times, values={key: np.array([samples[t][key] for t in times]) for key in keys})


# Fast decoding: fixed bit layout from the CTM, numpy extraction, parallel file reading

@dataclass(frozen=True)
class Slot:
    bit: int            # offset from the start of the packet data (secondary header)
    nbits: int
    signed: bool
    enum: dict | None   # raw -> name for enum fields


def field_layout(ctm: Ctm, apid: int) -> dict[str, Slot]:
    decoder, _ = ctm.decoder(apid)
    slots: dict[str, Slot] = {}

    def walk(fields, offset, prefix):
        for field in fields:
            if offset is None:
                return None
            if field.type == "ref":
                if field.nameReference in decoder.messages:
                    offset = walk(decoder.messages[field.nameReference], offset, prefix + (field.name,))
                continue
            if field.type == "bytes":
                if not (field.isFixed and field.lengthMaximum):
                    return None
                offset += 8 * field.lengthMaximum
                continue
            count = field.lengthMaximum if (field.lengthMaximum and field.isFixed) else 1
            if field.type == "enum":
                width = decoder._enumBits(field)
            elif field.type in ("f", "d"):
                width = field.nBits or (64 if field.type == "d" else 32)
            else:
                width = field.nBits or 1
            if count == 1 and field.type in ("u", "s", "bool", "enum"):
                key = ".".join(prefix[-1:] + (field.name,)) if prefix else field.name
                enum = dict(field.valuesEnum) if field.type == "enum" else None
                slots[key] = Slot(offset, width, field.type == "s", enum)
            offset += width * count
        return offset

    walk(decoder.messages[f"apid_0x{apid:03X}"], 0, ())
    return slots


def _split_capture(data, apid: int):
    # Packet data (after the 6-byte primary header) of one APID in a capture, and a truncation flag.
    view = _strip_l0_header(data)
    packets = []
    offset = 0
    while offset + 6 <= len(view):
        word0, _, length = struct.unpack_from(">HHH", view, offset)
        end = offset + 7 + length
        if end > len(view):
            return packets, True
        if (word0 & 0x7FF) == apid:
            packets.append(bytes(view[offset + 6:end]))
        offset = end
    return packets, False


def _read_file(path: str, apid: int):
    # Worker: all packets of the APID in one input file
    packets = []
    truncated = 0
    for _name, data in _payloads(Path(path)):
        found, cut = _split_capture(data, apid)
        packets += found
        truncated += cut
    if not packets:
        return np.zeros((0, 0), np.uint8), np.zeros(0, np.int64), truncated
    lengths = np.fromiter((len(packet) for packet in packets), np.int64, len(packets))
    width = int(lengths.max())
    if (lengths == width).all():
        matrix = np.frombuffer(b"".join(packets), np.uint8).reshape(len(packets), width)
    else:
        matrix = np.zeros((len(packets), width), np.uint8)
        for row, packet in enumerate(packets):
            matrix[row, :len(packet)] = np.frombuffer(packet, np.uint8)
    return matrix, lengths, truncated


def _extract(matrix: np.ndarray, slot: Slot) -> np.ndarray:
    first = slot.bit // 8
    last = (slot.bit + slot.nbits - 1) // 8
    value = np.zeros(len(matrix), np.uint64)
    for column in range(first, last + 1):
        value = (value << np.uint64(8)) | matrix[:, column].astype(np.uint64)
    value >>= np.uint64((last + 1) * 8 - (slot.bit + slot.nbits))
    value &= np.uint64((1 << slot.nbits) - 1)
    out = value.astype(np.int64)
    if slot.signed:
        out = np.where(out >= (1 << (slot.nbits - 1)), out - (1 << slot.nbits), out)
    return out


def _join_files(parts, apid: int, needed_bytes: int):
    # One packet matrix from the per-file matrices
    truncated = sum(cut for _, _, cut in parts)
    if truncated:
        log.warning("instr_hk.truncated_capture", extra={"apid": hex(apid), "captures": truncated})
    matrices = []
    short = 0
    for matrix, lengths, _ in parts:
        keep = lengths >= needed_bytes   # the reference decoder rejects truncated packets as well
        short += int((~keep).sum())
        if keep.any():
            matrices.append(matrix[keep])
    if short:
        print(f"[icd_hk] APID 0x{apid:03X}: dropped {short} packets shorter than the {needed_bytes} bytes the fields need")
    if not matrices:
        return None
    width = max(matrix.shape[1] for matrix in matrices)
    return np.concatenate([np.pad(matrix, ((0, 0), (0, width - matrix.shape[1]))) for matrix in matrices])


def _packet_times(matrix: np.ndarray) -> np.ndarray:
    # Unix time from the secondary header (GPS seconds, 40 MHz subseconds)
    seconds = _extract(matrix, Slot(0, 32, False, None))
    subseconds = _extract(matrix, Slot(32, 32, False, None))
    return (seconds + subseconds / SUBSEC_HZ + GPS_TO_UNIX).astype(np.float64)


def _valid_rows_in_time_order(times: np.ndarray, apid: int) -> np.ndarray:
    valid = times >= fitsbase.MISSION_EPOCH_UNIX
    _report_early_times(apid, int((~valid).sum()))
    index = np.flatnonzero(valid)
    _, first = np.unique(times[index], return_index=True)
    keep = index[np.sort(first)]
    return keep[np.argsort(times[keep], kind="stable")]


def _convert(raw: np.ndarray, conversion: str | None, ctm: Ctm) -> np.ndarray:
    if not conversion:
        return raw
    # Convert each distinct raw value once
    uniques, inverse = np.unique(raw, return_inverse=True)
    converted = np.array([ctm.convert(conversion, int(value)) for value in uniques], dtype=np.float64)
    return converted[inverse]


def decode_fast(paths, apid: int, ctm: Ctm, fields: dict[str, list[str]], workers: int | None = None) -> Series:
    _, conversions = ctm.decoder(apid)
    layout = field_layout(ctm, apid)
    wanted = [(f"{block}.{name}", name) for block, names in fields.items() for name in names]
    missing = [key for key, _ in wanted if key not in layout]
    if missing:
        raise ValueError(f"APID 0x{apid:03X}: fields without a fixed bit position: {missing[:5]}")
    needed_bytes = (max(layout[key].bit + layout[key].nbits for key, _ in wanted) + 7) // 8

    parts = _map_files(partial(_read_file, apid=apid), paths, workers)
    matrix = _join_files(parts, apid, needed_bytes)
    if matrix is None:
        return Series(np.zeros(0), {})
    times = _packet_times(matrix)
    keep = _valid_rows_in_time_order(times, apid)
    matrix = matrix[keep]
    times = times[keep]

    values = {}
    for key, name in wanted:
        values[key] = _convert(_extract(matrix, layout[key]), conversions.get(name), ctm)
    if "bto_id" in layout:
        slot = layout["bto_id"]
        raw = _extract(matrix, slot)
        values["bto_id"] = np.array([slot.enum.get(int(r), f"UNKNOWN(0x{int(r):X})") for r in raw])
    return Series(time=times, values=values)


CRYO_TICK_HZ = 40_000_000
CRYO_WORKERS = 3    


def _rice_deltas(payload: bytes, k: int, count: int):
    if not payload:
        return ([], 0) if count == 0 else None
    bits = format(int.from_bytes(payload, "big"), f"0{len(payload) * 8}b")
    pos = 0
    values = []
    for _ in range(count):
        stop = bits.find("0", pos)
        if stop < 0:
            return None
        quotient = stop - pos
        pos = stop + 1
        if pos + k > len(bits):
            return None
        remainder = int(bits[pos:pos + k], 2) if k else 0
        pos += k
        value = (quotient << k) | remainder
        values.append((value >> 1) ^ -(value & 1))
    return values, len(bits) - pos


def _cryo_stream(chunk: bytes, ref: int, min_delta: int):
    # Tick values (since the PPS) of one stream
    if len(chunk) < 10:
        return None
    num_px, first, word = struct.unpack_from(">IIH", chunk)
    k = word >> 11
    count = word & 0x7FF
    decoded = _rice_deltas(chunk[10:], k, count)
    if decoded is None:
        return None
    delta_of_deltas, unused_bits = decoded
    normalised = np.cumsum(np.array([first] + delta_of_deltas, dtype=np.int64))
    if len(normalised) != num_px or unused_bits >= 8 or normalised.min() != 0:
        return None
    return ref + np.concatenate([[0], np.cumsum(normalised + min_delta)])


def _cryo_file(path: str):
    # Worker: (GPS second of the PPS starting each sample's second, ticks) of one input file.
    seconds = []
    ticks = []
    bad_streams = 0
    bad_packets = 0
    for _name, data in _payloads(Path(path)):
        packets, _ = _split_capture(data, CRYO_APID)
        for packet in packets:
            try:
                seconds_count = packet[8]
                pps_time = struct.unpack_from(">I", packet, 9)[0]
                offset = 13
                for _ in range(seconds_count):
                    pps_time += packet[offset]
                    offset += 1
                    for _stream in range(2):   # even and odd edges
                        ref, min_delta, length = struct.unpack_from(">IIH", packet, offset)
                        offset += 10
                        edges = _cryo_stream(packet[offset:offset + length], ref, min_delta)
                        offset += length
                        if edges is None:
                            bad_streams += 1
                            continue
                        seconds.append(np.full(len(edges), pps_time - 1, np.int64))   # samples precede the PPS
                        ticks.append(edges)
                if len(packet) - offset > 1:
                    raise ValueError("bytes left after the last second")
            except (struct.error, IndexError, ValueError):
                bad_packets += 1
    if not seconds:
        return np.zeros(0, np.uint64), bad_streams, bad_packets
    # One sortable key per edge: second in the high 32 bits, ticks in the low 32
    key = (np.concatenate(seconds).astype(np.uint64) << np.uint64(32)) | np.concatenate(ticks).astype(np.uint64)
    return key, bad_streams, bad_packets


def decode_cryo(paths, workers: int | None = None) -> Series:
    # All 60 Hz edges in the 0x0F3 inputs, time ordered and de-duplicated.
    parts = _map_files(_cryo_file, paths, workers, max_workers=CRYO_WORKERS)
    bad_streams = sum(bad for _, bad, _ in parts)
    bad_packets = sum(bad for _, _, bad in parts)
    if bad_streams or bad_packets:
        print(f"[icd_hk] APID 0x{CRYO_APID:03X}: dropped {bad_streams} streams and {bad_packets} packets "
              "that do not decode per FSW_010")
    keys = np.concatenate([key for key, _, _ in parts]) if parts else np.zeros(0, np.uint64)
    del parts
    keys = np.unique(keys)   # time order; drops edges seen in overlapping captures
    unix = ((keys >> np.uint64(32)).astype(np.int64) + GPS_TO_UNIX).astype(np.float64)
    ticks = (keys & np.uint64(0xFFFFFFFF)).astype(np.int64)
    del keys
    valid = unix >= fitsbase.MISSION_EPOCH_UNIX
    _report_early_times(CRYO_APID, int((~valid).sum()), "edges")
    return Series(time=unix[valid], values={"phase": ticks[valid] / CRYO_TICK_HZ})


ICD_HEADERS = json.loads(Path(__file__).with_name("housekeeping_headers.json").read_text())


@dataclass
class Column:
    name: str
    fmt: str     # FITS type letter: B, I, J, E or D
    unit: str
    array: np.ndarray


@dataclass
class Extension:
    extname: str
    instrume: str
    time_unix: np.ndarray
    columns: list[Column]
    timedel: float | None = None     # default: smallest spacing of TIME (ICD 6.1 i)


def _hvps_board(quad: int) -> str:
    return "q01" if quad < 2 else "q23"


def hvps_fields():
    names = []
    for quad in range(4):
        board = _hvps_board(quad)
        for channel in range(4):
            names += [f"hvps_{board}_imon_q{quad}_{channel}", f"hvps_{board}_vmon_q{quad}_{channel}"]
    return {"adc0": names}


def hvps_extension(series: Series) -> Extension:
    columns = []
    for det in range(N_DETECTORS):
        quad, channel = divmod(det, 4)
        field = f"adc0.hvps_{_hvps_board(quad)}_{{}}_q{quad}_{channel}"
        columns += [
            Column(f"DET{det}_I_HVPS", "E", "nA", series.values[field.format("imon")]),
            Column(f"DET{det}_V_HVPS", "E", "V", series.values[field.format("vmon")]),
        ]
    return Extension("GCT_HK_HVPS", "GCT", series.time, columns)


def dib_fields():
    return {"rm_hsk": [f"dib{dib:02d}_temp" for dib in range(32)]}


def dib_detectors(strip_map: Path | str) -> dict[int, list[int]]:
    # Detector -> DIB numbers, from the strip map (DIB n reads read-out IDs 64n..64n+63).
    blocks: dict[int, set[int]] = defaultdict(set)
    for line in Path(strip_map).read_text().splitlines():
        parts = line.split()
        if len(parts) < 4 or not parts[0].isdigit():
            continue
        readout_id = int(parts[0])
        det = int(parts[1])
        if readout_id < 32 * 64:
            blocks[readout_id // 64].add(det)
    mapping: dict[int, list[int]] = defaultdict(list)
    for block, dets in sorted(blocks.items()):
        if len(dets) != 1:
            raise ValueError(f"read-out block {block} spans detectors {sorted(dets)}")
        mapping[dets.pop()].append(block)
    return dict(mapping)


def dib_extension(series: Series, det_dibs: dict[int, list[int]]) -> Extension:
    columns = []
    for det in range(N_DETECTORS):
        dibs = det_dibs.get(det, [])
        if not dibs:
            raise ValueError(f"no DIB found for detector {det} in the strip map")
        # raw 0 (converts to 440.25 C) means the DIB did not report: NaN, and the mean uses the other DIB
        stack = np.array([series.values[f"rm_hsk.dib{dib:02d}_temp"] for dib in dibs], dtype=np.float64)
        stack[np.isclose(stack, DIB_NO_READING_C)] = np.nan
        with np.errstate(invalid="ignore"), warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            temps = np.nanmean(stack, axis=0)
        columns.append(Column(f"DET{det}_DIB_TEMP", "E", "C", temps))
    return Extension("GCT_HK_DIB", "GCT", series.time, columns)


def acs_fields():
    return {"sm_hsk": [f"scb{scb}_sipm{sipm}_{q}" for scb in range(3) for sipm in range(8) for q in "vit"]}


def acs_extension(series: Series) -> Extension:
    columns = []
    for scb in range(3):
        for sipm in range(8):
            base = f"sm_hsk.scb{scb}_sipm{sipm}"
            name = f"SCB{scb}_SIPM{sipm}"
            columns += [
                Column(f"{name}_V", "E", "V", series.values[f"{base}_v"]),
                Column(f"{name}_I", "E", "nA", series.values[f"{base}_i"] * 1e9),
                Column(f"{name}_T", "E", "C", series.values[f"{base}_t"]),
            ]
    return Extension("DETECTOR_HK_ACS", "ACS", series.time, columns)


# ICD column, FITS type, unit, CTM field
BTO_COLUMNS = (
    ("BTO_MODE", "B", "", "bto_mode"),
    ("UPTIME_TICKS", "J", "", "uptime_ticks"),
    ("LAST_GRB_TIME", "D", "s", "last_grb_time"),
    ("LAST_GRB_ID", "J", "", "last_grb_id"),
    ("ZERO_CROSSING_COUNT", "I", "", "zero_crossing_count"),
    ("SUPPER_UPPER_COUNT", "I", "", "supper_upper_count"),
    ("TEMP_EXT", "E", "C", "temp_ext"),   
    ("TEMP_DET_1", "E", "C", "temp_det_1"),
    ("TEMP_DET_2", "E", "C", "temp_det_2"),
    ("AB1_VMON_10V_P", "E", "V", "ab1_vmon_10V_p"),
    ("AB1_VMON_10V_N", "E", "V", "ab1_vmon_10V_n"),
    ("AB2_VMON_10V_P", "E", "V", "ab2_vmon_10V_p"),
    ("AB2_VMON_10V_N", "E", "V", "ab2_vmon_10V_n"),
    ("DB1_IMON_5V", "E", "mA", "db1_imon_5V"),
    ("DB2_IMON_5V", "E", "mA", "db2_imon_5V"),
)
BTO_HSK_UNIT = "BTO1"   # CTM bto_id of the unit that reports both detectors and boards


def bto_fields():
    return {"bto_op_hsk": [field for _, _, _, field in BTO_COLUMNS]}


def bto_extension(series: Series) -> Extension | None:
    selected = series.values["bto_id"] == BTO_HSK_UNIT
    other_units = int((~selected).sum())
    if other_units:
        print(f"[icd_hk] BTO_HSK: {other_units} packets of other units not written (no ICD columns)")
    if not selected.any():
        return None
    print("[icd_hk] BTO_HSK: TEMP_EXT written with unit C (ICD), but the values are raw ADC counts")
    columns = [
        Column(name, fmt, unit, series.values[f"bto_op_hsk.{field}"][selected])
        for name, fmt, unit, field in BTO_COLUMNS
    ]
    return Extension("BTO_HSK", "BTO", series.time[selected], columns)


def cryo_extension(series: Series) -> Extension:
    column = Column("CRYO_PHASE", "D", "s", series.values["phase"])
    return Extension("DETECTOR_HK_CRYO", "GCT", series.time, [column], timedel=1.0)


# FITS writing
_DTYPE = {"B": np.uint8, "I": np.int16, "J": np.int32, "E": np.float32, "D": np.float64}
_STRUCTURAL = re.compile(r"^(SIMPLE|BITPIX|NAXIS\d*|EXTEND|XTENSION|PCOUNT|GCOUNT|TFIELDS|"
                         r"(TTYPE|TFORM|TUNIT)\d+)$")


def _mission_time(unix_time) -> np.ndarray:
    return np.asarray(unix_time, dtype=np.float64) - fitsbase.MISSION_EPOCH_UNIX


def _icd_extension(kind: str, ext: Extension) -> dict:
    # The ICD layout of one extension, checked against the columns we write
    layout = ICD_HEADERS[kind]["extensions"][ext.extname]
    icd_names = [column["ttype"] for column in layout["columns"]]
    our_names = ["TIME"] + [column.name for column in ext.columns]
    if icd_names != our_names:
        raise ValueError(f"{ext.extname}: columns differ from the ICD: {our_names} vs {icd_names}")
    for column, icd_column in zip(ext.columns, layout["columns"][1:]):
        if icd_column["tform"][-1] != column.fmt:
            raise ValueError(f"{ext.extname}.{column.name}: type {column.fmt}, ICD TFORM {icd_column['tform']}")
    return layout


def _fits_column(column: Column, icd_column: dict) -> fits.Column:
    dtype = _DTYPE[column.fmt]
    if column.fmt in ("I", "J"):
        values = np.asarray(column.array).astype(np.int64)
        wrapped = int((values > np.iinfo(dtype).max).sum())
        if wrapped:
            print(f"[icd_hk] {column.name}: {wrapped} values above {np.iinfo(dtype).max} "
                  f"wrapped negative (ICD TFORM {icd_column['tform']}, no TZERO)")
        array = values.astype(dtype)   # keeps the low bits, so large values wrap
    else:
        array = np.asarray(column.array, dtype=dtype)
    unit = None
    if "tunit" in icd_column:
        unit = column.unit or " "   # the ICD lists a TUNIT card, even an empty one
    return fits.Column(name=column.name, format=icd_column["tform"], unit=unit, array=array)


def _apply_icd_keywords(header: fits.Header, keywords: list) -> None:
    # Put the ICD keywords last, in ICD order with the ICD comments.
    cards = []
    placed = set()
    for key, comment in keywords:
        if key in placed:
            continue   # the BTO table lists CREATOR twice
        if key in ("CHECKSUM", "DATASUM"):
            header[key] = "0" * 16 if key == "CHECKSUM" else "0"
        if key not in header:
            raise ValueError(f"ICD keyword {key} is not set")
        cards.append((key, header[key], comment))
        placed.add(key)
    extra = [card.keyword for card in header.cards
             if card.keyword not in placed and not _STRUCTURAL.match(card.keyword)]
    if extra:
        raise ValueError(f"keywords not in the ICD table: {extra}")
    for key, _, _ in cards:
        del header[key]
    for card in cards:
        header.append(card)


def _extension_hdu(kind: str, ext: Extension, obs_id: str, seqpnum: int) -> fits.BinTableHDU:
    layout = _icd_extension(kind, ext)
    t = _mission_time(ext.time_unix)
    time_column = layout["columns"][0]
    columns = [fits.Column(name="TIME", format=time_column["tform"], unit=time_column["tunit"], array=t)]
    columns += [_fits_column(column, icd_column) for column, icd_column in zip(ext.columns, layout["columns"][1:])]
    table = fits.BinTableHDU.from_columns(columns, name=ext.extname)

    header = table.header
    for number, icd_column in enumerate(layout["columns"], start=1):
        header.comments[f"TTYPE{number}"] = icd_column["ttype_comment"]
        header.comments[f"TFORM{number}"] = icd_column["tform_comment"]
        if "tunit" in icd_column:
            header.comments[f"TUNIT{number}"] = icd_column["tunit_comment"]
    fitsbase.add_identity(header, instrume=ext.instrume, obs_id=obs_id,
                          date_obs=fitsbase.mission_to_iso(float(t.min())),
                          date_end=fitsbase.mission_to_iso(float(t.max())))
    header["CREATOR"] = CREATOR
    header["OBSERVER"] = fitsbase.OBSERVER
    if ext.timedel is not None:
        timedel = ext.timedel
    elif len(t) > 1:
        timedel = float(np.min(np.diff(np.sort(t))))
    else:
        timedel = 1.0
    fitsbase.add_timing(header, tstart=float(t.min()), tstop=float(t.max()), timedel=round(timedel, 6))
    header["HDUCLASS"] = fitsbase.HDUCLASS
    header["HDUCLAS1"] = fitsbase.HDUCLAS1
    header["HDUCLAS2"] = fitsbase.HK_HDUCLAS2
    fitsbase.add_processing(header, seqpnum=seqpnum)
    header["TLM2FITS"] = fitsbase.TLM2FITS
    _apply_icd_keywords(header, layout["keywords"])
    return table


def write_hk_file(path: Path, kind: str, obs_id: str, instrume: str, extensions: list[Extension],
                  seqpnum: int = 1, verify: bool = True) -> Path:
    layout = ICD_HEADERS[kind]
    all_times = np.concatenate([_mission_time(ext.time_unix) for ext in extensions])
    primary = fits.PrimaryHDU()
    fitsbase.add_identity(primary.header, instrume=instrume, obs_id=obs_id,
                          date_obs=fitsbase.mission_to_iso(float(all_times.min())),
                          date_end=fitsbase.mission_to_iso(float(all_times.max())))
    primary.header["CREATOR"] = CREATOR
    _apply_icd_keywords(primary.header, layout["primary"])
    hdus = [primary] + [_extension_hdu(kind, ext, obs_id, seqpnum) for ext in extensions]
    return fitsbase.write_verified(fits.HDUList(hdus), path, verify=verify,
                                   preserve_checksum_comments=True)


def hk_name(obs_id: str, kind: str) -> str:
    return f"cs{obs_id}{kind}_hk.fits"


def _by_day(series: Series) -> dict[str, np.ndarray]:
    day_index = np.floor(np.asarray(series.time, dtype=np.float64) / 86400.0).astype(np.int64)
    return {
        datetime.fromtimestamp(int(day) * 86400, timezone.utc).strftime("%Y%m%d"): day_index == day
        for day in np.unique(day_index)
    }


def _subset(series: Series, mask: np.ndarray) -> Series:
    return Series(series.time[mask], {key: values[mask] for key, values in series.values.items()})


# File sets (daily, and cut to an event window)
DAILY_KINDS = ("gct_gen", "acs_gen", "bto_gen", "gct_cryo")
EVENT_KINDS = ("gct_gen", "gct_cryo", "acs_gen")
_KIND_SERIES = {"gct_gen": ("hvps", "dib"), "acs_gen": ("acs",), "bto_gen": ("bto",), "gct_cryo": ("cryo",)}


def decode_inputs(inputs: dict[str, list[Path]], ctm: Ctm, kinds=DAILY_KINDS, decode=decode_fast) -> dict[str, Series]:
    wanted = {name for kind in kinds for name in _KIND_SERIES[kind]}
    field_lists = {"hvps": hvps_fields, "dib": dib_fields, "acs": acs_fields, "bto": bto_fields}
    series = {}
    for name, fields in field_lists.items():
        if name in wanted and inputs.get(name):
            series[name] = decode(inputs[name], APIDS[name], ctm, fields())
            log.info("instr_hk.decoded", extra={"apid": hex(APIDS[name]), "samples": len(series[name].time)})
    if "cryo" in wanted and inputs.get("cryo"):
        series["cryo"] = decode_cryo(inputs["cryo"])
        log.info("instr_hk.decoded", extra={"apid": hex(CRYO_APID), "samples": len(series["cryo"].time)})
    return series


def _report_conversions(ctm: Ctm) -> None:
    print(f"[icd_hk] raw counts converted with the Conversions sheet of {Path(ctm.path).name}")
    if ctm.out_of_domain:
        print(f"[icd_hk] raw values outside the conversion domain, written as NaN: {dict(ctm.out_of_domain)}")


@dataclass
class HkFile:
    instrume: str
    extensions: list[Extension]


def _file_for_kind(kind, parts, det_dibs) -> HkFile | str:
    # Choose the extensions for one product, or explain why it cannot be written.
    if kind == "gct_gen":
        extensions = []
        if "hvps" in parts:
            extensions.append(hvps_extension(parts["hvps"]))
        if "dib" in parts:
            extensions.append(dib_extension(parts["dib"], det_dibs))
        if not extensions:
            return "skipped: no 0x0C6 or 0x0ED data"
        if len(extensions) == 1:
            missing = "GCT_HK_DIB (no 0x0ED data)" if "hvps" in parts else "GCT_HK_HVPS (no 0x0C6 data)"
            print(f"[icd_hk] gct_gen written without {missing}")
        return HkFile("GCT", extensions)
    if kind == "acs_gen":
        if "acs" not in parts:
            return "skipped: no 0x0EC data"
        return HkFile("ACS", [acs_extension(parts["acs"])])
    if kind == "bto_gen":
        if "bto" not in parts:
            return "skipped: no 0x0D8 data"
        extension = bto_extension(parts["bto"])
        if extension is None:
            return f"skipped: no 0x0D8 {BTO_HSK_UNIT} packets"
        return HkFile("BTO", [extension])
    if kind == "gct_cryo":
        if "cryo" not in parts:
            return "skipped: no 0x0F3 data"
        return HkFile("GCT", [cryo_extension(parts["cryo"])])
    raise ValueError(f"Unknown housekeeping product: {kind}")


def write_set(parts: dict[str, Series], obs_id: str, root: Path, det_dibs, *,
              kinds=DAILY_KINDS, verify: bool = True) -> dict:
    # Write the requested HK file kinds from already selected samples; {file: path or skip reason}.
    report = {}
    for kind in DAILY_KINDS:
        if kind not in kinds:
            continue
        name = hk_name(obs_id, kind)
        hk_file = _file_for_kind(kind, parts, det_dibs)
        if isinstance(hk_file, str):
            report[name] = hk_file
            continue
        path = write_hk_file(Path(root) / name, kind, obs_id, hk_file.instrume, hk_file.extensions, verify=verify)
        report[name] = str(path)
    return report


def generate_daily_set(inputs: dict[str, list[Path]], ctm_path: Path | str, strip_map: Path | str,
                       out_root: Path | str, *, verify: bool = True, reference_decoder: bool = False) -> dict:
    # Write the ICD instrument HK files for every UTC day present in the inputs.
    ctm = Ctm(ctm_path)
    det_dibs = dib_detectors(strip_map)
    decode = decode_reference if reference_decoder else decode_fast
    series = decode_inputs(inputs, ctm, DAILY_KINDS, decode)
    _report_conversions(ctm)
    by_day = {name: _by_day(samples) for name, samples in series.items()}
    days = sorted({day for masks in by_day.values() for day in masks})
    report = {}
    for day in days:
        parts = {name: _subset(series[name], masks[day]) for name, masks in by_day.items() if day in masks}
        report[day] = write_set(parts, day, Path(out_root) / day / "auxil", det_dibs, verify=verify)
    return report


def _coverage_gaps(series: dict[str, Series], names, tstart: float, tstop: float) -> list[str]:
    # Streams that do not have samples on both sides of the window
    gaps = []
    for name in names:
        samples = series.get(name)
        if samples is None or not len(samples.time):
            gaps.append(f"{name}: no samples")
            continue
        start = float(np.min(samples.time))
        end = float(np.max(samples.time))
        if start > tstart or end < tstop:
            gaps.append(f"{name}: covers {start}-{end}, need {tstart}-{tstop} (Unix s)")
    return gaps


def generate_window_sets(inputs: dict[str, list[Path]], ctm_path: Path | str, strip_map: Path | str,
                         windows: dict[str, tuple[float, float, Path | str]], *, kinds=EVENT_KINDS,
                         require_coverage: bool = False, verify: bool = True) -> dict:
    # Cut the HK files of several event windows from one decode of the inputs.
    ctm = Ctm(ctm_path)
    det_dibs = dib_detectors(strip_map)
    series = decode_inputs(inputs, ctm, kinds)
    _report_conversions(ctm)
    required_series = sorted({name for kind in kinds for name in _KIND_SERIES[kind]})
    report = {}
    for obs_id, (tstart, tstop, out_dir) in windows.items():
        if require_coverage:
            gaps = _coverage_gaps(series, required_series, tstart, tstop)
            if gaps:
                report[obs_id] = {"pending": "; ".join(gaps)}
                continue
        parts = {}
        for name, samples in series.items():
            mask = (samples.time >= tstart) & (samples.time <= tstop)
            if mask.any():
                parts[name] = _subset(samples, mask)
        report[obs_id] = write_set(parts, obs_id, Path(out_dir), det_dibs, kinds=kinds, verify=verify)
    return report


INPUT_SUFFIXES = (".tar.gz", ".tgz", ".bin", ".dat")
L0_VERSION = re.compile(r"^(?P<stem>.+)_v(?P<version>\d{2})\.dat$", re.IGNORECASE)


def find_inputs(*folders: Path | str) -> dict[str, list[Path]]:
    # HK capture files per kind ("hvps", "dib", "acs", "bto", "cryo"), matched by APID in the name.
    inputs: dict[str, list[Path]] = {}
    for kind, apid in list(APIDS.items()) + [("cryo", CRYO_APID)]:
        tag = f"0x{apid:03x}"
        found = sorted(
            path for folder in folders for path in Path(folder).iterdir()
            if path.is_file() and tag in path.name.lower() and path.name.lower().endswith(INPUT_SUFFIXES)
        )
        latest: dict[str, Path] = {}
        latest_version: dict[str, int] = {}
        for path in found:
            match = L0_VERSION.match(path.name)
            if match is None:
                latest[path.name] = path   # a capture, not a versioned L0 file
                continue
            stem = match["stem"].lower()
            version = int(match["version"])
            if version > latest_version.get(stem, -1):
                latest[stem] = path
                latest_version[stem] = version
        inputs[kind] = sorted(latest.values())
    return inputs