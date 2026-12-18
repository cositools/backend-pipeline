#############################################################################
# File    : test_nuclearizer_l2_to_cosipy_event.py
# Author  : WingYeung Ma
# Version : 2026-12-15 - Initial version
# Notes   : Tests the L2 to cosipy event conversion.
#############################################################################

from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits
from astropy.time import Time

from pipeline.nuclearizer_l2_to_cosipy_event import convert_l2_to_events


def make_l2(path, *, phi=(1.2, 0.5), total_energy=(400.0, 250.0), time=(100.0, 20.0), event_id=(42, 43),
            numhit=(2, 3), psi=(0.3, -0.2), chi=(2.5, 0.1), distance=(1.5, 0.8)):
    # New GCT_L2: only good Compton events
    columns = [
        fits.Column(name="TIME", format="D", unit="s", array=time),
        fits.Column(name="EVENTID", format="J", array=event_id),
        fits.Column(name="NUMHIT", format="B", array=numhit),
        fits.Column(name="TOTAL_ENERGY", format="E", unit="keV", array=total_energy),
        fits.Column(name="PHI", format="E", unit="rad", array=phi),
        fits.Column(name="PSI_SC", format="E", unit="rad", array=psi),
        fits.Column(name="CHI_SC", format="E", unit="rad", array=chi),
        fits.Column(name="FIRST_DISTANCE", format="E", unit="cm", array=distance),
    ]
    table = fits.BinTableHDU.from_columns(columns, name="GCT_L2")
    table.header.update(TIMESYS="TT", TIMEUNIT="s", MJDREFI=60676, MJDREFF=0.0)
    fits.HDUList([fits.PrimaryHDU(), table]).writeto(path)
    return path


def test_reads_the_l2_scattering_columns(tmp_path):
    source = make_l2(tmp_path / "l2.fits")
    before = source.read_bytes()
    output = convert_l2_to_events(source, tmp_path / "events.fits")
    with fits.open(output, checksum=True) as hdus:
        table = hdus["EVENTS"]
        assert len(table.data) == 2
        # Sorted by time
        row = table.data[1]
        assert row["EVENTID"] == 42
        assert row["Compton Seq"] == 2
        assert row["Energies"] == pytest.approx(400)
        assert row["Phi"] == pytest.approx(1.2)
        assert row["Chi local"] == pytest.approx(2.5)
        # PSI_SC is a latitude, Psi local is the colatitude
        assert row["Psi local"] == pytest.approx(np.pi / 2 - 0.3)
        assert row["Distance"] == pytest.approx(1.5)
        expected = Time("2025-01-01T00:00:00", scale="tt").unix + 100
        assert row["TimeTags"] == pytest.approx(expected, abs=1e-6, rel=0)
        assert table.header["INSTRUME"] == "GCT"
        assert not table.header["ATTAPPL"]
        assert "Chi galactic" not in table.columns.names
        assert table.verify_checksum() == 1
    assert source.read_bytes() == before


@pytest.mark.parametrize("kwargs, message", [
    ({"phi": (float("nan"), 0.5)}, "PHI"),
    ({"total_energy": (400.0, float("inf"))}, "TOTAL_ENERGY"),
])
def test_non_finite_values_are_rejected(tmp_path, kwargs, message):
    source = make_l2(tmp_path / "l2.fits", **kwargs)
    with pytest.raises(ValueError, match=message):
        convert_l2_to_events(source, tmp_path / "events.fits")
    assert not (tmp_path / "events.fits").exists()


def test_existing_event_output_is_preserved(tmp_path):
    source = make_l2(tmp_path / "l2.fits")
    target = tmp_path / "events.fits"
    target.write_bytes(b"existing product")
    with pytest.raises(OSError):
        convert_l2_to_events(source, target)
    assert target.read_bytes() == b"existing product"


def test_event_sorting_keeps_ids_and_measurements_together(tmp_path):
    source = make_l2(tmp_path / "l2.fits")
    output = convert_l2_to_events(source, tmp_path / "events.fits")
    with fits.open(output) as hdus:
        data = hdus[1].data
        np.testing.assert_array_equal(data["EVENTID"], [43, 42])
        np.testing.assert_allclose(data["Energies"], [250, 400])
        assert np.diff(data["TimeTags"])[0] == pytest.approx(80, abs=1e-6)


def test_no_compton_events_produces_no_output(tmp_path):
    source = make_l2(tmp_path / "l2.fits", phi=(), total_energy=(), time=(), event_id=(), numhit=(),
                     psi=(), chi=(), distance=())
    with pytest.raises(ValueError, match="no Compton"):
        convert_l2_to_events(source, tmp_path / "events.fits")
    assert not (tmp_path / "events.fits").exists()
