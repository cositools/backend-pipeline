#############################################################################
# File    : test_comprehensive_handoff.py
# Author  : WingYeung Ma
# Version : 2026-11-25 - Initial version.
# Notes   : Tests a full pass from the whole L0 file to the Comprehensive handoff.
#############################################################################

import json
import sys
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pipeline import comprehensive_handoff
from pipeline.nuclearizer_run import prepare_nuclearizer_run
from test_nuclearizer_run import TEMPLATE


def test_pass_uses_the_whole_file_and_writes_handoff(tmp_path):
    v2 = tmp_path / "obs/COSI_L0_obs_2026_300_apid0x0E2_v02.dat"
    v2.parent.mkdir()
    v2.write_bytes(b"l0")

    run_root = Path(comprehensive_handoff.prepare_pass(v2, tmp_path / "products"))
    assert run_root == tmp_path / "products/20261027/v02" and run_root.is_dir()

    template = tmp_path / "L0_to_L2.cfg"
    template.write_text(TEMPLATE, encoding="utf-8")
    saa = tmp_path / "saa.csv"
    saa.write_text("Event,Start,End,Duration,_interval\n", encoding="utf-8")
    config = prepare_nuclearizer_run(v2, template, saa, tmp_path / "products",
                                     tmp_path / "configs", run_root=run_root)
    options = ElementTree.parse(config).getroot().find("./ModuleOptions")
    assert options.findtext("./XmlTagMeasurementLoaderL0/FileName") == str(v2)
    l2 = run_root / "L2/cs20261027ged_00_l2.fits"
    assert options.findtext("./XmlTagSaverMeasurementsFITSL2/FileName") == str(l2)
    l2.write_bytes(b"fits")

    handoff = json.loads(Path(comprehensive_handoff.write_comprehensive_handoff(v2, run_root)).read_text())
    assert handoff == {"pass_id": "20261027_v02", "l0_file": str(v2), "l2_files": [str(l2)]}
