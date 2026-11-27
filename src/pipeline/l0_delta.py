#############################################################################
# File    : l0_delta.py
# Author  : WingYeung Ma
# Version : 2026-11-25 - Initial version.
# Notes   : Reads and writes L0 files and finds the packets that are new since
#           the previous version of a file.
#############################################################################

#############################################################################
# Imports
#############################################################################

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from pipeline.burst_alert import gps_to_unix


#############################################################################
# Globals
#############################################################################

L0_HEADER = struct.Struct(">IHHIII")
COSI_IDENTIFIER = 0x434F5349
CRC_POLYNOMIAL = 0x1021
CRC_INITIAL = 0xFFFF
VERSION_PATTERN = re.compile(r"^(?P<stem>.+)_v(?P<version>\d{2})\.dat$", re.IGNORECASE)

DEFAULT_MAX_GAP_S = 60


#############################################################################
# L0 File Information
#############################################################################

@dataclass
class L0File:
    spacecraft_id: int
    apid: int
    packets: list = field(default_factory=list)
    utc_offset: int = 0


#############################################################################
# L0 Reading and Writing
#############################################################################

def crc_ccitt(data: bytes) -> int:
    crc = CRC_INITIAL
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            high_bit_set = crc & 0x8000
            crc <<= 1
            if high_bit_set:
                crc ^= CRC_POLYNOMIAL
            crc &= 0xFFFF
    return crc


def read_l0(path: str | Path) -> L0File:
    path = Path(path)
    data = path.read_bytes()
    if len(data) < L0_HEADER.size + 2:
        raise ValueError(f"{path.name}: too short for an L0 file")
    identifier, spacecraft_id, apid, first_packet_utc, _, packet_count = L0_HEADER.unpack_from(data)
    if identifier != COSI_IDENTIFIER:
        raise ValueError(f"{path.name}: not an L0 file (identifier {identifier:#x})")
    if crc_ccitt(data) != 0:
        raise ValueError(f"{path.name}: CRC check failed")

    packets = []
    packet_offset = L0_HEADER.size
    packets_end = len(data) - 2
    while packet_offset < packets_end:
        if packet_offset + 6 > packets_end:
            raise ValueError(f"{path.name}: truncated CCSDS header at byte {packet_offset}")
        packet_length = 6 + struct.unpack_from(">H", data, packet_offset + 4)[0] + 1
        if packet_offset + packet_length > packets_end:
            raise ValueError(f"{path.name}: truncated CCSDS packet at byte {packet_offset}")
        packets.append(data[packet_offset: packet_offset + packet_length])
        packet_offset += packet_length
    if len(packets) != packet_count:
        raise ValueError(f"{path.name}: header says {packet_count} packets, file has {len(packets)}")
    utc_offset = 0
    if packets:
        utc_offset = first_packet_utc - packet_seconds(packets[0])
    return L0File(spacecraft_id, apid, packets, utc_offset)


def packet_seconds(packet: bytes) -> int:
    return struct.unpack_from(">I", packet, 6)[0]


def packet_key(packet: bytes) -> tuple[int, int]:
    return packet_seconds(packet), struct.unpack_from(">H", packet, 2)[0] & 0x3FFF


def write_l0(
    path: str | Path,
    spacecraft_id: int,
    apid: int,
    packets: list,
    utc_offset: int,
) -> Path:
    if not packets:
        raise ValueError("an L0 file needs at least one packet")
    path = Path(path)
    header = L0_HEADER.pack(
        COSI_IDENTIFIER,
        spacecraft_id,
        apid,
        packet_seconds(packets[0]) + utc_offset,
        packet_seconds(packets[-1]) + utc_offset,
        len(packets),
    )
    content = header + b"".join(packets)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content + struct.pack(">H", crc_ccitt(content)))
    return path


#############################################################################
# Version Delta
#############################################################################

def previous_version(path: str | Path) -> Path | None:
    path = Path(path)
    match = VERSION_PATTERN.match(path.name)
    if not match:
        raise ValueError(f"{path.name}: no _vNN version in the name")
    stem = match["stem"].lower()
    current_version = int(match["version"])
    previous_path = None
    previous_version_number = -1
    for candidate in path.parent.iterdir():
        candidate_match = VERSION_PATTERN.match(candidate.name)
        if not candidate_match or candidate_match["stem"].lower() != stem:
            continue
        candidate_version = int(candidate_match["version"])
        if previous_version_number < candidate_version < current_version:
            previous_path = candidate
            previous_version_number = candidate_version
    return previous_path


def time_ranges(packets: list, max_gap_s: float = DEFAULT_MAX_GAP_S) -> list[tuple[int, int]]:
    ranges = []
    for seconds in sorted(packet_seconds(packet) for packet in packets):
        if ranges and seconds - ranges[-1][1] <= max_gap_s:
            ranges[-1][1] = seconds
        else:
            ranges.append([seconds, seconds])
    return [(start, stop) for start, stop in ranges]


def new_packets(new_l0: L0File, previous_l0: L0File | None) -> tuple[list, dict]:
    previous_packets_by_key = {}
    if previous_l0 is not None:
        previous_packets_by_key = {packet_key(packet): packet for packet in previous_l0.packets}
    seen_packet_keys = set()
    added_packets = []
    changed_packet_count = 0
    for packet in new_l0.packets:
        key = packet_key(packet)
        seen_packet_keys.add(key)
        if key not in previous_packets_by_key:
            added_packets.append(packet)
        elif previous_packets_by_key[key] != packet:
            changed_packet_count += 1
    counts = {
        "new_version": len(new_l0.packets),
        "previous_version": len(previous_packets_by_key),
        "added": len(added_packets),
        "changed": changed_packet_count,
        "dropped": len(previous_packets_by_key.keys() - seen_packet_keys),
    }
    return added_packets, counts


def make_delta(
    new_file: str | Path,
    output_dir: str | Path,
    previous_file: str | Path | None = None,
    max_gap_s: float = DEFAULT_MAX_GAP_S,
) -> dict:
    new_file = Path(new_file)
    if previous_file is None:
        previous_file = previous_version(new_file)
    new_l0 = read_l0(new_file)
    previous_l0 = None
    if previous_file:
        previous_l0 = read_l0(previous_file)
        if previous_l0.apid != new_l0.apid:
            raise ValueError(f"APID {previous_l0.apid:#x} of {Path(previous_file).name} != {new_l0.apid:#x}")

    added_packets, counts = new_packets(new_l0, previous_l0)
    delta_file = None
    if added_packets:
        delta_file = write_l0(
            Path(output_dir) / new_file.name,
            new_l0.spacecraft_id,
            new_l0.apid,
            added_packets,
            new_l0.utc_offset,
        )
    ranges_gps = time_ranges(added_packets, max_gap_s)
    ranges_unix = [(gps_to_unix(start), gps_to_unix(stop)) for start, stop in ranges_gps]
    return {
        "new_file": str(new_file),
        "previous_file": str(previous_file) if previous_file else None,
        "delta_file": str(delta_file) if delta_file else None,
        "apid": new_l0.apid,
        "counts": counts,
        "time_ranges_gps": ranges_gps,
        "time_ranges_unix": ranges_unix,
    }
