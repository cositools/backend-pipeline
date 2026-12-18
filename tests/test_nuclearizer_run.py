#############################################################################
# File    : test_nuclearizer_run.py
# Author  : WingYeung Ma
# Version : 2026-07-23 - Initial version.
# Notes   : Tests backend APID routing, naming, and config generation.
#############################################################################

#############################################################################
# Imports
#############################################################################

import subprocess
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from pipeline.nuclearizer_run import (
    NUCLEARIZER_APIDS,
    OBSERVATION_APIDS,
    TRANSIENT_APIDS,
    checkout_repository_file,
    nuclearizer_product_name,
    parse_l0_filename,
    prepare_nuclearizer_run,
)


#############################################################################
# Test Data
#############################################################################

TEMPLATE = """\
<NuclearizerData>
  <ModuleOptions>
    <XmlTagMeasurementLoaderL0><FileName>old-l0</FileName></XmlTagMeasurementLoaderL0>
    <XmlTagSaverMeasurementsFITSL1a><FileName>old-l1a</FileName></XmlTagSaverMeasurementsFITSL1a>
    <XmlTagEventSaver><FileName>old-tra</FileName></XmlTagEventSaver>
    <XmlTagSaverMeasurementsFITSL1b><FileName>old-l1b</FileName></XmlTagSaverMeasurementsFITSL1b>
    <XmlTagSaverMeasurementsFITSL2>
      <FileName>old-l2</FileName>
      <SAAFileName>old-saa</SAAFileName>
      <AttitudeFileName></AttitudeFileName>
    </XmlTagSaverMeasurementsFITSL2>
  </ModuleOptions>
</NuclearizerData>
"""


#############################################################################
# Backend Operation Tests
#############################################################################

