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
from astropy.time import Time, TimeDelta
import numpy as np


#############################################################################
# Globals
#############################################################################

# Electron rest-mass energy (m_e c^2) in keV
ELECTRON_MASS_KEV = 510.9989500015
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


def order_hits(events, width):
    # Sort each event's hits by SEQHIT (1 = first interaction)
    hit_counts = np.asarray(events["NUMHIT"], dtype=int)
    if np.any((hit_counts < 2) | (hit_counts > width)):
        raise ValueError("Compton events need at least two hits within the stored arrays")
    
    slots = np.arange(width)[None, :]
    active = slots < hit_counts[:, None]

    sequence = np.asarray(events["SEQHIT"], dtype=int)
    order = np.argsort(np.where(active, sequence, width + 1), axis=1)

    # Hits must be numbered 1, 2, 3, ...
    ordered_sequence = np.take_along_axis(sequence, order, axis=1)
    if np.any(active & (ordered_sequence != slots + 1)):
        raise ValueError("SEQHIT must specify each active interaction once, numbered from 1")
    
    return hit_counts, slots, active, order


#############################################################################
# Compton Kinematics
#############################################################################

def compton_angle(energy, slots, active):
    # Returns the total energy, the Compton scattering angle phi, and which events have a physical angle
    if np.any(active & (~np.isfinite(energy) | (energy <= 0))):
        raise ValueError("Active hit energies must be finite and positive")

    # Total energy, and energy after the first hit
    total_energy = np.where(active, energy, 0.0).sum(axis=1)
    scattered_energy = np.where(active & (slots > 0), energy, 0.0).sum(axis=1)

    # Compton formula
    cos_phi = 1 - ELECTRON_MASS_KEV * (1 / scattered_energy - 1 / total_energy)
    physical = np.isfinite(cos_phi) & (cos_phi >= -1) & (cos_phi <= 1)
    return total_energy, np.arccos(np.where(physical, cos_phi, 1.0)), physical


def scatter_direction(positions):
    # Direction and distance between the first two hits
    direction = np.column_stack([axis[:, 0] - axis[:, 1] for axis in positions])
    distance = np.linalg.norm(direction, axis=1)
    if np.any(~np.isfinite(direction)) or np.any(distance <= 0):
        raise ValueError("The first two interaction positions must be finite and distinct")
    return direction, distance


#############################################################################
# Event Times
#############################################################################

def unix_times(header, seconds):
    # L2 time (seconds after MJDREF) to Unix time
    scale = header["TIMESYS"].lower()
    if "MJDREFI" in header:
        reference = Time(header["MJDREFI"], header.get("MJDREFF", 0.0), format="mjd", scale=scale)
    else:
        reference = Time(header["MJDREF"], format="mjd", scale=scale)
    timezero = header.get("TIMEZERO", 0.0) * u.Unit(header["TIMEUNIT"]).to(u.s)
    time = seconds + timezero
    if np.any(~np.isfinite(time)):
        raise ValueError("Compton event times must be finite")
    return (reference + TimeDelta(time, format="sec")).unix


#############################################################################
# Output FITS
#############################################################################

def events_hdu(columns, unix_time, input_file):
    # EVENTS table sorted by time, with the header cosipy reads
    result = fits.BinTableHDU.from_columns(columns, name="EVENTS")
    result.data.sort(order="TimeTags")
    keywords = {
        "TELESCOP": "COSI",
        "INSTRUME": "GED",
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
        # Compton events only
        table = hdus["GED_L2"]
        header = hdus[0].header.copy()
        header.update(table.header)
        events = table.data[table.data["EVENTCLASS"] == 0]
        if not len(events):
            raise ValueError("L2 contains no Compton events")

        # Energy and scattering angle
        energy = column_values(table, events, "ENERGY", u.keV)
        hit_counts, slots, active, order = order_hits(events, width=energy.shape[1])
        energy = np.take_along_axis(energy, order, axis=1)
        total_energy, phi, physical = compton_angle(energy, slots, active)

        # Skip events whose energies give no scattering angle
        if not physical.any():
            raise ValueError("All Compton events have a nonphysical scattering angle")
        skipped = np.count_nonzero(~physical)
        if skipped:
            print(f"Skipped {skipped} of {len(events)} Compton events ({100 * skipped / len(events):.2f}%) "
                  "with a nonphysical scattering angle")
        events, hit_counts, order = events[physical], hit_counts[physical], order[physical]
        total_energy, phi = total_energy[physical], phi[physical]

        # Scattered photon direction in the detector frame
        positions = [
            np.take_along_axis(column_values(table, events, axis, u.cm), order, axis=1)
            for axis in ("X", "Y", "Z")
        ]
        direction, distance = scatter_direction(positions)
        chi_local = np.mod(np.arctan2(direction[:, 1], direction[:, 0]), 2 * np.pi)
        psi_local = np.arccos(np.clip(direction[:, 2] / distance, -1, 1))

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
