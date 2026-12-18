#############################################################################
# File    : test_aux_products.py
# Author  : WingYeung Ma
# Version : 2026-08-11 - Initial version.
# Notes   : Auxiliary task validation, FITS output, and external Python runner.
#############################################################################

import binascii
import calendar
import os
import struct
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from astropy.io import fits

from pipeline.aux_products import (
    generate_attitude, generate_bkg, generate_catfile, generate_instr_hk,
    render_joblog, run_auxiliary_writer,
)
from pipeline.auxiliary import attitude, fitsbase, housekeeping

ROOT = Path(__file__).resolve().parents[1]
OBS_L0 = "COSI_L0_obs_2026_181_apid0x0E2_v01.dat"
TRANSIENT_L0 = "COSI_L0_transient_alert3_2026_181_apid0x0DD_v01.dat"
T0_UNIX = calendar.timegm((2026, 6, 30, 0, 0, 0))
T0_MISSION = T0_UNIX - fitsbase.MISSION_EPOCH_UNIX
CTM = Path(os.getenv("COSI_TEST_CTM_FILE", Path.home() / "Downloads/COSI_FSW_014_CTM_HKP_COSIfest.xlsx"))
STRIP_MAP = Path(os.getenv("COSI_TEST_STRIP_MAP", Path.home() / "Downloads/strip-map-FM-payload.map"))


def write_l0(path, apid, payloads, unix=T0_UNIX):
    packets = b"".join(struct.pack(">HHH", 0x0800 | apid, 0xC000 | i, len(data) - 1) + data
                       for i, data in enumerate(payloads))
    content = struct.pack(">IHHIII", 0x434F5349, 1, apid, unix, unix + 1, len(payloads)) + packets
    path.write_bytes(content + struct.pack(">H", binascii.crc_hqx(content, 0xFFFF)))
    return path


def write_trigger(folder):
    gps = T0_UNIX - 315964800 + 18
    write_l0(folder / TRANSIENT_L0.replace("0x0DD", "0x0DA"), 0x0DA,
             [struct.pack(">IIII", gps, 0, gps, 0)])


@pytest.fixture
def attitude_inputs(tmp_path):
    write_trigger(tmp_path)
    dc = write_l0(tmp_path / TRANSIENT_L0.replace("0x0DD", "0x0DC"), 0x0DC,
                  [struct.pack(">III4f", T0_UNIX + 1, 0, T0_UNIX, 0., 0., 0., 1.)])
    fd = tmp_path / "fd.csv"
    # Straight motion with matching positions and velocities.
    fd.write_text("\n".join(f"{T0_MISSION + dt},7e6,{7545 * dt},0,0,7545,0" for dt in (-1, 1)))
    start = datetime.fromtimestamp(T0_UNIX, timezone.utc)
    stop = start + timedelta(seconds=1)
    durevt = tmp_path / "saa.DUREVT.txt"
    durevt.write_text(
        "SAA-South-Atlantic-Anomaly\n"
        '"Start Time (UTC)","Start Orbit","Stop Time (UTC)","Stop Orbit","Duration [min]"\n'
        f"{start:%Y/%j %H:%M:%S}.000,1,{stop:%Y/%j %H:%M:%S}.000,1,0.017\n")
    (tmp_path / "saa.csv").write_text(f"start,stop\n{T0_MISSION},{T0_MISSION + 1}\n")
    return dict(attitude_l0_path=dc, ephemeris_path=fd, saa_path=durevt)


@pytest.fixture
def hk_inputs(tmp_path):
    ctm, strip_map = tmp_path / "ctm.xlsx", tmp_path / "strip.map"
    ctm.touch()
    strip_map.touch()
    return dict(ctm_file=ctm, strip_map=strip_map)


#############################################################################
# Validation and External Python Runner
#############################################################################

