#############################################################################
# File    : test_aux_products.py
# Author  : WingYeung Ma
# Version : 2026-08-11 - Initial version.
# Notes   : Tests auxiliary bundle tasks (attitude failures, joblog,
#           catalog). Requires auxiliary + astropy (COSI-SDC shared
#           venv provides both).
#############################################################################

#############################################################################
# Imports
#############################################################################

import binascii
import calendar
import struct
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

COSI_SDC_ROOT = str(Path(__file__).resolve().parents[3] / "COSI-SDC")
os.environ.setdefault("COSI_SDC_ROOT", COSI_SDC_ROOT)
sys.path.insert(0, os.environ["COSI_SDC_ROOT"])

COSI_SDC_TOOLS_DIR = str(Path(__file__).resolve().parents[4] / "sdc" / "Tools")
os.environ.setdefault("COSI_SDC_TOOLS_DIR", COSI_SDC_TOOLS_DIR)

from pipeline.aux_products import (
    generate_attitude,
    generate_bkg,
    generate_catfile,
    generate_instr_hk,
    render_joblog,
    run_auxiliary_writer,
)

OBS_L0 = "COSI_L0_obs_2026_181_apid0x0E2_v01.dat"
TRANSIENT_L0 = "COSI_L0_transient_alert3_2026_181_apid0x0DD_v01.dat"
T0_UNIX = calendar.timegm((2026, 6, 30, 0, 0, 0))   # trigger ID 260630000


def write_trigger(folder, t0_unix=T0_UNIX):
    gps = t0_unix - 315964800 + 18
    data = struct.pack(">IIII", gps, 0, gps, 0)
    packet = struct.pack(">HHH", 0x08DA, 0xC000, len(data) - 1) + data
    content = struct.pack(">IHHIII", 0x434F5349, 1, 0x0DA, t0_unix, t0_unix, 1) + packet
    (Path(folder) / TRANSIENT_L0.replace("0x0DD", "0x0DA")).write_bytes(
        content + struct.pack(">H", binascii.crc_hqx(content, 0xFFFF)))


#############################################################################
# Attitude Task
#############################################################################

