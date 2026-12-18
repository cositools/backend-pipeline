#############################################################################
# File    : nuclearizer_l2_to_cosipy_event.py
# Author  : WingYeung Ma
# Version : 2026-12-15 - Initial version
# Notes   : Converts Nuclearizer L2 Compton events into the cosipy event format
#############################################################################

#############################################################################
# Imports
#############################################################################

from pathlib import Path

import astropy.units as u
from astropy.io import fits
from astropy.time import Time
import numpy as np

from pipeline.auxiliary import fitsbase


#############################################################################
# Globals
#############################################################################

CREATOR = "backend-pipeline nuclearizer_l2_to_cosipy_event"


#############################################################################
# L2 Columns
#############################################################################

def column_values(table, events, name, unit):
    # Read an L2 column in the given unit
    source_unit = table.columns[name].unit
    if not source_unit:
        raise ValueError(f"L2 column {name} has no unit")
    return np.asarray(events[name], dtype=float) * u.Unit(source_unit).to(unit)


#############################################################################
# Event Times
#############################################################################

def unix_times(header, seconds):
    # L2 time (seconds after MJDREF) to Unix time
    if np.any(~np.isfinite(seconds)):
        raise ValueError("Compton event times must be finite")
    return fitsbase.header_times(header, seconds).unix


#############################################################################
# Output FITS
#############################################################################

def events_hdu(columns, unix_time, input_file):
    # EVENTS table sorted by time, with the header cosipy reads
    result = fits.BinTableHDU.from_columns(columns, name="EVENTS")
    result.data.sort(order="TimeTags")
    keywords = {
        "TELESCOP": fitsbase.TELESCOP,
        "INSTRUME": "GCT",
        "CREATOR": CREATOR,
        "TIMESYS": "UTC",
        "TIMEREF": "LOCAL",
        "TIMEUNIT": "s",
        "MJDREFI": 40587,
        "MJDREFF": 0.0,
        "COORDSYS": "SPACECRAFT",
        "ATTAPPL": False,
        "TSTART": float(np.min(unix_time)),
        "TSTOP": float(np.max(unix_time)),
        "DATE-OBS": Time(np.min(unix_time), format="unix").utc.isot,
        "DATE-END": Time(np.max(unix_time), format="unix").utc.isot,
        "SRCFILE": input_file.name,
    }
    for key, value in keywords.items():
        result.header[key] = value
    return result


#############################################################################
# L2 to Events
#############################################################################

def convert_l2_to_events(input_file, output_file):
    input_file, output_file = Path(input_file), Path(output_file)
    if input_file.resolve() == output_file.resolve():
        raise ValueError("The event output must differ from the input L2 file")

    with fits.open(input_file) as hdus:
        table = hdus["GCT_L2"]
        header = hdus[0].header.copy()
        header.update(table.header)
        events = table.data
        if not len(events):
            raise ValueError("L2 contains no Compton events")

        total_energy = column_values(table, events, "TOTAL_ENERGY", u.keV)
        phi = column_values(table, events, "PHI", u.rad)
        chi_local = column_values(table, events, "CHI_SC", u.rad)

        psi_local = np.pi / 2 - column_values(table, events, "PSI_SC", u.rad)
        distance = column_values(table, events, "FIRST_DISTANCE", u.cm)
        hit_counts = np.asarray(events["NUMHIT"], dtype=int)
        for name, values in (("TOTAL_ENERGY", total_energy), ("PHI", phi), ("CHI_SC", chi_local),
                             ("PSI_SC", psi_local), ("FIRST_DISTANCE", distance)):
            if np.any(~np.isfinite(values)):
                raise ValueError(f"L2 column {name} must be finite")

        # Event times
        event_seconds = column_values(table, events, "TIME", u.s)
        unix_time = unix_times(header, event_seconds)

        # Columns cosipy reads
        columns = [
            fits.Column(name="Energies", format="D", unit="keV", array=total_energy),
            fits.Column(name="TimeTags", format="D", unit="s", array=unix_time),
            fits.Column(name="Phi", format="D", unit="rad", array=phi),
            fits.Column(name="Chi local", format="D", unit="rad", array=chi_local),
            fits.Column(name="Psi local", format="D", unit="rad", array=psi_local),
            fits.Column(name="Distance", format="D", unit="cm", array=distance),
            fits.Column(name="Compton Seq", format="B", array=hit_counts),
            fits.Column(name="EVENTID", format="K", array=events["EVENTID"]),
        ]

    # Write the events file
    primary = fits.PrimaryHDU()
    primary.header["CREATOR"] = CREATOR
    result = events_hdu(columns, unix_time, input_file)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    fits.HDUList([primary, result]).writeto(output_file, checksum=True)
    return output_file
