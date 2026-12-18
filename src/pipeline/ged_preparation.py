### Prepare a run-specific GeD handoff from backend L2 and explicit science inputs.

import json
import logging
from pathlib import Path
import tempfile

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.time import Time
import numpy as np
import yaml

from pipeline.attitude_to_orientation import convert_attitude

log = logging.getLogger(__name__)


def _write_event_window(input_file, events_path, start, stop, test_only):
    # Select the half-open interval [start, stop) and keep the input unchanged.
    with fits.open(input_file) as hdus:
        all_events = len(hdus["EVENTS"].data)
        time = hdus["EVENTS"].data["TimeTags"]
        selected = hdus["EVENTS"].data[(time >= start) & (time < stop)].copy()
        if not len(selected):
            raise ValueError("No Compton events in the requested GeD interval")
        hdus["EVENTS"].data = selected
        for hdu in hdus:
            hdu.header["TESTDATA"] = test_only
        hdus["EVENTS"].header.update({
            "TSTART": start, "TSTOP": stop,
            "DATE-OBS": Time(start, format="unix").utc.isot,
            "DATE-END": Time(stop, format="unix").utc.isot,
        })
        hdus.writeto(events_path, checksum=True)
    return selected, all_events


def _bin_events(selected, axes):
    from histpy import Histogram
    from scoords import SpacecraftFrame

    observed = Histogram(axes, sparse=False)
    coords = SkyCoord(lon=selected["Chi local"] * u.rad,
                      lat=(np.pi / 2 - selected["Psi local"]) * u.rad,
                      frame=SpacecraftFrame())
    observed.fill(selected["Energies"] * u.keV, selected["Phi"] * u.rad, coords)
    return observed


def _prepare_background(background_file, axes, start, stop, exposure):
    from histpy import Histogram
    from scoords import SpacecraftFrame

    background = Histogram.open(background_file).to_dense(copy=False)
    if "Time" in background.axes.labels and exposure is None:
        edges = background.axes["Time"].edges.to_value(u.s)
        if not np.allclose([edges[0], edges[-1]], [start, stop], rtol=0, atol=1e-6):
            raise ValueError("Background interval differs; supply its reference exposure to scale it")
    for label, required in zip(("Em", "Phi", "PsiChi"), axes):
        axis = background.axes[label]
        if label == "PsiChi":
            if (axis.nside != required.nside or axis.scheme.lower() != required.scheme.lower()
                    or not isinstance(axis.coordsys, SpacecraftFrame)):
                raise ValueError("Background PsiChi bins/frame do not match the response")
        else:
            edges = axis.edges.to_value(required.unit)
            if edges.shape != required.edges.shape or not np.allclose(edges, required.edges.value):
                raise ValueError(f"Background {label} bins do not match the response")
    raw = np.asarray(background.contents)
    if np.any(~np.isfinite(raw)) or np.any(raw < 0):
        raise ValueError("Background counts must be finite and nonnegative")
    background = background.project(["Em", "Phi", "PsiChi"])
    if exposure is not None:
        exposure = float(exposure)
        if not np.isfinite(exposure) or exposure <= 0:
            raise ValueError("background_exposure_s must be finite and positive")
        background = background * ((stop - start) / exposure)
    return background


def prepare_ged(events_file, output_root, settings):
    from cosipy import SpacecraftHistory
    from cosipy.response import FullDetectorResponse
    from scoords import SpacecraftFrame

    # Validate the requested interval and its input files.
    start, stop = float(settings["tstart"]), float(settings["tstop"])
    if not np.isfinite([start, stop]).all() or start >= stop:
        raise ValueError("GeD interval must be finite and increasing Unix seconds")
    paths = {key: Path(value).resolve() for key, value in {
        "events_file": events_file, "attitude_file": settings["attitude_file"],
        "response_file": settings["response_file"], "background_file": settings["background_file"],
    }.items()}
    for key, path in paths.items():
        if not path.is_file():
            raise FileNotFoundError(f"GeD {key} does not exist: {path}")
    test_only = bool(settings.get("test_only", False))
    with fits.open(paths["attitude_file"]) as hdus:
        if any(h.header.get("TESTDATA", False) for h in hdus) and not test_only:
            raise ValueError("TESTDATA attitude requires test_only=true")

    output_root = Path(output_root).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="prepared_", dir=output_root))
    data_dir = run / "data"
    data_dir.mkdir()
    # Prepare attitude and select the events inside the requested interval.
    orientation_path = convert_attitude(
        paths["attitude_file"], run / "orientation.fits",
        frame=settings["quaternion_frame"], quaternion_order=settings["quaternion_order"],
    )
    if test_only:
        with fits.open(orientation_path, mode="update") as hdus:
            for hdu in hdus:
                hdu.header["TESTDATA"] = True
                hdu.add_checksum()
    orientation = SpacecraftHistory.open(orientation_path)
    if start < orientation.tstart.unix - 1e-6 or stop > orientation.tstop.unix + 1e-6:
        raise ValueError("Attitude does not cover the GeD interval")
    events_path = run / "events_window.fits"
    selected, all_events = _write_event_window(paths["events_file"], events_path, start, stop, test_only)

    # Bin the events and scale the background to the same exposure.
    with FullDetectorResponse.open(paths["response_file"]) as response:
        axes = [response.axes[label] for label in ("Em", "Phi", "PsiChi")]
        if not isinstance(axes[2].coordsys, SpacecraftFrame):
            raise ValueError("GeD preparation requires a detector-local response")
        observed = _bin_events(selected, axes)
        background = _prepare_background(paths["background_file"], axes, start, stop,
                                         settings.get("background_exposure_s"))
        counts, expected = np.asarray(observed.contents), np.asarray(background.contents)
        if counts.sum() <= 0 or expected.sum() <= 0:
            raise ValueError("Observed events and background expectation must both be positive")
        if np.any((counts > 0) & (expected <= 0)):
            raise ValueError("Background expectation is zero where events are observed")
        observed_path, background_path = run / "observed.hdf5", run / "background_expected.hdf5"
        observed.write(observed_path)
        background.write(background_path)

    # Write the handoff configuration and a record of the preparation.
    config = {
        "test_only": test_only, "pipeline_name": "GeD_TEST" if test_only else "GeD",
        "trigger_time": "ARTIFICIAL TEST ONLY" if test_only else settings.get("trigger_time", start),
        "data_dir": str(data_dir), "orientation_path": str(orientation_path),
        "response_path": str(paths["response_file"]), "source_path": str(events_path),
        "background_path": str(background_path), "tstart": start, "tstop": stop,
        "prepared_data": {"data_path": str(observed_path), "background_model_path": str(background_path),
                          "tstart": start, "tstop": stop, "contains_background": True},
        "tsmap_nside": settings.get("tsmap_nside", 16),
        "tsmap_energy_channel": settings.get("tsmap_energy_channel"),
        "tsmap_cpu_cores": settings.get("tsmap_cpu_cores", 1),
    }
    config_path = run / "config.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False))
    summary = {"config_path": str(config_path), "inputs": {key: str(p) for key, p in paths.items()},
               "settings": settings, "compton_events_total": all_events,
               "events_in_window": len(selected), "events_binned": int(counts.sum()),
               "events_outside_response": int(len(selected) - counts.sum()),
               "background_expected_counts": float(expected.sum()), "test_only": test_only}
    (run / "preparation.json").write_text(json.dumps(summary, indent=2) + "\n")
    log.info("ged.prepared", extra={"path": str(config_path), "event_count": int(counts.sum())})
    return str(config_path)
