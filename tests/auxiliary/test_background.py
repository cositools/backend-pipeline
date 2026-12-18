# Tests for the background monitoring writer.

from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

from pipeline.auxiliary.background import write_bkg_file

REAL_L1A = Path("/Users/wing/SSL/COSI/COSI-SDC/data/26/08/12/v1/L1a/STTC_HP52542_Cs137_100k_l1a.fits")


def test_bkg_structure(tmp_path: Path) -> None:
    n = 12
    out = write_bkg_file(
        tmp_path / "cs20260630all_bkg.fits",
        time=18748800.0 + np.arange(n) * 10.0,
        timedel=10.0,
        obs_id="20260630",
        singlesite_rate=np.ones((n, 4), dtype=np.float32),
        guardring_rate=np.ones((n, 4), dtype=np.float32),
    )
    with fits.open(out, checksum=True) as hdul:
        assert hdul[0].data is None
        bkg = hdul["BACKGROUND_HK"]
        names = [c.name for c in bkg.data.columns]
        assert names == ["TIME", "SINGLESITE_RATE", "GUARDRING_RATE",
                         "ACS_PROTON_RATE", "ACS_GAMMA_RATE", "BTO0_RATE", "BTO1_RATE"]
        assert bkg.data.columns["SINGLESITE_RATE"].format == "4E"
        assert bkg.data.columns["ACS_GAMMA_RATE"].format == "6E"
        assert bkg.data.columns["BTO0_RATE"].format == "8E"
        assert bkg.header["HDUCLAS2"] == "HKP"
        assert bkg.header["TIMEDEL"] == 10.0
        # unfed instruments are zero, not absent
        assert np.all(bkg.data["ACS_GAMMA_RATE"] == 0)


@pytest.mark.skipif(not REAL_L1A.is_file(), reason="needs a real L1a from a pipeline run")
def test_ged_rates_from_real_l1a(tmp_path: Path) -> None:
    from pipeline.auxiliary.background import ged_rates_from_l1a

    time, singlesite, guardring = ged_rates_from_l1a(REAL_L1A, timedel=10.0)
    assert singlesite.shape == (len(time), 4)
    assert singlesite.sum() > 0                       # Cs137 has plenty of single-site events
    
    assert singlesite[:, 1:].sum() == 0
    assert guardring[:, 1:].sum() == 0

    out = write_bkg_file(
        tmp_path / "cs20260610all_bkg.fits",
        time=time[:100], timedel=10.0, obs_id="20260610",
        singlesite_rate=singlesite[:100], guardring_rate=guardring[:100],
    )
    assert out.is_file()

