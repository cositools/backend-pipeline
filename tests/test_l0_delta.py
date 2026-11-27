#############################################################################
# File    : test_l0_delta.py
# Author  : WingYeung Ma
# Version : 2026-11-25 - Initial version.
# Notes   : Tests L0 read/write, the CRC and the delta between file versions.
#############################################################################

import os
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pipeline import l0_delta   

REAL_L0 = Path(os.getenv(
    "COSI_TEST_OBS_L0",
    Path.home() / "SSL/COSI/COSItools/cosiflow/data/heasarc/obs/COSI_L0_obs_2026_300_apid0x0E2_v01.dat",
))


def packet(seconds, seq, payload=b"\x00" * 8, apid=0x0E2):
    body = struct.pack(">I", seconds) + payload
    return struct.pack(">HHH", 0x0800 | apid, 0xC000 | seq, len(body) - 1) + body


UTC_OFFSET = 315964800 - 18  


def write(path, packets):
    return l0_delta.write_l0(path, 1, 0x0E2, packets, UTC_OFFSET)


def test_round_trip_and_crc(tmp_path):
    pkts = [packet(100 + i, i) for i in range(5)]
    path = write(tmp_path / "COSI_L0_obs_2026_300_apid0x0E2_v01.dat", pkts)
    assert l0_delta.crc_ccitt(path.read_bytes()) == 0
    l0 = l0_delta.read_l0(path)
    assert (l0.spacecraft_id, l0.apid, l0.packets) == (1, 0x0E2, pkts)
    header = l0_delta.L0_HEADER.unpack_from(path.read_bytes())
    assert header[3:] == (100 + UTC_OFFSET, 104 + UTC_OFFSET, 5)
    assert l0.utc_offset == UTC_OFFSET

    corrupted = bytearray(path.read_bytes())
    corrupted[30] ^= 0xFF
    path.write_bytes(bytes(corrupted))
    with pytest.raises(ValueError, match="CRC"):
        l0_delta.read_l0(path)


def test_delta_finds_backfilled_gap_and_new_end(tmp_path):
    full = [packet(1000 + i, i % 16384) for i in range(400)]
    v1 = full[:100] + full[200:300]     
    obs = tmp_path / "obs"
    write(obs / "COSI_L0_obs_2026_300_apid0x0E2_v01.dat", v1)
    v2 = write(obs / "COSI_L0_obs_2026_300_apid0x0E2_v02.dat", full)

    result = l0_delta.make_delta(v2, tmp_path / "out")

    assert result["previous_file"].endswith("_v01.dat")
    assert result["counts"] == {"new_version": 400, "previous_version": 200,
                                "added": 200, "changed": 0, "dropped": 0}
    assert l0_delta.read_l0(result["delta_file"]).packets == full[100:200] + full[300:]

    assert result["time_ranges_gps"] == [(1100, 1199), (1300, 1399)]


def test_first_version_is_all_new_and_nothing_new_writes_no_file(tmp_path):
    pkts = [packet(10 + i, i) for i in range(3)]
    v1 = write(tmp_path / "COSI_L0_obs_2026_300_apid0x0E2_v01.dat", pkts)
    first = l0_delta.make_delta(v1, tmp_path / "out")
    assert first["previous_file"] is None and first["counts"]["added"] == 3

    v2 = write(tmp_path / "COSI_L0_obs_2026_300_apid0x0E2_v02.dat", pkts)
    same = l0_delta.make_delta(v2, tmp_path / "out2")
    assert same["delta_file"] is None and same["time_ranges_gps"] == []
    assert not (tmp_path / "out2").exists()


def test_changed_and_dropped_are_counted_not_added(tmp_path):
    a, b, c = packet(1, 1), packet(2, 2), packet(3, 3)
    b_changed = packet(2, 2, payload=b"\x01" * 8)
    v1 = l0_delta.L0File(1, 0x0E2, [a, b, c])
    v2 = l0_delta.L0File(1, 0x0E2, [a, b_changed, packet(4, 4)])
    added, counts = l0_delta.new_packets(v2, v1)
    assert added == [packet(4, 4)]
    assert (counts["changed"], counts["dropped"]) == (1, 1)


def test_previous_version_picks_highest_lower(tmp_path):
    for v in (1, 2, 4):
        write(tmp_path / f"COSI_L0_obs_2026_300_apid0x0E2_v{v:02d}.dat", [packet(1, 1)])
    write(tmp_path / "COSI_L0_obs_2026_300_apid0x0EC_v03.dat", [packet(1, 1, apid=0x0EC)])
    assert l0_delta.previous_version(tmp_path / "COSI_L0_obs_2026_300_apid0x0E2_v04.dat").name \
        == "COSI_L0_obs_2026_300_apid0x0E2_v02.dat"
    assert l0_delta.previous_version(tmp_path / "COSI_L0_obs_2026_300_apid0x0E2_v01.dat") is None


@pytest.mark.skipif(not REAL_L0.exists(), reason="real FM L0 file not available")
def test_real_fm_file_fake_second_pass(tmp_path):
    full = l0_delta.read_l0(REAL_L0)
    pkts = full.packets
    v1 = pkts[:1000] + pkts[1300:2300]      
    l0_delta.write_l0(tmp_path / "COSI_L0_obs_2026_300_apid0x0E2_v01.dat",
                      full.spacecraft_id, full.apid, v1, full.utc_offset)
    v2 = tmp_path / "COSI_L0_obs_2026_300_apid0x0E2_v02.dat"
    v2.write_bytes(REAL_L0.read_bytes())

    result = l0_delta.make_delta(v2, tmp_path / "out")

    delta = l0_delta.read_l0(result["delta_file"])
    assert delta.packets == pkts[1000:1300] + pkts[2300:]
    assert delta.utc_offset == full.utc_offset
    assert result["counts"] == {"new_version": len(pkts), "previous_version": len(v1),
                                "added": len(pkts) - len(v1), "changed": 0, "dropped": 0}

    ranges = result["time_ranges_gps"]
    assert ranges[0][0] == l0_delta.packet_seconds(pkts[1000])
    assert ranges[-1][1] == l0_delta.packet_seconds(pkts[-1])