class TestGenerateAttitude(unittest.TestCase):

    def setUp(self):
        self.env = patch.dict(os.environ, {"COSI_ATT_L0_FILE": "", "COSI_FD_EPHEMERIS_FILE": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_daily_run_rejects_attitude(self):
        with self.assertRaises(ValueError) as ctx:
            generate_attitude(OBS_L0, "/tmp/out")
        self.assertIn("transient-alert runs", str(ctx.exception))

    def test_unconfigured_feeds_fail(self):
        with self.assertRaises(ValueError) as ctx:
            generate_attitude(TRANSIENT_L0, "/tmp/out")
        self.assertIn("not configured", str(ctx.exception))

    def test_missing_matching_dc_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            fd = Path(tmp) / "fd.csv"
            fd.touch()
            for name in ("COSI_L0_transient_alert4_2026_181_apid0x0DC_v01.dat",
                         "COSI_L0_transient_alert3_2026_182_apid0x0DC_v01.dat"):
                (Path(tmp) / name).touch()
            with self.assertRaises(FileNotFoundError) as ctx:
                generate_attitude(Path(tmp) / TRANSIENT_L0, tmp, ephemeris_path=fd)
            self.assertIn("no APID 0x0DC", str(ctx.exception))

    def test_required_attitude_failure_reaches_external_runner(self):
        # Missing ephemeris must raise an error, rather than exit with the skip code.
        with self.assertRaisesRegex(ValueError, "not configured"):
            run_auxiliary_writer(
                "generate_attitude",
                {"reference_l0_path": TRANSIENT_L0, "output_root": "/tmp/out"},
                str(Path(__file__).resolve().parents[1] / "src"),
                {},
            )

    def test_transient_run_generates_from_dc_l0(self):
        from astropy.io import fits
        from auxiliary.src import fitsbase

        trigger = calendar.timegm((2026, 6, 30, 0, 0, 0)) - fitsbase.MISSION_EPOCH_UNIX
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            
        
            unix = fitsbase.MISSION_EPOCH_UNIX + trigger
            payload = struct.pack(">III4f", unix + 1, 0, unix, 0.0, 0.0, 0.0, 1.0)
            packet = struct.pack(">HHH", 0x08DC, 0xC001, len(payload) - 1) + payload
            content = struct.pack(">IHHIII", 0x434F5349, 1, 0x0DC, unix, unix + 1, 1) + packet
            dc_file = tmp_path / "COSI_L0_transient_alert3_2026_181_apid0x0dc_v01.dat"
            dc_file.write_bytes(content + struct.pack(">H", binascii.crc_hqx(content, 0xFFFF)))
            write_trigger(tmp_path)
            fd_file = tmp_path / "fd.csv"
            fd_file.write_text("\n".join(
                f"{trigger + offset},7e6,0,0,0,7545,0"
                for offset in range(-4000, 4001, 60)
            ))

            out = generate_attitude(
                tmp_path / TRANSIENT_L0, tmp_path / "products",
                ephemeris_path=fd_file,
            )
            out_path = Path(out)
            self.assertEqual(out_path.name, "cs260630000_att.fits")
            self.assertEqual(out_path.parent, tmp_path / "products/2026_06/260630000/current")
            with fits.open(out_path, checksum=True) as hdul:
                self.assertEqual([h.name for h in hdul], ["PRIMARY", "ATTITUDE", "ORBIT"])
                self.assertEqual(hdul["ATTITUDE"].data["TIME"].tolist(), [trigger])
                self.assertGreater(len(hdul["ORBIT"].data), 1)

            
            with patch.dict(os.environ, {"COSI_ATT_L0_FILE": str(dc_file),
                                         "COSI_FD_EPHEMERIS_FILE": str(fd_file)}):
                self.assertEqual(generate_attitude(tmp_path / TRANSIENT_L0, tmp_path / "products"), out)

    def test_invalid_configured_input_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            dc = Path(tmp) / "missing.dat"
            with self.assertRaises(FileNotFoundError):
                generate_attitude(TRANSIENT_L0, tmp, attitude_l0_path=dc, ephemeris_path="missing.csv")


#############################################################################
# Joblog + Catalog Tasks
#############################################################################

class TestJoblogAndCatalog(unittest.TestCase):

    def test_joblog_then_catalog(self):
        from astropy.io import fits as astropy_fits

        with tempfile.TemporaryDirectory() as tmp:
            output_root = Path(tmp)
            bundle = output_root / "2026_06" / "20260630"
            (bundle / "gct").mkdir(parents=True)
            astropy_fits.HDUList([astropy_fits.PrimaryHDU()]).writeto(
                bundle / "gct" / "cs20260630gct_l1a.fits", checksum=True,
            )

            joblog = Path(render_joblog(OBS_L0, output_root))
            self.assertEqual(joblog.name, "cs20260630_joblog.html")
            self.assertIn("20260630", joblog.read_text())

            catalog = Path(generate_catfile(OBS_L0, output_root))
            self.assertEqual(catalog.name, "cs20260630_cat.fits")

            from astropy.io import fits
            with fits.open(catalog) as hdul:
                names = list(hdul["CATALOG"].data["FILENAME"])
            # catalog covers the products AND the joblog, never itself
            self.assertIn("gct/cs20260630gct_l1a.fits", names)
            self.assertIn("cs20260630_joblog.html", names)
            self.assertNotIn("cs20260630_cat.fits", names)

    def test_transient_catalog_uses_icd_trigger_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_root = Path(tmp) / "products"
            write_trigger(tmp)
            bundle = output_root / "2026_06" / "260630000" / "current"
            bundle.mkdir(parents=True)
            (bundle / "dummy.txt").write_text("x")

            catalog = Path(generate_catfile(Path(tmp) / TRANSIENT_L0, output_root))
            self.assertEqual(catalog.name, "cs260630000_cat.fits")
            self.assertEqual(catalog.parent, bundle)


#############################################################################
# Background + Instrument HK Tasks
#############################################################################

class TestGenerateBkg(unittest.TestCase):

    def test_transient_run_rejects_daily_writer(self):
        with self.assertRaises(ValueError) as ctx:
            generate_bkg(TRANSIENT_L0, "/tmp/out")
        self.assertIn("daily-bundle", str(ctx.exception))

    def test_daily_run_generates_from_own_l1a(self):
        import numpy as np
        from astropy.io import fits as afits

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "2026_06" / "20260630" / "gct"
            root.mkdir(parents=True)
            
            t0 = 18_748_800.0
            cols = [
                afits.Column(name="TIME", format="D", array=np.array([t0, t0 + 1, t0 + 2])),
                afits.Column(name="HITTYPE", format="PB()",
                             array=[np.array([0, 0], dtype=np.uint8),
                                    np.array([0, 0, 2], dtype=np.uint8),
                                    np.array([0], dtype=np.uint8)]),
                afits.Column(name="DETID", format="PB()",
                             array=[np.array([0, 0], dtype=np.uint8),
                                    np.array([0, 0, 0], dtype=np.uint8),
                                    np.array([0], dtype=np.uint8)]),
            ]
            hdu = afits.BinTableHDU.from_columns(cols, name="GED_L1A")
            afits.HDUList([afits.PrimaryHDU(), hdu]).writeto(
                root / "cs20260630gct_l1a.fits", checksum=True)

            out = Path(generate_bkg(OBS_L0, tmp, timedel=10.0))
            self.assertEqual(out.name, "cs20260630all_bkg.fits")
            with afits.open(out) as hdul:
                data = hdul["BACKGROUND_HK"].data
                # event 1: two non-GR hits in one det -> single-site in layer 0
                self.assertAlmostEqual(float(data["SINGLESITE_RATE"][0][0]), 0.2, places=6)  # 2 events / 10 s
                self.assertAlmostEqual(float(data["GUARDRING_RATE"][0][0]), 0.1, places=6)   # 1 GR hit / 10 s


class TestGenerateInstrHk(unittest.TestCase):

    CTM = Path(os.getenv("COSI_TEST_CTM_FILE", Path.home() / "Downloads/COSI_FSW_014_CTM_HKP_COSIfest.xlsx"))
    STRIP_MAP = Path(os.getenv("COSI_TEST_STRIP_MAP", Path.home() / "Downloads/strip-map-FM-payload.map"))

    def setUp(self):
        self.env = patch.dict(os.environ, {
            "COSI_HK_INPUT_DIR": "", "COSI_HK_CTM_FILE": "", "COSI_HK_STRIP_MAP": "",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_transient_run_rejects_daily_writer(self):
        with self.assertRaises(ValueError) as ctx:
            generate_instr_hk(TRANSIENT_L0, "/tmp/out")
        self.assertIn("daily-bundle", str(ctx.exception))

    def test_unconfigured_conversion_inputs_fail(self):
        with self.assertRaises(ValueError) as ctx:
            generate_instr_hk(OBS_L0, "/tmp/out")
        self.assertIn("not configured", str(ctx.exception))

    def test_invalid_configured_input_fails(self):
        with self.assertRaises(FileNotFoundError):
            generate_instr_hk(OBS_L0, "/tmp/out", ctm_file="missing.xlsx", strip_map="missing.map")

    def test_folder_without_hk_apids_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ctm.xlsx").touch()
            (root / "strip.map").touch()
            (root / OBS_L0).touch()   # primary science only, no HK APIDs
            with self.assertRaises(FileNotFoundError) as ctx:
                generate_instr_hk(str(root / OBS_L0), root / "products",
                                  ctm_file=root / "ctm.xlsx", strip_map=root / "strip.map")
            self.assertIn("no HK APID files", str(ctx.exception))

    def test_complete_daily_report_succeeds(self):
        from auxiliary.src.instr_hk import icd_hk

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctm = root / "ctm.xlsx"
            strip_map = root / "strip.map"
            ctm.touch()
            strip_map.touch()
            (root / "COSI_L0_obs_2026_181_apid0x0C6_v01.dat").touch()
            files = {
                icd_hk.hk_name("20260630", kind): str(root / icd_hk.hk_name("20260630", kind))
                for kind in icd_hk.DAILY_KINDS
            }
            with patch.object(icd_hk, "generate_daily_set", return_value={"20260630": files}):
                summary = generate_instr_hk(
                    root / OBS_L0, root / "products", ctm_file=ctm, strip_map=strip_map,
                )
            self.assertIn("4 HK files for 1 days", summary)

    def test_writes_bto_file_from_l0_folder(self):
        if not (self.CTM.is_file() and self.STRIP_MAP.is_file()):
            self.skipTest("CTM workbook / strip map not available")
        from astropy.io import fits

        sec_2026_07_01 = calendar.timegm((2026, 7, 1, 0, 0, 10)) - 315964800 + 18   # GPS seconds
        packets = b""
        for i in range(4):
            payload = bytearray(96)   # >= the 82 bytes the 0x0D8 fields occupy
            payload[0:8] = struct.pack(">II", sec_2026_07_01 + i // 2, 0)
            payload[8] = i % 2                       # bto_id BTO1 / BTO2
            packets += struct.pack(">HHH", 0x0800 | 0x0D8, 0xC000 | i, len(payload) - 1) + bytes(payload)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / OBS_L0).touch()
            content = struct.pack(">IHHIII", 0x434F5349, 1, 0x0D8, 0, 0, 4) + packets
            (root / "COSI_L0_obs_2026_182_apid0x0D8_v01.dat").write_bytes(
                content + struct.pack(">H", binascii.crc_hqx(content, 0xFFFF)))

            with self.assertRaisesRegex(RuntimeError, "HK product .*gct_gen"):
                generate_instr_hk(str(root / OBS_L0), root / "products",
                                  ctm_file=self.CTM, strip_map=self.STRIP_MAP)
            out = root / "products" / "20260701" / "auxil" / "cs20260701bto_gen_hk.fits"
            with fits.open(out, checksum=True) as hdul:
                self.assertEqual([h.name for h in hdul[1:]], ["BTO_HSK"])
                self.assertEqual(len(hdul["BTO_HSK"].data), 2)   # BTO1-unit packets only
                self.assertIn("TEMP_DET_2", hdul["BTO_HSK"].columns.names)


#############################################################################
# Runner
#############################################################################

if __name__ == "__main__":
    unittest.main()
