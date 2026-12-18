from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from astropy.io import fits
from . import fitsbase

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class BundleFile:
    name: str          # filename as delivered
    size: int          # bytes
    md5: str
    fits_checksum: str  # CHECKSUM keyword of HDU 1, "" for non-FITS files


def inventory(bundle_dir: Path | str, *, exclude: Sequence[str] = ()) -> list[BundleFile]:
    bundle_dir = Path(bundle_dir)
    entries: list[BundleFile] = []
    for path in sorted(bundle_dir.rglob("*")):
        relative = path.relative_to(bundle_dir).as_posix()
        if not path.is_file() or relative in exclude:
            continue
        if any(part.startswith(".") for part in path.relative_to(bundle_dir).parts):
            continue

        md5 = hashlib.md5(path.read_bytes()).hexdigest()
        checksum = ""

        if path.suffix.lower() in (".fits", ".fit", ".fts"):
            with fits.open(path) as hdul:
                checksum = str(hdul[0].header.get("CHECKSUM", ""))

        entries.append(BundleFile(name=relative, size=path.stat().st_size, md5=md5, fits_checksum=checksum))
    return entries


def write_catfile(
    bundle_dir: Path | str,
    *,
    sequence: str,
    obs_id: str,
    date_obs: str,
    date_end: str,
    seqpnum: int = 1,
) -> Path:
    
    bundle_dir = Path(bundle_dir)
    cat_name = f"cs{sequence}_cat.fits"
    log.info("catfile.generate_started", extra={"bundle_dir": str(bundle_dir), "obs_id": obs_id})
    files = inventory(bundle_dir, exclude=(cat_name,))
    if not files:
        raise ValueError(f"{bundle_dir}: no deliverable files to catalog")

    max_name = max(len(f.name) for f in files)
    table = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="FILENAME", format=f"{max_name}A", array=np.array([f.name for f in files])),
            fits.Column(name="FILESIZE", format="K", unit="byte", array=np.array([f.size for f in files], dtype=np.int64)),
            fits.Column(name="MD5SUM", format="32A", array=np.array([f.md5 for f in files])),
            fits.Column(name="CHECKSUM", format="16A", array=np.array([f.fits_checksum for f in files])),
        ],
        name="CATALOG",
    )
    fitsbase.add_identity(table.header, instrume="ALL", obs_id=obs_id, date_obs=date_obs, date_end=date_end)
    fitsbase.add_processing(table.header, seqpnum=seqpnum)

    primary = fits.PrimaryHDU()
    fitsbase.add_identity(primary.header, instrume="ALL", obs_id=obs_id, date_obs=date_obs, date_end=date_end)

    return fitsbase.write_verified(fits.HDUList([primary, table]), bundle_dir / cat_name)
