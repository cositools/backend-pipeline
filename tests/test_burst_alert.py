#############################################################################
# File    : test_burst_alert.py
# Author  : WingYeung Ma
# Version : 2026-11-18 - Initial version.
# Notes   : Tests the burst window, trigger ID and live times from the alert
#           L0 files.
#############################################################################

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from pipeline.burst_alert import GPS_EPOCH_UNIX, GPS_MINUS_UTC_S, prepare_burst_window   

T0_GPS = 1504360800  # 2027-09-07 14:00:00 UTC


def packet(apid, seconds, body):
    data = struct.pack(">II", seconds, 0) + body
    if (6 + len(data)) % 2:
        data += b"\0"
    return struct.pack(">HHH", 0x0800 | apid, 0xC000, len(data) - 1) + data


def event(t_gps, hits=2, etype=0x01):
    sec = int(t_gps)
    ticks = int(round((t_gps - sec) * 4e6))
    return struct.pack(">IHB", ((sec & 0x3FF) << 22) | ticks, hits, etype) + b"\x01" * (6 * hits)


def l0(path, apid, packets):
    content = struct.pack(">IHHIII", 0x434F5349, 1, apid, 0, 0, len(packets)) + b"".join(packets)
    path.write_bytes(content + b"\0\0")


def unix(gps):
    return gps + GPS_EPOCH_UNIX - GPS_MINUS_UTC_S


def test_window_from_trigger_and_last_event(tmp_path):
    name = "COSI_L0_transient_alert1_2027_250_apid0x0{}_v01.dat"
    l0(tmp_path / name.format("DA"), 0x0DA, [packet(0x0DA, T0_GPS, struct.pack(">II", T0_GPS, 20_000_000))])
    dd = tmp_path / name.format("DD")

    l0(dd, 0x0DD, [packet(0x0DD, T0_GPS + 1, event(T0_GPS + 0.6) + event(T0_GPS + 0.9)),
                   packet(0x0DD, T0_GPS + 5, event(T0_GPS + 3.25) + event(T0_GPS + 4.5))])
    w = prepare_burst_window(dd)
    assert prepare_burst_window(alert_files={"events_file": dd}) == w
    assert w["t0_source"] == "0x0DA"
    assert abs(w["trigger_time"] - unix(T0_GPS + 0.5)) < 1e-6
    assert abs(w["tstart"] - unix(T0_GPS + 0.5)) < 1e-6
    assert abs(w["tstop"] - (unix(T0_GPS + 4.5) + 1e-3)) < 1e-6
    assert w["compton_events"] == 4


def test_without_trigger_file_first_event_is_t0(tmp_path):
    dd = tmp_path / "COSI_L0_transient_alert2_2027_250_apid0x0DD_v01.dat"
    l0(dd, 0x0DD, [packet(0x0DD, T0_GPS + 2, event(T0_GPS + 1.0) + event(T0_GPS + 2.0))])
    w = prepare_burst_window(dd)
    assert prepare_burst_window(alert_files={"events_file": dd}) == w
    assert w["t0_source"] == "first 0x0DD event"
    assert abs(w["tstart"] - unix(T0_GPS + 1.0)) < 1e-6


# 0x0DB FEE live times 

import pytest   

from pipeline.burst_alert import fee_live_times    

OLD_DB_CAPTURE = Path.home() / "Downloads/20250702_081605_grb_alert/apid_0x0DB.bin"


def db_packet(seconds, ticks_4mhz, values):
    body = struct.pack(">II", seconds, ticks_4mhz) + b"".join(v.to_bytes(3, "big") for v in values)
    data = struct.pack(">II", seconds, 0) + body  
    return struct.pack(">HHH", 0x0800 | 0x0DB, 0xC000, len(data) - 1) + data


def test_fee_live_times_follow_fsw_010(tmp_path):
    path = tmp_path / "COSI_L0_transient_alert1_2027_250_apid0x0DB_v01.dat"
    path.write_bytes(db_packet(1000, 2_000_000, [10, 20, 0xFFFFF]) + db_packet(1001, 2_000_000, [30]))
    samples = fee_live_times(path)
    assert [v for _, v in samples] == [10, 20, 0xFFFFF, 30]
    times = [t for t, _ in samples]
    assert times[:3] == pytest.approx([1000.5, 1000.55, 1000.6])
    assert times[3] == pytest.approx(1001.5)


