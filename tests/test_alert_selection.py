#############################################################################
# File    : test_alert_selection.py
# Author  : WingYeung Ma
# Version : 2026-11-26 - Initial version.
# Notes   : Tests that the burst DAG picks the right sibling files for the
#           claimed 0x0DA trigger.
#############################################################################

import os
from pathlib import Path
import struct
import sys
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pipeline.burst_alert import check_sibling_files, prepare_burst_window, trigger_id
from pipeline.nuclearizer_run import prepare_nuclearizer_run
from test_burst_alert import T0_GPS, event, l0, packet, unix
from test_nuclearizer_run import TEMPLATE


def alert_file(root, alert, apid, version=1, day=250):
    path = root / f"COSI_L0_transient_alert{alert}_2027_{day:03d}_apid0x0{apid}_v{version:02d}.dat"
    path.touch()
    return path


def test_siblings_belong_to_claimed_alert_even_when_other_alert_is_newer(tmp_path):
    expected = {}
    for key, apid in {"trigger_file": "DA", "livetime_file": "DB", "attitude_file": "DC",
                      "events_file": "DD", "acs_file": "DE"}.items():
        expected[key] = str(alert_file(tmp_path, 1, apid))
        newer_alert = alert_file(tmp_path, 2, apid)
        os.utime(newer_alert, (2_000_000_000, 2_000_000_000))
    ti = Mock()

    assert check_sibling_files(expected["trigger_file"], ti)

    selected = {call.kwargs["key"]: call.kwargs["value"] for call in ti.xcom_push.call_args_list}
    assert selected == expected


def test_sensor_waits_for_missing_sibling_and_ignores_other_day(tmp_path):
    da = alert_file(tmp_path, 1, "DA")
    for apid in ("DB", "DC", "DD"):
        alert_file(tmp_path, 1, apid)
    alert_file(tmp_path, 2, "DE")
    alert_file(tmp_path, 1, "DE", day=251)
    ti = Mock()

    assert not check_sibling_files(da, ti)
    ti.xcom_push.assert_not_called()

    alert_file(tmp_path, 1, "DE")
    assert check_sibling_files(da, ti)


def test_siblings_use_highest_version_without_changing_claimed_trigger(tmp_path):
    da = alert_file(tmp_path, 1, "DA")
    for apid in ("DA", "DB", "DC", "DD", "DE"):
        alert_file(tmp_path, 1, apid, version=2)
        alert_file(tmp_path, 1, apid, version=10)
    ti = Mock()

    assert check_sibling_files(da, ti)

    selected = {call.kwargs["key"]: call.kwargs["value"] for call in ti.xcom_push.call_args_list}
    assert selected["trigger_file"] == str(da)
    assert all(Path(path).name.endswith("_v10.dat") for key, path in selected.items() if key != "trigger_file")


def test_selected_trigger_sets_window_and_nuclearizer_output_directory(tmp_path):
    da = alert_file(tmp_path, 1, "DA")
    other_da = alert_file(tmp_path, 1, "DA", version=2)
    dd = alert_file(tmp_path, 1, "DD", version=2)
    for path, seconds in ((da, T0_GPS), (other_da, T0_GPS + 100)):
        l0(path, 0x0DA, [packet(0x0DA, seconds, struct.pack(">II", seconds, 0))])
    l0(dd, 0x0DD, [packet(0x0DD, T0_GPS + 102, event(T0_GPS + 101))])
    products = tmp_path / "products"

    window = prepare_burst_window(alert_files={"trigger_file": str(da), "events_file": str(dd)}, output_root=products)

    assert window["t0_source"] == "0x0DA"
    assert window["trigger_time"] == unix(T0_GPS)
    selected_id = trigger_id(unix(T0_GPS))
    burst_dir = products / "2027_09" / selected_id
    assert (burst_dir / "work/alert_window.json").is_file()

    template = tmp_path / "template.cfg"
    template.write_text(TEMPLATE)
    saa = tmp_path / "saa.csv"
    saa.touch()
    config = prepare_nuclearizer_run(dd, template, saa, products, tmp_path / "configs", trigger_l0_path=da)
    options = ElementTree.parse(config).getroot().find("./ModuleOptions")
    for level in ("L1a", "L1b", "L2"):
        expected = burst_dir / "current" / f"cs{selected_id}gct_{level.lower()}.fits"
        assert options.findtext(f"./XmlTagSaverMeasurementsFITS{level}/FileName") == str(expected)
    assert options.findtext("./XmlTagMeasurementLoaderL0/FileName") == str(dd)


def test_nuclearizer_rejects_trigger_from_another_alert(tmp_path):
    da = alert_file(tmp_path, 2, "DA")
    dd = alert_file(tmp_path, 1, "DD")
    template = tmp_path / "template.cfg"
    template.write_text(TEMPLATE)
    saa = tmp_path / "saa.csv"
    saa.touch()
    with pytest.raises(ValueError, match="different alerts"):
        prepare_nuclearizer_run(dd, template, saa, tmp_path / "products", tmp_path / "configs", trigger_l0_path=da)
