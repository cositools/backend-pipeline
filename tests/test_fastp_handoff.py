#############################################################################
# File    : test_fastp_handoff.py
# Author  : WingYeung Ma
# Version : 2026-11-26 - Initial version.
# Notes   : Tests the GeD settings merge for the FasTP handoff
#############################################################################

import hashlib
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pipeline.fastp_handoff import prepare_ged_inputs


def expected_run_id(dag_id, run_id):
    return "backend__" + hashlib.sha256(f"{dag_id}/{run_id}".encode()).hexdigest()


class EmptySettingsTests(unittest.TestCase):
    def test_empty_settings_are_an_error_not_a_silent_skip(self):
        for settings in ('{}', '[]'):
            with self.subTest(settings=settings):
                with self.assertRaisesRegex(ValueError, 'missing'):
                    prepare_ged_inputs('not-read.cfg', settings, '', '', 'backend', 'run1')


class SettingsMergeTests(unittest.TestCase):


    def setUp(self):
        import json, tempfile
        self.json = json
        self.tmp = tempfile.TemporaryDirectory()
        self.station = Path(self.tmp.name) / 'station.yaml'
        self.station.write_text('response_file: /r.h5\nbackground_file: /b.hdf5\n')
        self.derived = json.dumps({'window': {'tstart': 1.0, 'tstop': 9.0, 'trigger_time': 1.0},
                                   'attitude_file': '/att.fits'})

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_keys_are_named(self):
        with self.assertRaisesRegex(ValueError, "missing \\['tstart', 'tstop', 'attitude_file'\\]"):
            prepare_ged_inputs('not-read.cfg', 'null', str(self.station), '', 'backend', 'run1')

    def test_station_file_plus_alert_values_is_complete(self):

        with self.assertRaises(FileNotFoundError):
            prepare_ged_inputs('missing.cfg', 'null', str(self.station), '', 'backend', 'run1', self.derived)

    def test_manual_conf_can_supply_what_the_alert_lacks(self):
        conf = self.json.dumps({'attitude_file': '/manual_att.fits'})
        derived = self.json.dumps({'window': {'tstart': 1.0, 'tstop': 9.0}, 'attitude_file': None})
        with self.assertRaises(FileNotFoundError):
            prepare_ged_inputs('missing.cfg', conf, str(self.station), '', 'backend', 'run1', derived)


    def test_preparation_uses_station_then_burst_then_manual_settings(self):
        config_path = Path(self.tmp.name) / 'nuclearizer.cfg'
        config_path.write_text(
            '<NuclearizerData><ModuleOptions><XmlTagSaverMeasurementsFITSL2>'
            '<FileName>L2/events.fits</FileName>'
            '</XmlTagSaverMeasurementsFITSL2></ModuleOptions></NuclearizerData>'
        )
        prepare = Mock(return_value='/prepared/config.yaml')
        convert = Mock(return_value=Path('/events/events_all.fits'))
        validate = Mock()
        overrides = self.json.dumps({'tstart': 2.0})
        modules = {
            'pipeline.ged_preparation': SimpleNamespace(prepare_ged=prepare),
            'pipeline.nuclearizer_l2_to_cosipy_event': SimpleNamespace(convert_l2_to_events=convert),
            'ged_functions': SimpleNamespace(validate_prepared_inputs=validate),
        }
        with patch.dict(sys.modules, modules), patch.object(sys, 'path', sys.path.copy()):
            result = prepare_ged_inputs(
                str(config_path), overrides, str(self.station),
                '/fastp', 'backend', 'run1', self.derived,
            )
            
        # The L2 is converted first, and prepare_ged gets the cosipy events
        l2_path, events_path = convert.call_args.args
        self.assertEqual(l2_path, Path(self.tmp.name).resolve() / 'L2/events.fits')
        self.assertEqual(events_path.name, 'events_all.fits')
        prepared_events, output_dir, settings = prepare.call_args.args
        self.assertEqual(prepared_events, Path('/events/events_all.fits'))
        self.assertEqual(output_dir.name, expected_run_id('backend', 'run1'))
        self.assertEqual(settings, {
            'response_file': '/r.h5', 'background_file': '/b.hdf5',
            'tstart': 2.0, 'tstop': 9.0, 'trigger_time': 1.0,
            'attitude_file': '/att.fits',
        })
        self.assertEqual(result['run_id'], expected_run_id('backend', 'run1'))
        validate.assert_called_once_with('/prepared/config.yaml')


if __name__ == '__main__':
    unittest.main()
