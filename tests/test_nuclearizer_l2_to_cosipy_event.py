#############################################################################
# File    : test_nuclearizer_l2_to_cosipy_event.py
# Author  : WingYeung Ma
# Version : 2026-12-15 - Initial version
# Notes   : Tests the L2 to cosipy event conversion.
#############################################################################

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np
import pytest
from astropy.io import fits
from astropy.time import Time

from pipeline.nuclearizer_l2_to_cosipy_event import convert_l2_to_events


def make_l2(path, *, sequence=(2, 1, 99), energy=(300.0, 100.0, 9999.0),
            x=(1.0, 0.0, 9999.0)):
    columns = [
        fits.Column(name="TIME", format="D", unit="s", array=[100.0, 20.0]),
        fits.Column(name="EVENTID", format="J", array=[42, 43]),
        fits.Column(name="EVENTCLASS", format="B", array=[0, 1]),
        fits.Column(name="NUMHIT", format="B", array=[2, 1]),
        fits.Column(name="SEQHIT", format="3B", array=[sequence, (0, 0, 0)]),
        fits.Column(name="ENERGY", format="3E", unit="keV", array=[energy, (1, 0, 0)]),
        fits.Column(name="X", format="3E", unit="cm", array=[x, (0, 0, 0)]),
        fits.Column(name="Y", format="3E", unit="cm", array=[(0, 0, 0), (0, 0, 0)]),
        fits.Column(name="Z", format="3E", unit="cm", array=[(0, 0, 0), (0, 0, 0)]),
    ]
    table = fits.BinTableHDU.from_columns(columns, name="GED_L2")
    table.header.update(TIMESYS="TT", TIMEUNIT="s", MJDREFI=60676, MJDREFF=0.0)
    fits.HDUList([fits.PrimaryHDU(), table]).writeto(path)
    return path


def test_selects_compton_events_orders_hits_and_ignores_padding(tmp_path):
    source = make_l2(tmp_path / "l2.fits")
    before = source.read_bytes()
    output = convert_l2_to_events(source, tmp_path / "events.fits")
    with fits.open(output, checksum=True) as hdus:
        table = hdus["EVENTS"]
        assert len(table.data) == 1
        row = table.data[0]
        assert row["EVENTID"] == 42
        assert row["Compton Seq"] == 2
        assert row["Energies"] == 400
        assert row["Distance"] == 1
        assert row["Chi local"] == pytest.approx(np.pi)
        assert row["Psi local"] == pytest.approx(np.pi / 2)
        assert row["Phi"] == pytest.approx(np.arccos(1 - 510.9989500015 * (1 / 300 - 1 / 400)))
        expected = Time("2025-01-01T00:00:00", scale="tt").unix + 100
        assert row["TimeTags"] == pytest.approx(expected, abs=1e-6, rel=0)
        assert not table.header["ATTAPPL"]
        assert "Chi galactic" not in table.columns.names
        assert table.verify_checksum() == 1
    assert source.read_bytes() == before


@pytest.mark.parametrize("kwargs, message", [
    ({"sequence": (1, 1, 0)}, "SEQHIT"),
    ({"energy": (1.0, 100.0, 0.0)}, "nonphysical"),
    ({"x": (0.0, 0.0, 0.0)}, "distinct"),
    ({"energy": (float("nan"), 100.0, 0.0)}, "finite and positive"),
])
def test_invalid_reconstruction_is_rejected(tmp_path, kwargs, message):
    source = make_l2(tmp_path / "l2.fits", **kwargs)
    with pytest.raises(ValueError, match=message):
        convert_l2_to_events(source, tmp_path / "events.fits")
    assert not (tmp_path / "events.fits").exists()


def test_nonphysical_compton_event_is_skipped(tmp_path):
    source = make_l2(tmp_path / "l2.fits")
    with fits.open(source, mode="update") as hdus:
        data = hdus[1].data
        for name in data.names:
            if name not in ("TIME", "EVENTID"):
                data[name][1] = data[name][0]
        data["ENERGY"][1] = (1.0, 100.0, 0.0)
    output = convert_l2_to_events(source, tmp_path / "events.fits")
    with fits.open(output) as hdus:
        np.testing.assert_array_equal(hdus["EVENTS"].data["EVENTID"], [42])


def test_existing_event_output_is_preserved(tmp_path):
    source = make_l2(tmp_path / "l2.fits")
    target = tmp_path / "events.fits"
    target.write_bytes(b"existing product")
    with pytest.raises(OSError):
        convert_l2_to_events(source, target)
    assert target.read_bytes() == b"existing product"


def test_event_sorting_keeps_ids_and_measurements_together(tmp_path):
    source = make_l2(tmp_path / "l2.fits")
    with fits.open(source, mode="update") as hdus:
        data = hdus[1].data
        for name in data.names:
            if name not in ("TIME", "EVENTID"):
                data[name][1] = data[name][0]
    output = convert_l2_to_events(source, tmp_path / "events.fits")
    with fits.open(output) as hdus:
        data = hdus[1].data
        np.testing.assert_array_equal(data["EVENTID"], [43, 42])
        assert np.diff(data["TimeTags"])[0] == pytest.approx(80, abs=1e-6)


def test_no_compton_events_produces_no_output(tmp_path):
    source = make_l2(tmp_path / "l2.fits")
    with fits.open(source, mode="update") as hdus:
        hdus[1].data["EVENTCLASS"][:] = 1
    with pytest.raises(ValueError, match="no Compton"):
        convert_l2_to_events(source, tmp_path / "events.fits")
    assert not (tmp_path / "events.fits").exists()
