# Immediate attitude file from APID 0x0DC attitude and FD ephemeris.
# Read the BRTS L0 file that carries rapid GRB spacecraft attitude packets.
# ICD Table 6.2e writer: empty primary + SC_DATA (one row per 1 s attitude sample).

from __future__ import annotations

import calendar
import logging
import re
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

import astropy.units as u
import numpy as np
from astropy.coordinates import GCRS, ITRS, CartesianRepresentation, get_sun
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers

from . import fitsbase, l0file
from .saa import read_saa_intervals
from .ephemeris import FdEphemeris

log = logging.getLogger(__name__)

OBSMODE_PLACEHOLDER = "SCANNING"
OBJECT_PLACEHOLDER = "NORTH"
DATAMODE_UNKNOWN = 0


@dataclass(frozen=True)
class AttitudeSample:
    time: float  # mission seconds since 2025-01-01 UTC
    qparam: tuple[float, float, float, float]  # packet Q1, Q2, Q3, Q4
    obsmode: str = OBSMODE_PLACEHOLDER
    object_name: str = OBJECT_PLACEHOLDER
    datamode: int = DATAMODE_UNKNOWN

APID = 0x0DC
CCSDS_PRIMARY_HEADER_SIZE = 6
CCSDS_SECONDARY_HEADER_SIZE = 8
ATTITUDE_START_SIZE = 4
QUATERNION_RECORD = struct.Struct(">4f")
SAMPLE_INTERVAL_SECONDS = 1.0
TRANSIENT_FILENAME = re.compile(
    r"^COSI_L0_transient_alert(?P<alert>[1-9]\d*)_"
    r"(?P<year>\d{4})_(?P<day>\d{3})_"
    r"apid0x0DC_v\d{2,}\.dat$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CcsdsPacket:
    raw: bytes
    sequence_count: int


@dataclass(frozen=True)
class AttitudeL0:
    scid: int
    start_time: int
    end_time: int
    packets: tuple[CcsdsPacket, ...]


def att_filename(sequence_number: str) -> str:
    return f"cs{sequence_number}_att.fits"


def generate(
    attitude_l0_path: Path | str,
    fd_path: Path | str,
    out_dir: Path | str,
    *,
    saa_path: Path | str,
    decoder: Callable[[tuple[CcsdsPacket, ...]], Sequence[AttitudeSample]] | None = None,
    sequence_number: str | None = None,
) -> Path:
    log.info(
        "attitude.generate_started",
        extra={"input_path": str(attitude_l0_path), "ephemeris_path": str(fd_path), "out_dir": str(out_dir)},
    )
    product = read_l0(attitude_l0_path)
    if decoder is None:
        decoder = decode_packets
    attitude = list(decoder(product.packets))
    if not attitude:
        raise ValueError("APID 0x0DC decoder returned no attitude samples")

    ephemeris = FdEphemeris.load(fd_path)
    
    saa_intervals = read_saa_intervals(saa_path)

    if sequence_number is None:
        sequence_number = infer_sequence_number(attitude_l0_path)
    obs_id = f"20{sequence_number}"

    out_path = Path(out_dir) / att_filename(sequence_number)
    return write_att_file(
        out_path,
        attitude=attitude,
        ephemeris=ephemeris,
        saa_intervals=saa_intervals,
        obs_id=obs_id,
        seqpnum=1,
    )


def read_l0(path: Path | str) -> AttitudeL0:
    contents = l0file.read_l0(path, APID)
    if not contents.packets:
        raise ValueError(f"{path}: L0 file has no packets")

    packets = [
        CcsdsPacket(raw, packet.sequence)
        for packet, raw in zip(contents.packets, contents.raw_packets)
    ]
    return AttitudeL0(
        scid=contents.scid,
        start_time=contents.start_time,
        end_time=contents.end_time,
        packets=tuple(packets),
    )


def infer_sequence_number(path: Path | str) -> str:
    path = Path(path)
    match = TRANSIENT_FILENAME.fullmatch(path.name)
    if match is None:
        raise ValueError(f"Not an APID 0x{APID:03X} transient L0 filename: {path.name}")

    year = int(match.group("year"))
    day_of_year = int(match.group("day"))
    maximum_day = 366 if calendar.isleap(year) else 365
    if not 1 <= day_of_year <= maximum_day:
        raise ValueError(f"Invalid UTC day-of-year {day_of_year:03d} for {year}")

    observation_date = date(year, 1, 1) + timedelta(days=day_of_year - 1)
    alert_number = int(match.group("alert"))
    return f"{observation_date:%y%m%d}{alert_number:02d}"


def decode_packets(packets: tuple[CcsdsPacket, ...]) -> list[AttitudeSample]:
    samples = []
    payload_start = CCSDS_PRIMARY_HEADER_SIZE + CCSDS_SECONDARY_HEADER_SIZE

    for packet in packets:
        word0 = struct.unpack_from(">H", packet.raw)[0]
        if not word0 & 0x0800:
            raise ValueError("APID 0x0DC packet has no CCSDS secondary header")

        payload = packet.raw[payload_start:]
        quaternion_bytes = len(payload) - ATTITUDE_START_SIZE
        if quaternion_bytes <= 0 or quaternion_bytes % QUATERNION_RECORD.size:
            raise ValueError(
                "APID 0x0DC payload must contain a 4-byte start time followed "
                "by 16-byte quaternion records"
            )

        first_unix_second = struct.unpack_from(">I", payload)[0]
        first_mission_second = first_unix_second - fitsbase.MISSION_EPOCH_UNIX
        for index, qparam in enumerate(
            struct.iter_unpack(">4f", payload[ATTITUDE_START_SIZE:])
        ):
            samples.append(
                AttitudeSample(
                    time=first_mission_second + index * SAMPLE_INTERVAL_SECONDS,
                    qparam=qparam,
                )
            )

    return sorted(samples, key=lambda sample: sample.time)


INSTRUME = "ALL"  # spacecraft HK applies to all instruments
CREATOR = "cosi_auxiliary"


def _ra_dec(vectors: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    unit = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
    ra = np.degrees(np.arctan2(unit[:, 1], unit[:, 0])) % 360.0
    dec = np.degrees(np.arcsin(unit[:, 2]))
    return ra, dec


def _ground_and_sun(start: np.ndarray, position: np.ndarray) -> tuple[np.ndarray, ...]:
    # Ground point below the spacecraft and the Sun position at each time
    time = Time(fitsbase.MISSION_EPOCH_UNIX + start, format="unix")
    
    # Use the IERS table that comes with astropy
    with iers.conf.set_temp("auto_download", False), iers.conf.set_temp("auto_max_age", None), \
            iers.conf.set_temp("iers_degraded_accuracy", "warn"):
        # Treat ECI J2000 as GCRS
        inertial = GCRS(CartesianRepresentation(position.T * u.m), obstime=time)
        ground = inertial.transform_to(ITRS(obstime=time)).earth_location
        sun = get_sun(time)
    return ground.lat.deg, ground.lon.deg, ground.height.to_value(u.m), sun.ra.deg, sun.dec.deg


def _spacecraft_axes(qparam: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    # Spacecraft +X and +Z axes in J2000 from QPARAM (q1, q2, q3, q4)
    # Assumes q4 is the scalar and the quaternion rotates body to J2000 (not confirmed by the SC-PL ICD yet)
    x, y, z, w = qparam.T
    x_axis = np.column_stack([1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w)])
    z_axis = np.column_stack([2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y)])
    # A quaternion that is not a unit quaternion (e.g. all zeros) gives no attitude
    bad = np.abs(np.linalg.norm(qparam, axis=1) - 1) > 1e-3
    x_axis[bad] = np.nan
    z_axis[bad] = np.nan
    return x_axis, z_axis


def _rock_angle(z_axis: np.ndarray, position: np.ndarray) -> np.ndarray:
    # Angle [deg] of the +Z axis from the zenith, positive when +Z leans toward north
    zenith = position / np.linalg.norm(position, axis=1, keepdims=True)
    angle = np.degrees(np.arccos(np.clip(np.sum(z_axis * zenith, axis=1), -1, 1)))
    # Local north: the celestial north pole with the zenith part removed
    north = np.array([0.0, 0.0, 1.0]) - zenith[:, 2:3] * zenith
    leans_north = np.sum(z_axis * north, axis=1) >= 0
    return np.where(leans_north, angle, -angle)


def _sc_data_hdu(
    samples: Sequence[AttitudeSample],
    ephemeris: FdEphemeris,
    saa_intervals: np.ndarray,
    *,
    obs_id: str,
    seqpnum: int,
) -> fits.BinTableHDU:
    # One row per attitude sample
    start = np.array([s.time for s in samples], dtype=np.float64)
    stop = start + SAMPLE_INTERVAL_SECONDS

    # Spacecraft position [m] and velocity [m/s] at START
    state = ephemeris.interpolate(start)
    position = state[:, 0:3]
    velocity = state[:, 3:6]

    lat_geo, lon_geo, rad_geo, ra_sun, dec_sun = _ground_and_sun(start, position)
    # Zenith: from the Earth center to the spacecraft
    ra_zenith, dec_zenith = _ra_dec(position)
    # North orbital pole: position x velocity
    ra_npole, dec_npole = _ra_dec(np.cross(position, velocity))

    qparam = np.array([s.qparam for s in samples], dtype=np.float64)
    x_axis, z_axis = _spacecraft_axes(qparam)
    ra_scx, dec_scx = _ra_dec(x_axis)
    ra_scz, dec_scz = _ra_dec(z_axis)
    rock_angle = _rock_angle(z_axis, position)

    in_saa = np.zeros(len(start), dtype=bool)
    for saa_start, saa_stop in saa_intervals:
        in_saa |= (start >= saa_start) & (start < saa_stop)

    # ICD 6.2e columns in order: name, format, unit, values, comment
    columns = [
        ("START", "1D", "s", start, "Mission Elapsed Time of start of interval"),
        ("STOP", "1D", "s", stop, "Mission Elapsed Time of end of interval"),
        ("SC_POSITION", "3E", "m", position, "Position (x, y, z) of the spacecraft in ECI"),
        ("LAT_GEO", "E", "deg", lat_geo, "Ground point latitude at START"),
        ("LON_GEO", "E", "deg", lon_geo, "Ground point longitude at START"),
        ("RAD_GEO", "D", "m", rad_geo, "Spacecraft altitude at START"),
        ("RA_ZENITH", "E", "deg", ra_zenith, "Right Ascension (RA) of the zenith at START"),
        ("DEC_ZENITH", "E", "deg", dec_zenith, "Declination (DEC) of the zenith at START"),
        ("IN_SAA", "L", None, in_saa, "In the South Atlantic Anomaly (SAA) at START"),
        ("RA_SCZ", "E", "deg", ra_scz, "Viewing direction at START (RA of S/C +Z axis)"),
        ("DEC_SCZ", "E", "deg", dec_scz, "Viewing direction at START (DEC of S/C +Z axis)"),
        ("RA_SCX", "E", "deg", ra_scx, "Viewing direction at START (RA of S/C +X axis)"),
        ("DEC_SCX", "E", "deg", dec_scx, "Viewing direction at START (DEC of S/C +X axis)"),
        ("RA_NPOLE", "E", "deg", ra_npole, "RA of north orbital pole at START"),
        ("DEC_NPOLE", "E", "deg", dec_npole, "DEC of north orbital pole at START"),
        ("OBSMODE", "8A", None, np.array([s.obsmode for s in samples]), "Observing mode: SCANNING, CZA, INERTIAL"),
        ("ROCK_ANGLE", "E", "deg", rock_angle, "Z-axis angle from zenith, positive toward north"),
        ("OBJECT", "32A", None, np.array([s.object_name for s in samples]), "Object: NORTH/SOUTH for scanning mode"),
        ("QPARAM", "4D", None, qparam, "SC attitude quaternion"),
        ("DATAMODE", "1B", None, np.array([s.datamode for s in samples], dtype=np.uint8), "Instrument datamode"),
        ("SC_VELOCITY", "3E", "m/s", velocity, "Velocity in the same frame as SC_POSITION"),
        ("RA_SUN", "E", "deg", ra_sun, "RA of the Sun at START"),
        ("DEC_SUN", "E", "deg", dec_sun, "DEC of the Sun at START"),
    ]

    hdu = fits.BinTableHDU.from_columns(
        [fits.Column(name=name, format=form, unit=unit, array=values) for name, form, unit, values, _ in columns],
        name="SC_DATA",
    )
    _extension_keywords(hdu.header, start, stop, obs_id=obs_id, seqpnum=seqpnum)
    for index, (_, _, _, _, comment) in enumerate(columns, start=1):
        hdu.header.comments[f"TTYPE{index}"] = comment
    return hdu


def _extension_keywords(
    header: fits.Header, start: np.ndarray, stop: np.ndarray, *, obs_id: str, seqpnum: int
) -> None:
    tstart, tstop = float(start.min()), float(stop.max())
    fitsbase.add_identity(
        header,
        instrume=INSTRUME,
        obs_id=obs_id,
        date_obs=fitsbase.mission_to_iso(tstart),
        date_end=fitsbase.mission_to_iso(tstop),
    )
    header["CREATOR"] = (CREATOR, "Software that create 1st the file")
    fitsbase.add_timing(header, tstart=tstart, tstop=tstop, timedel=SAMPLE_INTERVAL_SECONDS)
    header["HDUCLASS"] = (fitsbase.HDUCLASS, "Format conforms to OGIP standard")
    header["HDUCLAS1"] = (fitsbase.HDUCLAS1, "hduclas1")
    fitsbase.add_processing(header, seqpnum=seqpnum)


def write_att_file(
    path: Path | str,
    *,
    attitude: Sequence[AttitudeSample],
    ephemeris: FdEphemeris,
    saa_intervals: np.ndarray,
    obs_id: str,
    seqpnum: int = 1,
    verify: bool = True,
) -> Path:
    if not attitude:
        raise ValueError("attitude sample list is empty")

    start = np.array([s.time for s in attitude], dtype=np.float64)
    primary = fits.PrimaryHDU()
    fitsbase.add_identity(
        primary.header,
        instrume=INSTRUME,
        obs_id=obs_id,
        date_obs=fitsbase.mission_to_iso(float(start.min())),
        date_end=fitsbase.mission_to_iso(float(start.max() + SAMPLE_INTERVAL_SECONDS)),
    )
    primary.header["CREATOR"] = (CREATOR, "Software that create 1st the file")

    hdul = fits.HDUList(
        [
            primary,
            _sc_data_hdu(attitude, ephemeris, saa_intervals, obs_id=obs_id, seqpnum=seqpnum),
        ]
    )
    return fitsbase.write_verified(hdul, path, verify=verify)
