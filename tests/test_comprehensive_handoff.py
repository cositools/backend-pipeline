#############################################################################
# File    : test_comprehensive_handoff.py
# Author  : WingYeung Ma
# Version : 2026-11-25 - Initial version.
# Notes   : Tests the full-pass product folder.
#############################################################################

import sys
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pipeline.nuclearizer_run import prepare_nuclearizer_run
from test_nuclearizer_run import TEMPLATE


def test_pass_writes_the_icd_obs_folder(tmp_path):
    v2 = tmp_path / "l0/COSI_L0_obs_2026_300_apid0x0E2_v02.dat"
    v2.parent.mkdir()
    v2.write_bytes(b"l0")

    template = tmp_path / "L0_to_L2.cfg"
    template.write_text(TEMPLATE, encoding="utf-8")
    saa = tmp_path / "saa.csv"
    saa.write_text("Event,Start,End,Duration,_interval\n", encoding="utf-8")
    config = prepare_nuclearizer_run(v2, template, saa, tmp_path / "obs", tmp_path / "configs")
    options = ElementTree.parse(config).getroot().find("./ModuleOptions")
    assert options.findtext("./XmlTagMeasurementLoaderL0/FileName") == str(v2)
    l2 = tmp_path / "obs/2026_10/20261027/gct/cs20261027gct_l2.fits"
    assert options.findtext("./XmlTagSaverMeasurementsFITSL2/FileName") == str(l2)