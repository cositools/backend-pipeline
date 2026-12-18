from __future__ import annotations

import logging
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from astropy.io import fits

log = logging.getLogger(__name__)

MISSION_EPOCH_UNIX = 1735689600            # 2025-01-01T00:00:00 UTC
MJDREFI = 60676                            # MJD of 2025-01-01
MJDREFF = 8.0074074074074e-04             

TELESCOP = "COSI"
ORIGIN = "SSL"
OBSERVER = "John Tomsick"
CREATOR = "TBD"
PROCVER = "00.00.00.00"
CALDBVER = "cs20270101"                    # ICD 6.1 j: provisional until the first CALDB ingestion
TLM2FITS = "TBD"                          # Telemetry converter version

HDUCLASS = "OGIP"
HDUCLAS1 = "TEMPORALDATA"
HK_HDUCLAS2 = "HKP"


def mission_to_iso(mission_seconds: float) -> str:
    dt = datetime.fromtimestamp(MISSION_EPOCH_UNIX + mission_seconds, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def fd_time_to_mission(text: str) -> float:
    # Flight Dynamics time "2027/239 08:50:36.498" (UTC, day of year) to mission seconds
    text = text.strip()
    if "." not in text:
        text += ".0"
    moment = datetime.strptime(text, "%Y/%j %H:%M:%S.%f").replace(tzinfo=timezone.utc)
    return moment.timestamp() - MISSION_EPOCH_UNIX


def now_iso() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def header_times(header, seconds):
    # Seconds after the header MJDREF (TIMESYS, TIMEUNIT, TIMEZERO) to astropy Time
    import astropy.units as u
    import numpy as np
    from astropy.time import Time, TimeDelta

    scale = header["TIMESYS"].lower()
    if "MJDREFI" in header:
        reference = Time(header["MJDREFI"], header.get("MJDREFF", 0.0), format="mjd", scale=scale)
    else:
        reference = Time(header["MJDREF"], format="mjd", scale=scale)
    timezero = header.get("TIMEZERO", 0.0) * u.Unit(header["TIMEUNIT"]).to(u.s)
    return reference + TimeDelta(np.asarray(seconds, dtype=float) + timezero, format="sec")


def add_identity(header: fits.Header, *, instrume: str, obs_id: str,date_obs: str, date_end: str) -> None:
    header["TELESCOP"] = (TELESCOP, "Telescope mission name")
    header["INSTRUME"] = (instrume, "Instrument name")
    header["OBS_ID"] = (obs_id, "Observation ID")
    header["DATE-OBS"] = (date_obs, "Start date of observations")
    header["DATE-END"] = (date_end, "End date of observations")
    header["ORIGIN"] = (ORIGIN, "Origin of the FITS file")
    header["DATE"] = (now_iso(), "File creation date (UTC)")
    header["CREATOR"] = (CREATOR, "Software that created the file")


def add_timing(header: fits.Header, *, tstart: float, tstop: float,
               timedel: float | None = None) -> None:
    header["MJDREFI"] = (MJDREFI, "MJD reference day 01 Jan 2025 00:00:00")
    header["MJDREFF"] = (MJDREFF, "MJD reference (fraction of day)")
    header["TIMEREF"] = ("LOCAL", "Reference Frame")
    header["TASSIGN"] = ("SATELLITE", "Time assigned")
    header["TIMESYS"] = ("TT", "Time System")
    header["TIMEUNIT"] = ("s", "Time unit for timing header keywords")
    if timedel is not None:
        header["TIMEDEL"] = (timedel, "Integration time [s]")
    header["CLOCKAPP"] = (False, "If clock corrections are applied (T/F)")
    header["TSTART"] = (tstart, "Observation start [s] since reference time")
    header["TSTOP"] = (tstop, "Observation stop [s] since reference time")


def add_processing(header: fits.Header, *, seqpnum: int) -> None:
    header["PROCVER"] = (PROCVER, "Processing version")
    header["SEQPNUM"] = (seqpnum, "Times the dataset has been processed")


class FitsVerifyError(RuntimeError):
    pass


# Write with CHECKSUM/DATASUM on every HDU
def write_verified(hdul: fits.HDUList, path: Path | str, *, verify: bool = True,
                   preserve_checksum_comments: bool = False) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if preserve_checksum_comments:
        # The housekeeping headers already contain the required ICD comments.
        for hdu in hdul:
            data_comment = hdu.header.comments["DATASUM"]
            checksum_comment = hdu.header.comments["CHECKSUM"]
            hdu.add_datasum(when=data_comment)
            hdu.add_checksum(when=checksum_comment, override_datasum=True)
    hdul.writeto(path, overwrite=True, checksum=not preserve_checksum_comments)

    if verify:
        run_fitsverify(path)
    log.info(
        "auxiliary.fits_written",
        extra={"path": str(path), "hdu_count": len(hdul)},
    )
    return path


def run_fitsverify(path: Path | str) -> None:
    exe = shutil.which("fitsverify")
    if exe is None:
        return
    result = subprocess.run(
        [exe, "-q", str(path)], capture_output=True, text=True, check=False,
    )
    if result.returncode != 0 or " error" in result.stdout.lower():
        raise FitsVerifyError(
            f"fitsverify failed for {path}: {result.stdout.strip() or result.stderr.strip()}"
        )
