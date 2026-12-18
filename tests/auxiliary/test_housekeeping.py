# Fast instrument-HK decoder tests -- bit extraction, capture splitting, equality with sdcDecodeCTM.

import os
import struct
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("astropy")
pytest.importorskip("openpyxl")
from astropy.io import fits
from pipeline.auxiliary import housekeeping as icd_hk  # noqa: E402

# Real CTM workbook (not in the repo): set COSI_TEST_CTM_FILE, or keep it in ~/Downloads
CTM = Path(os.getenv("COSI_TEST_CTM_FILE", Path.home() / "Downloads/COSI_FSW_014_CTM_HKP_COSIfest.xlsx"))


@pytest.mark.parametrize("kind", icd_hk.DAILY_KINDS)
def test_hk_writer_preserves_keyword_order_comments_and_checksums(tmp_path, kind):
    layout = icd_hk.ICD_HEADERS[kind]
    instrument = kind.split("_")[0].upper()
    times = icd_hk.fitsbase.MISSION_EPOCH_UNIX + np.arange(3.)
    extensions = []
    for name, definition in layout["extensions"].items():
        columns = [icd_hk.Column(column["ttype"], column["tform"][-1], column.get("tunit", ""), np.arange(3))
                   for column in definition["columns"][1:]]
        extensions.append(icd_hk.Extension(name, instrument, times, columns))
    output = icd_hk.write_hk_file(tmp_path / f"{kind}.fits", kind, "20261217", instrument,
                                   extensions, verify=False)
    definitions = [layout["primary"]] + [definition["keywords"] for definition in layout["extensions"].values()]
    with fits.open(output) as hdus:
        for hdu, keywords in zip(hdus, definitions):
            expected = {}
            for key, comment in keywords:
                expected.setdefault(key, comment)
            assert [key for key in hdu.header if key in expected] == list(expected)
            for key in ("CHECKSUM", "DATASUM"):
                assert hdu.header.comments[key] == expected[key]
            assert hdu.verify_checksum() == 1
            assert hdu.verify_datasum() == 1