class BackendOperationTests(unittest.TestCase):

    def test_apid_routing_matches_fsw_document(self) -> None:
        self.assertEqual(
            TRANSIENT_APIDS,
            frozenset({0x0DA, 0x0DB, 0x0DC, 0x0DD, 0x0DE}),
        )
        self.assertEqual(
            OBSERVATION_APIDS,
            frozenset({0x0E0, 0x0E1, 0x0E2, 0x0E3, 0x0E4}),
        )
        self.assertEqual(
            NUCLEARIZER_APIDS,
            frozenset({0x0DD, 0x0E2, 0x0E3}),
        )

    def test_parse_transient_l0_filename(self) -> None:
        info = parse_l0_filename(
            "COSI_L0_transient_alert2_2027_186_apid0x0dd_v01.dat"
        )

        self.assertEqual(info.product, "transient")
        self.assertEqual(info.observation_id, "20270705")
        self.assertEqual(info.apid, 0x0DD)
        self.assertEqual(info.version, 1)
        self.assertEqual(info.alert_number, 2)

    def test_parse_observation_l0_filename(self) -> None:
        info = parse_l0_filename(
            "COSI_L0_obs_2027_186_apid0x0E2_v03.dat"
        )

        self.assertEqual(info.product, "observation")
        self.assertEqual(info.observation_id, "20270705")
        self.assertEqual(info.apid, 0x0E2)
        self.assertEqual(info.version, 3)
        self.assertIsNone(info.alert_number)

    def test_reject_apid_in_wrong_product_filename(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            "not a documented observation APID",
        ):
            parse_l0_filename(
                "COSI_L0_obs_2027_186_apid0x0DD_v01.dat"
            )

    def test_product_name_uses_archive_convention(self) -> None:
        self.assertEqual(
            nuclearizer_product_name("20270705", "L1A"),
            "cs20270705gct_l1a.fits",
        )
        self.assertEqual(
            nuclearizer_product_name("270705000", "L2"),
            "cs270705000gct_l2.fits",
        )

    def test_prepare_run_renders_all_runtime_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            l0_path = (
                root
                / "COSI_L0_transient_alert1_2027_186_apid0x0DD_v01.dat"
            )
            l0_path.write_bytes(b"test")
            # The alert's 0x0DA file: T0 2027-07-05 00:00:00 UTC -> trigger ID 270705000
            t0_gps = 1814745600 - 315964800 + 18
            data = struct.pack(">IIII", t0_gps, 0, t0_gps, 0)
            (root / "COSI_L0_transient_alert1_2027_186_apid0x0DA_v01.dat").write_bytes(
                struct.pack(">HHH", 0x08DA, 0xC000, len(data) - 1) + data)
            template_root = root / "config/backend/template"
            template_path = template_root / "20270705/L0_to_L2_transient.cfg"
            template_path.parent.mkdir(parents=True)
            template_path.write_text(TEMPLATE, encoding="utf-8")
            saa_path = root / "cosi_view_intervals.csv"
            saa_path.write_text(
                "Event,Start,End,Duration,_interval\n",
                encoding="utf-8",
            )

            generated_path = Path(
                prepare_nuclearizer_run(
                    l0_file=l0_path,
                    template_config=template_root,
                    saa_file=saa_path,
                    output_root=root / "products",
                    generated_config_root=root / "config/backend/generated",
                )
            )

            self.assertEqual(
                generated_path,
                root / "config/backend/generated/20270705"
                / f"{l0_path.stem}_nuclearizer.cfg",
            )
            self.assertEqual(template_path.read_text(), TEMPLATE)
            generated = ElementTree.parse(generated_path).getroot()
            options = generated.find("./ModuleOptions")
            self.assertIsNotNone(options)
            self.assertEqual(
                options.findtext(
                    "./XmlTagMeasurementLoaderL0/FileName"
                ),
                str(l0_path),
            )
            self.assertEqual(
                options.findtext(
                    "./XmlTagSaverMeasurementsFITSL1a/FileName"
                ),
                str(
                    root
                    / "products/2027_07/270705000/current"
                    / "cs270705000gct_l1a.fits"
                ),
            )
            self.assertEqual(
                options.findtext(
                    "./XmlTagSaverMeasurementsFITSL1b/FileName"
                ),
                str(
                    root
                    / "products/2027_07/270705000/current"
                    / "cs270705000gct_l1b.fits"
                ),
            )
            self.assertEqual(
                options.findtext(
                    "./XmlTagSaverMeasurementsFITSL2/FileName"
                ),
                str(
                    root
                    / "products/2027_07/270705000/current"
                    / "cs270705000gct_l2.fits"
                ),
            )
            
            self.assertEqual(
                options.findtext(
                    "./XmlTagSaverMeasurementsFITSL2/SAAFileName"
                ),
                str(generated_path.parent / f"{l0_path.stem}_saa_intervals.csv"),
            )
            # The .tra event file is not an archive product: work/, beside current/.
            self.assertEqual(
                options.findtext("./XmlTagEventSaver/FileName"),
                str(root / "products/2027_07/270705000/work/cs270705000gct_l1b.tra"),
            )
            
            # No attitude file yet: the L2 Galactic columns will be NaN
            self.assertEqual(options.findtext("./XmlTagSaverMeasurementsFITSL2/AttitudeFileName"), "")

            # With the burst attitude file from write_attitude in the bundle, Nuclearizer gets it
            attitude_path = root / "products/2027_07/270705000/current/cs270705000_att.fits"
            attitude_path.write_bytes(b"attitude")
            generated_path = Path(prepare_nuclearizer_run(
                l0_file=l0_path, template_config=template_root, saa_file=saa_path,
                output_root=root / "products", generated_config_root=root / "config/backend/generated",
            ))
            options = ElementTree.parse(generated_path).getroot().find("./ModuleOptions")
            self.assertEqual(options.findtext("./XmlTagSaverMeasurementsFITSL2/AttitudeFileName"), str(attitude_path))

    def test_dated_template_must_match_the_l0_observation_date(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            template_root = root / "template"
            wrong_date = template_root / "20270704/L0_to_L2_transient.cfg"
            wrong_date.parent.mkdir(parents=True)
            wrong_date.write_text(TEMPLATE)
            l0_path = root / "COSI_L0_transient_alert1_2027_186_apid0x0DD_v01.dat"
            l0_path.write_bytes(b"test")
            with self.assertRaisesRegex(
                FileNotFoundError, "20270705/L0_to_L2_transient.cfg"
            ):
                prepare_nuclearizer_run(
                    l0_file=l0_path,
                    template_config=template_root,
                    saa_file=root / "saa.csv",
                    output_root=root / "products",
                    generated_config_root=root / "generated",
                )

    def test_missing_required_xml_field_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            l0_path = root / "COSI_L0_obs_2027_186_apid0x0E2_v01.dat"
            l0_path.write_bytes(b"test")
            template_path = root / "L0_to_L2.cfg"
            template_path.write_text(
                TEMPLATE.replace("<SAAFileName>old-saa</SAAFileName>", "")
            )
            saa_path = root / "saa.csv"
            saa_path.touch()
            with self.assertRaisesRegex(ValueError, "template is missing .*SAAFileName"):
                prepare_nuclearizer_run(
                    l0_path, template_path, saa_path, root / "products", root / "generated",
                )

    def test_prepare_run_accepts_primary_observation_apid(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            l0_path = root / "COSI_L0_obs_2027_186_apid0x0E2_v01.dat"
            l0_path.write_bytes(b"test")
            template_path = root / "L0_to_L2.cfg"
            template_path.write_text(TEMPLATE, encoding="utf-8")
            saa_path = root / "cosi_view_intervals.csv"
            saa_path.write_text(
                "Event,Start,End,Duration,_interval\n",
                encoding="utf-8",
            )

            generated_path = prepare_nuclearizer_run(
                l0_file=l0_path,
                template_config=template_path,
                saa_file=saa_path,
                output_root=root / "products",
                generated_config_root=root / "configs",
            )

            self.assertTrue(Path(generated_path).is_file())
            l2_path = ElementTree.parse(generated_path).findtext(
                "./ModuleOptions/XmlTagSaverMeasurementsFITSL2/FileName"
            )
            self.assertEqual(
                l2_path, str(root / "products/2027_07/20270705/gct/cs20270705gct_l2.fits")
            )

    def test_prepare_run_accepts_ancillary_observation_apid(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            l0_path = root / "COSI_L0_obs_2027_186_apid0x0E3_v01.dat"
            l0_path.write_bytes(b"test")
            template_path = root / "L0_to_L2.cfg"
            template_path.write_text(TEMPLATE, encoding="utf-8")
            saa_path = root / "cosi_view_intervals.csv"
            saa_path.write_text(
                "Event,Start,End,Duration,_interval\n",
                encoding="utf-8",
            )

            generated_path = prepare_nuclearizer_run(
                l0_file=l0_path,
                template_config=template_path,
                saa_file=saa_path,
                output_root=root / "products",
                generated_config_root=root / "configs",
            )

            self.assertTrue(Path(generated_path).is_file())


if __name__ == "__main__":
    unittest.main()
