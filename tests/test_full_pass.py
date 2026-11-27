#############################################################################
# File    : test_full_pass.py
# Author  : WingYeung Ma
# Version : 2026-11-25 - Initial version.
# Notes   : Tests a full pass from the delta L0 to the Comprehensive handoff.
#############################################################################

import json
import struct
import sys
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pipeline import l0_delta, full_pass 
from pipeline.nuclearizer_run import prepare_nuclearizer_run 
from test_nuclearizer_run import TEMPLATE   

UTC_OFFSET = 315964800 - 18


def packet(seconds, seq):
    body = struct.pack(">I", seconds) + b"\x00" * 8
    return struct.pack(">HHH", 0x08E2, 0xC000 | seq, len(body) - 1) + body


def write(path, packets):
    return l0_delta.write_l0(path, 1, 0x0E2, packets, UTC_OFFSET)


def test_pass_writes_delta_summary_and_handoff(tmp_path):
    full = [packet(1_477_000_000 + i, i) for i in range(300)]
    obs = tmp_path / "obs"
    write(obs / "COSI_L0_obs_2026_300_apid0x0E2_v01.dat", full[:100] + full[200:250])
    v2 = write(obs / "COSI_L0_obs_2026_300_apid0x0E2_v02.dat", full)

    summary = full_pass.prepare_pass(v2, tmp_path / "work", tmp_path / "products")

    run_root = tmp_path / "products/20261027/v02"
    assert summary["pass_id"] == "20261027_v02" and summary["run_root"] == str(run_root)
    delta = Path(summary["delta_file"])
    assert delta == tmp_path / "work/20261027_v02/COSI_L0_obs_2026_300_apid0x0E2_v02.dat"
    assert l0_delta.read_l0(delta).packets == full[100:200] + full[250:]
    assert json.loads((run_root / full_pass.SUMMARY_NAME).read_text())["counts"]["added"] == 150
 
    template = tmp_path / "L0_to_L2.cfg"
    template.write_text(TEMPLATE, encoding="utf-8")
    saa = tmp_path / "saa.csv"
    saa.write_text("Event,Start,End,Duration,_interval\n", encoding="utf-8")
    config = prepare_nuclearizer_run(delta, template, saa, tmp_path / "products",
                                     tmp_path / "configs", run_root=summary["run_root"])
    options = ElementTree.parse(config).getroot().find("./ModuleOptions")
    assert options.findtext("./XmlTagMeasurementLoaderL0/FileName") == str(delta)
    l2 = run_root / "L2/cs20261027ged_00_l2.fits"
    assert options.findtext("./XmlTagSaverMeasurementsFITSL2/FileName") == str(l2)
    l2.write_bytes(b"fits")
 
    handoff = json.loads(Path(full_pass.write_comprehensive_handoff(run_root)).read_text())
    assert handoff["pass_id"] == "20261027_v02"
    assert handoff["l2_files"] == [str(l2)]
    assert handoff["delta_l0_file"] == str(delta)
    assert handoff["time_ranges_gps"] == [list(r) for r in summary["time_ranges_gps"]] == [[1_477_000_100, 1_477_000_299]]
    assert handoff["previous_l0_file"].endswith("_v01.dat")


def test_version_without_new_packets_has_no_delta(tmp_path):
    pkts = [packet(1_477_000_000 + i, i) for i in range(5)]
    write(tmp_path / "obs/COSI_L0_obs_2026_300_apid0x0E2_v01.dat", pkts)
    v2 = write(tmp_path / "obs/COSI_L0_obs_2026_300_apid0x0E2_v02.dat", pkts)
    summary = full_pass.prepare_pass(v2, tmp_path / "work", tmp_path / "products")
    assert summary["delta_file"] is None
    assert (tmp_path / "products/20261027/v02" / full_pass.SUMMARY_NAME).is_file()