def test_fee_live_times_reject_other_layouts(tmp_path):
    bad_length = tmp_path / "a_apid0x0DB.dat"
    data = struct.pack(">II", 1, 0) + struct.pack(">II", 1, 0) + b"\x00" * 4   
    bad_length.write_bytes(struct.pack(">HHH", 0x08DB, 0xC000, len(data) - 1) + data)
    with pytest.raises(ValueError, match="8 \\+ 3\\*N"):
        fee_live_times(bad_length)
    top_bits = tmp_path / "b_apid0x0DB.dat"
    top_bits.write_bytes(db_packet(1, 0, [0x100000]))
    with pytest.raises(ValueError, match="top 4 bits"):
        fee_live_times(top_bits)


@pytest.mark.skipif(not OLD_DB_CAPTURE.exists(), reason="2025 alert capture not available")
def test_2025_capture_predates_current_format():

    with pytest.raises(ValueError):
        fee_live_times(OLD_DB_CAPTURE)


# Saved window for the burst HK cut

import json  
from datetime import datetime, timezone  

from pipeline.burst_alert import HK_PRE_T0_S, trigger_id  


def test_trigger_id_is_date_plus_thousandths_of_day():
    at = lambda *a: datetime(*a, tzinfo=timezone.utc).timestamp()
    assert trigger_id(at(2027, 9, 7, 0, 0, 0)) == "270907000"
    assert trigger_id(at(2027, 9, 7, 12, 0, 0)) == "270907500"
    assert trigger_id(at(2027, 9, 7, 14, 0, 0, 500000)) == "270907583"   # 50400.5 s / 86.4
    assert trigger_id(at(2027, 9, 7, 23, 59, 59, 999000)) == "270907999"


def test_window_saved_with_trigger_id_and_hk_span(tmp_path):
    name = "COSI_L0_transient_alert3_2027_250_apid0x0{}_v01.dat"
    l0(tmp_path / name.format("DA"), 0x0DA, [packet(0x0DA, T0_GPS, struct.pack(">II", T0_GPS, 20_000_000))])
    dd = tmp_path / name.format("DD")
    l0(dd, 0x0DD, [packet(0x0DD, T0_GPS + 5, event(T0_GPS + 0.6) + event(T0_GPS + 4.5))])
    w = prepare_burst_window(dd, output_root=tmp_path / "products")
    saved = json.loads((tmp_path / "products/2027_09/270907583/work/alert_window.json").read_text())
    assert saved["trigger_id"] == trigger_id(w["trigger_time"]) == "270907583"
    assert saved["hk_tstart"] == w["trigger_time"] - HK_PRE_T0_S
    assert saved["hk_tstop"] == w["tstop"]


def test_second_alert_with_same_trigger_id_is_refused(tmp_path):
    for alert in (3, 4):  
        name = f"COSI_L0_transient_alert{alert}_2027_250_apid0x0{{}}_v01.dat"
        l0(tmp_path / name.format("DA"), 0x0DA, [packet(0x0DA, T0_GPS, struct.pack(">II", T0_GPS, 20_000_000))])
        l0(tmp_path / name.format("DD"), 0x0DD, [packet(0x0DD, T0_GPS + 5, event(T0_GPS + 0.6))])
    first = tmp_path / "COSI_L0_transient_alert3_2027_250_apid0x0DD_v01.dat"
    prepare_burst_window(first, output_root=tmp_path / "products")
    prepare_burst_window(first, output_root=tmp_path / "products")           
    with pytest.raises(ValueError, match="already used"):
        prepare_burst_window(tmp_path / "COSI_L0_transient_alert4_2027_250_apid0x0DD_v01.dat",
                     output_root=tmp_path / "products")


from pipeline.burst_alert import check_same_alert   


def test_alert_set_must_be_one_alert():
    files = {k: f"/t/COSI_L0_transient_alert5_2027_250_apid0x0D{a}_v01.dat"
             for k, a in zip(("trigger_file", "livetime_file", "attitude_file", "events_file", "acs_file"), "ABCDE")}
    check_same_alert(files)
    check_same_alert(dict(files, acs_file=files["acs_file"].replace("_v01", "_v02")))  
    with pytest.raises(ValueError, match="different alerts: .*attitude_file=COSI_L0_transient_alert6"):
        check_same_alert(dict(files, attitude_file=files["attitude_file"].replace("alert5", "alert6")))
    with pytest.raises(ValueError, match="different alerts"):
        check_same_alert(dict(files, events_file=files["events_file"].replace("_250_", "_251_")))
    with pytest.raises(ValueError, match="incomplete: no acs_file"):
        check_same_alert(dict(files, acs_file=""))
