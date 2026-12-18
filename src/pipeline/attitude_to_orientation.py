### Convert the ICD 6.2e SC_DATA table to COSIpy SpacecraftHistory format.

import logging
from pathlib import Path

import astropy.units as u
from astropy.coordinates import CartesianRepresentation, GCRS
from astropy.io import fits
import numpy as np

from pipeline.auxiliary import fitsbase

log = logging.getLogger(__name__)


def convert_attitude(input_file, output_file, *, frame, quaternion_order):
    from cosipy import SpacecraftHistory
    from scoords import Attitude

    input_file, output_file = Path(input_file), Path(output_file)
    if input_file.resolve() == output_file.resolve() or output_file.exists():
        raise FileExistsError(f"Refusing to overwrite {output_file}")
    if quaternion_order not in ("xyzw", "wxyz"):
        raise ValueError("quaternion_order must be xyzw or wxyz")

    with fits.open(input_file) as hdus:
        # ICD 6.2e: one SC_DATA row per attitude sample
        sc_data = hdus["SC_DATA"]
        header = sc_data.header

        seconds = np.asarray(sc_data.data["START"], dtype=float) * u.Unit(sc_data.columns["START"].unit).to(u.s)
        time = fitsbase.header_times(header, seconds)
        if len(time) < 2 or np.any(~np.isfinite(time.unix)) or np.any(np.diff(time.unix) <= 0):
            raise ValueError("SC_DATA START times must be finite and strictly increasing")

        quaternion = np.asarray(sc_data.data["QPARAM"], dtype=float)
        if quaternion_order == "wxyz":
            quaternion = quaternion[:, [1, 2, 3, 0]]
        norm = np.linalg.norm(quaternion, axis=1)
        if np.any(~np.isfinite(norm)) or np.any(np.abs(norm - 1) > 1e-3):
            raise ValueError("Attitude quaternions must be finite and approximately normalized")
        orientation = Attitude.from_quat(quaternion, frame=frame)

        unit = sc_data.columns["SC_POSITION"].unit
        if not unit:
            raise ValueError("SC_POSITION has no unit")
        # SC_POSITION is one (x, y, z) per row, astropy wants one array per axis
        position = np.asarray(sc_data.data["SC_POSITION"], dtype=float).T * u.Unit(unit).to(u.km)
        if np.any(~np.isfinite(position)):
            raise ValueError("Orbit positions must be finite")
        if np.any(np.linalg.norm(position, axis=0) <= 6378):
            raise ValueError("Orbit positions are inside Earth; check the position units")
        location = GCRS(CartesianRepresentation(position * u.km), obstime=time)
        livetime = (time[1:] - time[:-1]).to(u.s)
        history = SpacecraftHistory(time, orientation, location, livetime)
        test_only = bool(hdus[0].header.get("TESTDATA", False))

    output_file.parent.mkdir(parents=True, exist_ok=True)
    history.write_fits(output_file)
    with fits.open(output_file, mode="update") as hdus:
        for hdu in hdus:
            hdu.header["CREATOR"] = "backend-pipeline attitude_to_orientation"
            hdu.header["SRCFILE"] = input_file.name
            hdu.header["TESTDATA"] = test_only
            hdu.header["QFRAME"] = frame
            hdu.header["QORDER"] = quaternion_order
            hdu.header.add_history("Assumes body-to-inertial quaternions and geocentric inertial orbit positions.")
            hdu.add_checksum()
    log.info("orientation.generated", extra={"path": str(output_file), "samples": len(time)})
    return output_file
