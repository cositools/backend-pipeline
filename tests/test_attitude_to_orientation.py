import numpy as np
import pytest
from astropy.io import fits
from astropy.utils import iers

pytest.importorskip("cosipy")
from cosipy import SpacecraftHistory

from pipeline.attitude_to_orientation import convert_attitude

iers.conf.auto_download = False


def make_attitude(path, *, order="xyzw", quaternion_norm=1, position=7.0e6):
    q = np.array([[0, 0, 0, 1], [0, 0, np.sqrt(0.5), np.sqrt(0.5)], [0, 0, 1, 0]])
    if order == "wxyz":
        q = q[:, [3, 0, 1, 2]]
    # ICD 6.2e SC_DATA: one row per second
    sc_data = fits.BinTableHDU.from_columns([
        fits.Column(name="START", format="1D", unit="s", array=[0, 1, 2]),
        fits.Column(name="STOP", format="1D", unit="s", array=[1, 2, 3]),
        fits.Column(name="SC_POSITION", format="3E", unit="m", array=[[position, 0, 0]] * 3),
        fits.Column(name="QPARAM", format="4D", array=q * quaternion_norm),
    ], name="SC_DATA")
    sc_data.header.update(MJDREFI=60676, MJDREFF=0.0, TIMESYS="TT", TIMEUNIT="s")
    primary = fits.PrimaryHDU()
    primary.header["TESTDATA"] = True
    fits.HDUList([primary, sc_data]).writeto(path)
    return path


@pytest.mark.parametrize("order", ["xyzw", "wxyz"])
def test_time_quaternion_and_unit_conventions_roundtrip(tmp_path, order):
    source = make_attitude(tmp_path / "att.fits", order=order)
    original = source.read_bytes()
    output = convert_attitude(source, tmp_path / "orientation.fits", frame="icrs",
                              quaternion_order=order)
    history = SpacecraftHistory.open(output)
    matrix = history.attitude.transform_to("icrs").as_matrix()
    np.testing.assert_allclose(matrix[0], np.eye(3), atol=1e-12)
    np.testing.assert_allclose(matrix[1], [[0, -1, 0], [1, 0, 0], [0, 0, 1]], atol=1e-12)
    np.testing.assert_allclose(history.livetime.value, [1, 1], atol=1e-8)
    assert np.all(history.altitude.value > 600)
    with fits.open(output, checksum=True) as hs:
        assert hs[1].header["TESTDATA"]
        assert hs[1].header["QORDER"] == order
        assert hs[1].verify_checksum() == 1
    assert source.read_bytes() == original


@pytest.mark.parametrize("kwargs, message", [
    ({"position": 7000.0}, "inside Earth"),
    ({"quaternion_norm": 0.5}, "normalized"),
])
def test_invalid_orbit_or_attitude_is_rejected(tmp_path, kwargs, message):
    source = make_attitude(tmp_path / "att.fits", **kwargs)
    with pytest.raises(ValueError, match=message):
        convert_attitude(source, tmp_path / "orientation.fits", frame="icrs", quaternion_order="xyzw")