def _bits(values):
    # Pack (value, nbits) MSB-first into bytes.
    acc, n = 0, 0
    for value, width in values:
        acc = (acc << width) | (value & ((1 << width) - 1))
        n += width
    pad = (-n) % 8
    return (acc << pad).to_bytes((n + pad) // 8, "big")


def test_extract_unaligned_unsigned_and_signed_fields():
    rows = [_bits([(5, 3), (0xABC, 12), (-3, 12), (1, 1), (0xDEADBEEF, 32)]),
            _bits([(2, 3), (0x001, 12), (2047, 12), (0, 1), (7, 32)])]
    matrix = np.frombuffer(b"".join(rows), np.uint8).reshape(2, -1)
    get = lambda bit, n, signed=False: icd_hk._extract(matrix, icd_hk.Slot(bit, n, signed, None)).tolist()
    assert get(0, 3) == [5, 2]
    assert get(3, 12) == [0xABC, 0x001]
    assert get(15, 12, True) == [-3, 2047]
    assert get(27, 1) == [1, 0]
    assert get(28, 32) == [0xDEADBEEF, 7]


def _packet(apid, seconds, body):
    data = struct.pack(">II", seconds, 0) + body
    return struct.pack(">HHH", 0x0800 | apid, 0xC000, len(data) - 1) + data


def test_split_capture_keeps_one_apid_and_flags_truncation(tmp_path):
    capture = _packet(0x0C6, 10, b"\x01\x02") + _packet(0x0ED, 11, b"\x03\x04") + _packet(0x0C6, 12, b"\x05\x06")
    found, truncated = icd_hk._split_capture(capture, 0x0C6)
    assert [struct.unpack_from(">I", p)[0] for p in found] == [10, 12] and not truncated
    found, truncated = icd_hk._split_capture(capture[:-1], 0x0C6)
    assert len(found) == 1 and truncated
    path = tmp_path / "apid_0x0C6_x.bin"
    path.write_bytes(capture)
    matrix, lengths, cut = icd_hk._read_file(str(path), 0x0C6)
    assert matrix.shape == (2, 10) and lengths.tolist() == [10, 10] and cut == 0


@pytest.mark.skipif(not CTM.is_file(), reason="CTM workbook not available")
def test_fast_decoder_matches_sdcDecodeCTM_on_synthetic_bto_packets(tmp_path):
    ctm = icd_hk.Ctm(CTM)
    layout = icd_hk.field_layout(ctm, 0x0D8)
    size = (max(s.bit + s.nbits for s in layout.values()) + 7) // 8
    rng = np.random.default_rng(1)
    t0 = icd_hk.fitsbase.MISSION_EPOCH_UNIX - icd_hk.GPS_TO_UNIX + 1000
    capture = b""
    for i in range(50):
        payload = bytearray(rng.integers(0, 256, size, dtype=np.uint8).tobytes())
        payload[0:8] = struct.pack(">II", t0 + i // 2, (i % 2) * 20_000_000)
        payload[8] = i % 2                      # bto_id BTO1 / BTO2
        capture += struct.pack(">HHH", 0x0800 | 0x0D8, 0xC000 | i, len(payload) - 1) + bytes(payload)
    path = tmp_path / "apid_0x0D8_x.bin"
    path.write_bytes(capture)
    fields = icd_hk.bto_fields()
    ref = icd_hk.decode_reference([path], 0x0D8, ctm, fields)
    fast = icd_hk.decode_fast([path], 0x0D8, ctm, fields, workers=1)
    assert np.array_equal(ref.time, fast.time)
    assert set(ref.values) == set(fast.values)
    for key in ref.values:
        a, b = ref.values[key], fast.values[key]
        if a.dtype.kind == "f" or b.dtype.kind == "f":
            assert np.array_equal(a.astype(float), b.astype(float), equal_nan=True), key
        else:
            assert np.array_equal(a, b), key


def test_bto_hsk_single_extension_from_bto1_unit():
    n = 6
    ids = np.array(["BTO1", "BTO2"] * (n // 2))
    values = {f"bto_op_hsk.{c[3]}": np.arange(n, dtype=float) for c in icd_hk.BTO_COLUMNS}
    values["bto_id"] = ids
    series = icd_hk.Series(np.arange(n, dtype=float) + 1.8e9, values)
    ext = icd_hk.bto_extension(series)
    assert ext.extname == "BTO_HSK"
    assert [c.name for c in ext.columns][7:9] == ["TEMP_DET_1", "TEMP_DET_2"]
    assert ext.time_unix.tolist() == (np.arange(0, n, 2) + 1.8e9).tolist()
    assert icd_hk.bto_extension(icd_hk.Series(series.time[1::2], {k: v[1::2] for k, v in values.items()})) is None


@pytest.mark.skipif(not CTM.is_file(), reason="CTM workbook not available")
def test_fast_decoder_returns_empty_when_every_packet_is_short(tmp_path):
    ctm = icd_hk.Ctm(CTM)
    t0 = icd_hk.fitsbase.MISSION_EPOCH_UNIX - icd_hk.GPS_TO_UNIX + 1000
    payload = struct.pack(">II", t0, 0) + bytes(40)     # far shorter than the 0x0D8 fields
    path = tmp_path / "apid_0x0D8_short.bin"
    path.write_bytes(struct.pack(">HHH", 0x0800 | 0x0D8, 0xC000, len(payload) - 1) + payload)
    series = icd_hk.decode_fast([path], 0x0D8, ctm, icd_hk.bto_fields(), workers=1)
    assert len(series.time) == 0


def _rice_encode(values, k):
    # Inverse of icd_hk._rice_deltas: zig-zag, unary quotient of 1s ended by 0, k-bit remainder.
    bits = ""
    for v in values:
        u = (v << 1) ^ (v >> 63) if v >= 0 else ((-v) << 1) - 1
        bits += "1" * (u >> k) + "0" + (format(u & ((1 << k) - 1), f"0{k}b") if k else "")
    bits += "0" * (-len(bits) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8, "big") if bits else b""


def _cryo_stream_bytes(ticks, k=8):
    # One FSW_010 per-stream block (ref, min_delta, datalen, chunk) for the given edge ticks.
    deltas = np.diff(ticks)
    min_delta = int(deltas.min())
    normalised = [int(d) - min_delta for d in deltas]
    dd = [b - a for a, b in zip(normalised, normalised[1:])]
    chunk = struct.pack(">IIH", len(normalised), normalised[0], (k << 11) | len(dd)) + _rice_encode(dd, k)
    return struct.pack(">IIH", int(ticks[0]), min_delta, len(chunk)) + chunk


def test_cryo_packet_round_trip(tmp_path):
    rng = np.random.default_rng(3)
    t_pps = 1_500_000_000                       # GPS second of the PPS ending the first second
    seconds = []
    expected = []
    for s in range(3):
        even = 243_000 - 900 * s + np.cumsum(np.r_[0, 666_500 + rng.integers(-30, 30, 59)])
        odd = even + 342_000 + rng.integers(-5, 5, 60)
        seconds.append(bytes([0 if s == 0 else 1]) + _cryo_stream_bytes(even) + _cryo_stream_bytes(odd))
        start = t_pps + s - 1
        expected += [(start, int(x)) for x in np.r_[even, odd]]
    data = struct.pack(">II", t_pps + 2, 0) + bytes([3]) + struct.pack(">I", t_pps) + b"".join(seconds)
    path = tmp_path / "apid_0x0F3_x.bin"
    packet = struct.pack(">HHH", 0x0800 | 0x0F3, 0xC000, len(data) - 1) + data
    path.write_bytes(packet + packet)           # a repeated packet must not duplicate edges
    series = icd_hk.decode_cryo([path], workers=1)
    expected.sort()
    assert len(series.time) == len(expected) == 360
    assert np.array_equal(series.time, np.array([t for t, _ in expected], float) + icd_hk.GPS_TO_UNIX)
    assert np.allclose(series.values["phase"], np.array([x for _, x in expected]) / 4e7, rtol=0, atol=1e-12)


def test_cryo_stream_breaking_fsw010_invariants_is_rejected():
    ticks = 1000 + np.cumsum(np.r_[0, np.full(59, 666_500)])
    block = _cryo_stream_bytes(ticks)
    ref, min_delta, length = struct.unpack_from(">IIH", block)
    chunk = bytearray(block[10:])
    assert icd_hk._cryo_stream(bytes(chunk), ref, min_delta) is not None
    chunk[4:8] = struct.pack(">I", 5)            # first normalised delta 5: minimum no longer 0
    assert icd_hk._cryo_stream(bytes(chunk), ref, min_delta) is None


def test_find_inputs_keeps_latest_l0_version(tmp_path):
    for name in ("COSI_L0_obs_2026_300_apid0x0C6_v01.dat", "COSI_L0_obs_2026_300_apid0x0C6_v03.dat",
                 "COSI_L0_obs_2026_300_apid0x0C6_v02.dat", "COSI_L0_obs_2026_301_apid0x0C6_v01.dat",
                 "COSI_L0_obs_2026_300_apid0x0EC_v02.dat", "cosi_apid_0x0C6_20261028.tar.gz"):
        (tmp_path / name).write_bytes(b"")
    inputs = icd_hk.find_inputs(tmp_path)
    assert [p.name for p in inputs["hvps"]] == ["COSI_L0_obs_2026_300_apid0x0C6_v03.dat",
                                                 "COSI_L0_obs_2026_301_apid0x0C6_v01.dat",
                                                 "cosi_apid_0x0C6_20261028.tar.gz"]
    assert [p.name for p in inputs["acs"]] == ["COSI_L0_obs_2026_300_apid0x0EC_v02.dat"]


@pytest.fixture
def window_series(monkeypatch):
    series = {name: icd_hk.Series(np.array([90., 150., 210.]), {})
              for name in ("hvps", "dib", "acs", "cryo")}
    monkeypatch.setattr(icd_hk, "Ctm", lambda path: None)
    monkeypatch.setattr(icd_hk, "dib_detectors", lambda path: {})
    monkeypatch.setattr(icd_hk, "decode_inputs", lambda *args: series)
    monkeypatch.setattr(icd_hk, "_report_conversions", lambda ctm: None)
    return series


@pytest.mark.parametrize("stream", ["hvps", "dib", "acs", "cryo"])
@pytest.mark.parametrize("times", [None, [], [110., 150., 210.], [90., 150., 190.]])
def test_window_requires_each_stream_to_cover_both_ends(tmp_path, monkeypatch, window_series, stream, times):
    if times is None:
        del window_series[stream]
    else:
        window_series[stream] = icd_hk.Series(np.array(times), {})

    def unexpected_write(*args, **kwargs):
        pytest.fail("incomplete window must not be written")

    monkeypatch.setattr(icd_hk, "write_set", unexpected_write)
    report = icd_hk.generate_window_sets({}, "ctm", "map", {"burst": (100., 200., tmp_path)},
                                        require_coverage=True)

    assert stream in report["burst"]["pending"]


def test_complete_window_writes_only_samples_inside_it(tmp_path, monkeypatch, window_series):
    written = []

    def write(parts, *args, **kwargs):
        written.append(parts)
        return {"file": "output.fits"}

    monkeypatch.setattr(icd_hk, "write_set", write)
    report = icd_hk.generate_window_sets({}, "ctm", "map", {"burst": (100., 200., tmp_path)},
                                        require_coverage=True)

    assert report == {"burst": {"file": "output.fits"}}
    assert len(written) == 1
    assert {name: s.time.tolist() for name, s in written[0].items()} == {
        name: [150.] for name in window_series
    }


def test_window_without_coverage_requirement_keeps_partial_streams(tmp_path, monkeypatch, window_series):
    window_series["acs"] = icd_hk.Series(np.array([110., 120.]), {})
    monkeypatch.setattr(icd_hk, "write_set", lambda *args, **kwargs: {"file": "output.fits"})

    report = icd_hk.generate_window_sets({}, "ctm", "map", {"burst": (100., 200., tmp_path)})

    assert report == {"burst": {"file": "output.fits"}}