@pytest.mark.parametrize("writer,l0,kwargs,message", [
    (generate_attitude, OBS_L0, {}, "transient-alert runs"),
    (generate_attitude, TRANSIENT_L0, {}, "ephemeris not configured"),
    (generate_attitude, TRANSIENT_L0, {"ephemeris_path": "fd.csv"}, "SAA intervals not configured"),
    (generate_bkg, TRANSIENT_L0, {}, "daily-bundle"),
    (generate_instr_hk, TRANSIENT_L0, {}, "daily-bundle"),
    (generate_instr_hk, OBS_L0, {}, "not configured"),
])
def test_invalid_task_inputs(tmp_path, writer, l0, kwargs, message):
    with pytest.raises(ValueError, match=message):
        writer(l0, tmp_path, **kwargs)


def test_required_attitude_failure_reaches_external_runner(tmp_path):
    with pytest.raises(ValueError, match="not configured"):
        run_auxiliary_writer("generate_attitude",
                             dict(reference_l0_path=TRANSIENT_L0, output_root=tmp_path),
                             str(ROOT / "src"), {})


def test_external_runner_without_sdc_checkout(tmp_path):
    tools = os.getenv("COSI_SDC_TOOLS_DIR") or str(ROOT.parents[2] / "sdc/Tools")
    environment = dict(os.environ, PYTHONPATH=f"{ROOT / 'src'}{os.pathsep}{tools}")
    environment.pop("COSI_SDC_ROOT", None)
    script = """
import sys
from pathlib import Path
from pipeline.auxiliary import attitude, background, catalog, housekeeping, joblog
from pipeline.aux_products import run_auxiliary_writer

assert housekeeping.ICD_HEADERS
kwargs = {"l0_file": sys.argv[1], "output_root": sys.argv[2]}
for name in ("render_joblog", "generate_catfile"):
    assert Path(run_auxiliary_writer(name, kwargs, sys.argv[3], {})).is_file()
"""
    result = subprocess.run(
        [sys.executable, "-c", script, OBS_L0, str(tmp_path), str(ROOT / "src")],
        cwd=tmp_path, env=environment, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert list(tmp_path.rglob("*_joblog.html"))
    assert list(tmp_path.rglob("*_cat.fits"))


#############################################################################
# Attitude Task
#############################################################################

@pytest.mark.parametrize("csv_exists,durevt_exists,expected", [
    (True, False, "saa.csv"), (False, True, "saa.DUREVT.txt"),
    (True, True, "saa.csv"), (False, False, None),
])
def test_attitude_uses_available_saa_source(tmp_path, attitude_inputs, csv_exists, durevt_exists, expected):
    for name, exists in (("saa.csv", csv_exists), ("saa.DUREVT.txt", durevt_exists)):
        if not exists:
            (tmp_path / name).unlink()
    config = tmp_path / "attitude.yaml"
    config.write_text(f"ephemeris_file: {attitude_inputs['ephemeris_path']}\n"
                      f"saa_file: {tmp_path / 'saa.csv'}\ndurevt_file: {tmp_path / 'saa.DUREVT.txt'}\n")
    kwargs = dict(attitude_l0_path=attitude_inputs["attitude_l0_path"], attitude_config=config)
    if expected is None:
        with pytest.raises(FileNotFoundError, match="SAA interval files not found"):
            generate_attitude(tmp_path / TRANSIENT_L0, tmp_path, **kwargs)
    else:
        with patch.object(attitude, "generate", return_value=tmp_path / "att.fits") as writer:
            generate_attitude(tmp_path / TRANSIENT_L0, tmp_path, **kwargs)
        assert writer.call_args.kwargs["saa_path"] == str(tmp_path / expected)


@pytest.mark.parametrize("source", ["direct", "durevt_file", "saa_file"])
def test_transient_attitude_output(tmp_path, attitude_inputs, source):
    kwargs = attitude_inputs.copy()
    if source == "direct":
        kwargs.pop("attitude_l0_path")   # Find the matching DC file automatically.
    else:
        saa = tmp_path / "saa.csv" if source == "saa_file" else kwargs["saa_path"]
        config = tmp_path / "attitude.yaml"
        config.write_text(f"ephemeris_file: {kwargs['ephemeris_path']}\n{source}: {saa}\n")
        kwargs = dict(attitude_l0_path=kwargs["attitude_l0_path"], attitude_config=config)
    output = Path(generate_attitude(tmp_path / TRANSIENT_L0, tmp_path / "products", **kwargs))
    assert output == tmp_path / "products/2026_06/260630000/current/cs260630000_att.fits"
    with fits.open(output, checksum=True) as hdus:
        assert [h.name for h in hdus] == ["PRIMARY", "SC_DATA"]
        assert hdus["SC_DATA"].data["START"].tolist() == [T0_MISSION]
        assert hdus["SC_DATA"].data["SC_POSITION"].tolist() == [[7e6, 0, 0]]
        assert hdus["SC_DATA"].data["IN_SAA"].tolist() == [True]


@pytest.mark.parametrize("name,message", [
    ("attitude_l0_path", "attitude L0"),
    ("ephemeris_path", "FD ephemeris"),
    ("saa_path", "SAA interval"),
])
def test_missing_attitude_input_fails(tmp_path, attitude_inputs, name, message):
    attitude_inputs[name] = tmp_path / "missing"
    with pytest.raises(FileNotFoundError, match=message):
        generate_attitude(tmp_path / TRANSIENT_L0, tmp_path, **attitude_inputs)


def test_missing_matching_dc_fails(tmp_path, attitude_inputs):
    attitude_inputs.pop("attitude_l0_path").unlink()
    for alert, day in ((4, 181), (3, 182)):
        (tmp_path / f"COSI_L0_transient_alert{alert}_2026_{day}_apid0x0DC_v01.dat").touch()
    with pytest.raises(FileNotFoundError, match="no APID 0x0DC"):
        generate_attitude(tmp_path / TRANSIENT_L0, tmp_path, **attitude_inputs)


#############################################################################
# Joblog, Catalog, and Background Tasks
#############################################################################

def test_joblog_then_catalog(tmp_path):
    bundle = tmp_path / "2026_06/20260630"
    product = bundle / "gct/cs20260630gct_l1a.fits"
    product.parent.mkdir(parents=True)
    fits.HDUList([fits.PrimaryHDU()]).writeto(product, checksum=True)
    joblog = Path(render_joblog(OBS_L0, tmp_path))
    assert joblog.name == "cs20260630_joblog.html"
    assert "20260630" in joblog.read_text()
    catalog = Path(generate_catfile(OBS_L0, tmp_path))
    assert catalog.name == "cs20260630_cat.fits"
    with fits.open(catalog) as hdus:
        assert set(hdus["CATALOG"].data["FILENAME"]) == {"gct/cs20260630gct_l1a.fits", joblog.name}


def test_transient_catalog_uses_icd_trigger_id(tmp_path):
    write_trigger(tmp_path)
    bundle = tmp_path / "products/2026_06/260630000/current"
    bundle.mkdir(parents=True)
    (bundle / "dummy.txt").write_text("x")
    output = Path(generate_catfile(tmp_path / TRANSIENT_L0, tmp_path / "products"))
    assert output == bundle / "cs260630000_cat.fits"


def test_daily_background_uses_own_l1a(tmp_path):
    root = tmp_path / "2026_06/20260630/gct"
    root.mkdir(parents=True)
    hits = [np.array(row, np.uint8) for row in ([0, 0], [0, 0, 2], [0])]
    detectors = [np.zeros(len(row), np.uint8) for row in hits]
    table = fits.BinTableHDU.from_columns([
        fits.Column(name="TIME", format="D", array=T0_MISSION + np.arange(3)),
        fits.Column(name="HITTYPE", format="PB()", array=hits),
        fits.Column(name="DETID", format="PB()", array=detectors),
    ], name="GCT_L1A")
    fits.HDUList([fits.PrimaryHDU(), table]).writeto(root / "cs20260630gct_l1a.fits", checksum=True)
    output = Path(generate_bkg(OBS_L0, tmp_path, timedel=10.))
    assert output.name == "cs20260630all_bkg.fits"
    with fits.open(output) as hdus:
        data = hdus["BACKGROUND_HK"].data
        assert data["SINGLESITE_RATE"][0][0] == pytest.approx(.2)   # Two events / 10 s.
        assert data["GUARDRING_RATE"][0][0] == pytest.approx(.1)    # One guard-ring hit / 10 s.


#############################################################################
# Instrument Housekeeping Task
#############################################################################

def test_hk_inputs_come_from_config(tmp_path):
    config = tmp_path / "housekeeping.yaml"
    config.write_text("ctm_file:\nstrip_map:\n")
    with pytest.raises(ValueError, match="not configured"):
        generate_instr_hk(OBS_L0, tmp_path, hk_config=config)
    config.write_text(f"ctm_file: {tmp_path}/ctm.xlsx\nstrip_map: {tmp_path}/strip.map\ninput_dir:\n")
    with pytest.raises(FileNotFoundError, match="ctm.xlsx"):
        generate_instr_hk(OBS_L0, tmp_path, hk_config=config)


def test_missing_hk_inputs_fail(tmp_path):
    with pytest.raises(FileNotFoundError):
        generate_instr_hk(OBS_L0, tmp_path, ctm_file="missing.xlsx", strip_map="missing.map")


def test_folder_without_hk_apids_fails(tmp_path, hk_inputs):
    (tmp_path / OBS_L0).touch()
    with pytest.raises(FileNotFoundError, match="no HK APID files"):
        generate_instr_hk(tmp_path / OBS_L0, tmp_path / "products", **hk_inputs)


def test_complete_daily_hk_report_succeeds(tmp_path, hk_inputs):
    (tmp_path / "COSI_L0_obs_2026_181_apid0x0C6_v01.dat").touch()
    files = {housekeeping.hk_name("20260630", kind): str(tmp_path / housekeeping.hk_name("20260630", kind))
             for kind in housekeeping.DAILY_KINDS}
    with patch.object(housekeeping, "generate_daily_set", return_value={"20260630": files}):
        summary = generate_instr_hk(tmp_path / OBS_L0, tmp_path / "products", **hk_inputs)
    assert "4 HK files for 1 days" in summary


@pytest.mark.skipif(not (CTM.is_file() and STRIP_MAP.is_file()), reason="CTM workbook / strip map not available")
def test_writes_bto_file_from_l0_folder(tmp_path):
    seconds = calendar.timegm((2026, 7, 1, 0, 0, 10)) - 315964800 + 18
    payloads = []
    for i in range(4):
        payload = bytearray(96)
        payload[0:8] = struct.pack(">II", seconds + i // 2, 0)
        payload[8] = i % 2   # BTO1 / BTO2 units.
        payloads.append(payload)
    write_l0(tmp_path / "COSI_L0_obs_2026_182_apid0x0D8_v01.dat", 0x0D8, payloads)
    (tmp_path / OBS_L0).touch()
    with pytest.raises(RuntimeError, match="HK product .*gct_gen"):
        generate_instr_hk(tmp_path / OBS_L0, tmp_path / "products", ctm_file=CTM, strip_map=STRIP_MAP)
    output = tmp_path / "products/20260701/auxil/cs20260701bto_gen_hk.fits"
    with fits.open(output, checksum=True) as hdus:
        assert [h.name for h in hdus[1:]] == ["BTO_HSK"]
        assert len(hdus["BTO_HSK"].data) == 2   # BTO1-unit packets only.
        assert "TEMP_DET_2" in hdus["BTO_HSK"].columns.names
