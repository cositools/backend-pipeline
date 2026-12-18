# Tests for the provisional catalog file and the joblog renderer.

import hashlib
from pathlib import Path

import pytest
from astropy.io import fits
from pipeline.auxiliary.catalog import write_catfile
from pipeline.auxiliary.joblog import write_joblog


@pytest.fixture()
def bundle_dir(tmp_path: Path) -> Path:
    products = tmp_path / "products"
    (products / "L1a").mkdir(parents=True)

    hdul = fits.HDUList([fits.PrimaryHDU()])
    hdul.writeto(products / "L1a" / "cs20260630ged_01_l1a.fits", checksum=True)
    (products / "cs20260630_joblog.html").write_text("<html></html>")
    return products


def test_catfile_contents(bundle_dir: Path) -> None:
    out = write_catfile(
        bundle_dir, sequence="20260630", obs_id="20260630",
        date_obs="2026-06-30T00:00:00", date_end="2026-06-30T23:59:59",
    )
    assert out.name == "cs20260630_cat.fits"

    with fits.open(out, checksum=True) as hdul:
        assert hdul[0].data is None
        catalog = hdul["CATALOG"].data
        names = list(catalog["FILENAME"])
        # catalog lists the bundle recursively (relative paths), never itself
        assert names == ["L1a/cs20260630ged_01_l1a.fits", "cs20260630_joblog.html"]

        fits_row = names.index("L1a/cs20260630ged_01_l1a.fits")
        html_row = names.index("cs20260630_joblog.html")

        expected_md5 = hashlib.md5((bundle_dir / "cs20260630_joblog.html").read_bytes()).hexdigest()
        assert catalog["MD5SUM"][html_row] == expected_md5
        assert catalog["CHECKSUM"][html_row] == ""            # non-FITS: no FITS checksum
        assert len(catalog["CHECKSUM"][fits_row]) == 16       # FITS: CHECKSUM keyword copied
        assert catalog["FILESIZE"][fits_row] == (bundle_dir / "L1a" / "cs20260630ged_01_l1a.fits").stat().st_size


def test_catfile_regeneration_is_idempotent(bundle_dir: Path) -> None:
    kwargs = {
        "sequence": "20260630",
        "obs_id": "20260630",
        "date_obs": "2026-06-30T00:00:00",
        "date_end": "2026-06-30T23:59:59",
    }
    write_catfile(bundle_dir, **kwargs)
    out = write_catfile(bundle_dir, **kwargs)                 # second run must not catalog itself
    with fits.open(out) as hdul:
        assert "cs20260630_cat.fits" not in list(hdul["CATALOG"].data["FILENAME"])


def test_catfile_empty_bundle_fails(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no deliverable files"):
        write_catfile(tmp_path, sequence="x", obs_id="x",
                      date_obs="2026-01-01T00:00:00", date_end="2026-01-01T00:00:00")


def test_joblog_renders_run(tmp_path: Path) -> None:
    out = write_joblog(tmp_path / "cs20260630_joblog.html", {
        "sequence": "20260630",
        "stream": "daily",
        "pipeline": "cosidag_backend",
        "started": "2026-06-30T01:00:00",
        "finished": "2026-06-30T01:20:00",
        "tasks": [
            {"name": "nuclearizer", "status": "success",
             "started": "2026-06-30T01:00:01", "finished": "2026-06-30T01:15:00",
             "detail": "100000 events -> L1a/L1b/L2"},
            {"name": "att_generate", "status": "failed",
             "started": "2026-06-30T01:00:01", "finished": "2026-06-30T01:00:02",
             "detail": "ephemeris window <html> & escaping check"},
        ],
    })
    text = out.read_text()
    assert "sequence 20260630" in text
    assert "nuclearizer" in text and "att_generate" in text
    assert "&lt;html&gt; &amp; escaping check" in text        # log content is escaped
    assert "#cf222e" in text                                  # failed task is visibly red
