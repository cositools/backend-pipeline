### Exercise preparation with real COSIpy response bins and native FITS inputs.

import json
from pathlib import Path

import numpy as np
import pytest
import yaml
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers

pytest.importorskip("cosipy")
from cosipy import test_data
from cosipy.response import FullDetectorResponse
from histpy import Histogram

from pipeline.ged_preparation import prepare_ged
from test_attitude_to_orientation import make_attitude

iers.conf.auto_download = False


def make_events(path, time):
    # One Compton event in the cosipy event format
    phi = np.arccos(1 - 510.9989500015 * (1 / 300 - 1 / 400))
    columns = [
        fits.Column(name="Energies", format="D", unit="keV", array=[400.0]),
        fits.Column(name="TimeTags", format="D", unit="s", array=[time]),
        fits.Column(name="Phi", format="D", unit="rad", array=[phi]),
        fits.Column(name="Chi local", format="D", unit="rad", array=[np.pi]),
        fits.Column(name="Psi local", format="D", unit="rad", array=[np.pi / 2]),
        fits.Column(name="Distance", format="D", unit="cm", array=[1.0]),
        fits.Column(name="Compton Seq", format="B", array=[2]),
        fits.Column(name="EVENTID", format="K", array=[42]),
    ]
    events = fits.BinTableHDU.from_columns(columns, name="EVENTS")
    events.header.update(TIMESYS="UTC", TIMEUNIT="s", MJDREFI=40587, MJDREFF=0.0, COORDSYS="SPACECRAFT")
    fits.HDUList([fits.PrimaryHDU(), events]).writeto(path)
    return path


@pytest.fixture
def inputs(tmp_path):
    attitude = make_attitude(tmp_path / "att.fits")
    response_path = test_data.path / "test_full_detector_response.h5"
    with FullDetectorResponse.open(response_path) as response:
        axes = [response.axes[label] for label in ("Em", "Phi", "PsiChi")]
        values = np.ones([axis.nbins for axis in axes])
        Histogram(axes, contents=values / values.sum() * 10, sparse=False).write(tmp_path / "bg.hdf5")
    start = float(Time(60676, format="mjd", scale="tt").unix)
    # The event is 1 s into the 2 s window
    events = make_events(tmp_path / "events.fits", start + 1)
    settings = {
        "test_only": True, "attitude_file": str(attitude), "response_file": str(response_path),
        "background_file": str(tmp_path / "bg.hdf5"), "background_exposure_s": 10,
        "tstart": start, "tstop": start + 2, "quaternion_frame": "icrs",
        "quaternion_order": "xyzw", "tsmap_nside": 2,
    }
    return events, settings, tmp_path / "out"


def test_preparation_keeps_single_event_and_scales_background(inputs):
    events, settings, out = inputs
    originals = {p: p.read_bytes() for p in (events, Path(settings["attitude_file"]), Path(settings["background_file"]))}
    config_path = Path(prepare_ged(events, out, settings))
    config = yaml.safe_load(config_path.read_text())
    observed = Histogram.open(config["prepared_data"]["data_path"])
    background = Histogram.open(config["prepared_data"]["background_model_path"])
    assert observed.contents.sum() == 1
    assert background.contents.sum() == pytest.approx(2)
    summary = json.loads(config_path.with_name("preparation.json").read_text())
    assert summary["events_in_window"] == summary["events_binned"] == 1
    assert summary["events_outside_response"] == 0
    with fits.open(config["source_path"], checksum=True) as hs:
        assert hs["EVENTS"].data["EVENTID"].tolist() == [42]
        assert hs["EVENTS"].header["TESTDATA"]
        assert hs["EVENTS"].verify_checksum() == 1
        assert hs["EVENTS"].header["DATE-OBS"] == Time(settings["tstart"], format="unix").utc.isot
        assert hs["EVENTS"].header["TSTOP"] == settings["tstop"]
    assert all(p.read_bytes() == content for p, content in originals.items())


def test_retry_uses_separate_outputs(inputs):
    events, settings, out = inputs
    first = Path(prepare_ged(events, out, settings))
    before = first.read_bytes()
    second = Path(prepare_ged(events, out, settings))
    assert first.parent != second.parent
    assert first.read_bytes() == before


@pytest.mark.parametrize("change, message", [
    ({"test_only": False}, "TESTDATA"),
    ({"background_exposure_s": 0}, "exposure"),
    ({"tstop": float("nan")}, "finite"),
    ({"tstop": "outside"}, "convert"),
])

def test_invalid_settings_fail_without_a_handoff(inputs, change, message):
    events, settings, out = inputs
    settings.update(change)
    with pytest.raises(ValueError, match=message):
        prepare_ged(events, out, settings)
    assert not list(out.glob("*/config.yaml"))


def test_window_does_not_silently_use_all_events(inputs):
    events, settings, out = inputs
    settings["tstop"] = settings["tstart"] + 0.5
    with pytest.raises(ValueError, match="No Compton events"):
        prepare_ged(events, out, settings)


def test_attitude_coverage_is_required(inputs):
    events, settings, out = inputs
    settings["tstop"] += 10
    with pytest.raises(ValueError, match="Attitude does not cover"):
        prepare_ged(events, out, settings)
