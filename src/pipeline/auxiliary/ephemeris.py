# Reader for the Flight Dynamics EPHPRE5 predicted ephemeris:

from __future__ import annotations

from pathlib import Path

import numpy as np
from . import fitsbase

HEADER_PREFIX = '"Date (UTC)"'

class FdEphemeris:
    def __init__(self, time: np.ndarray, state: np.ndarray):
        # Sort them in time order
        # state is [[x1, y1, z1, vx1, vy1, vz1], [],...]
        order = np.argsort(time)
        self._time = time[order]
        self._state = state[order]
        if len(self._time) < 2 or np.any(np.diff(self._time) <= 0):
            raise ValueError("ephemeris needs at least two distinct sample times")
        if not np.all(np.isfinite(self._time)) or not np.all(np.isfinite(self._state)):
            raise ValueError("ephemeris times and state vectors must be finite")

    @classmethod
    def load(cls, path: Path | str) -> FdEphemeris:
        # Accept either the FD EPHPRE5 or a 7-column CSV
        with open(path) as source:
            header = source.readline()
            
            # check whether it is a FD EPHPRE5 file
            if header.lstrip().startswith(HEADER_PREFIX):
                times = []
                states = []
                for line in source:
                    parts = line.split()
                    if len(parts) < 8:
                        continue
                    times.append(fitsbase.fd_time_to_mission(f"{parts[0]} {parts[1]}"))
                    # convert from km to m and km/s to m/s
                    states.append([float(value) * 1000.0 for value in parts[2:8]])
                if not times:
                    raise ValueError(f"{path}: no state vectors found")
                return cls(time=np.asarray(times), state=np.asarray(states))
            
        # Check if it is a CSV file
        data = np.loadtxt(path, delimiter=",", comments="#", ndmin=2)
        if data.shape[1] != 7:
            raise ValueError(
                f"{path}: expected 7 columns (time,x,y,z,vx,vy,vz), got {data.shape[1]}"
            )
        return cls(time=data[:, 0], state=data[:, 1:])

    def interpolate(self, times: np.ndarray) -> np.ndarray:
        times = np.asarray(times, dtype=float)
        if times.min() < self._time[0] or times.max() > self._time[-1]:
            raise ValueError(
                f"times [{times.min()}, {times.max()}] outside ephemeris coverage "
                f"[{self._time[0]}, {self._time[-1]}]"
            )

        # Find the two samples around each requested time
        left = np.searchsorted(self._time, times, side="right") - 1
        left = np.clip(left, 0, len(self._time) - 2)
        duration = (self._time[left + 1] - self._time[left])[:, None]
        elapsed = (times - self._time[left])[:, None]
        p0, p1 = self._state[left, :3], self._state[left + 1, :3]
        v0, v1 = self._state[left, 3:], self._state[left + 1, 3:]

        # Cubic Hermite matches the position and velocity at both endpoints.
        slope = (p1 - p0) / duration
        quadratic = (3*slope - 2*v0 - v1) / duration
        cubic = (v0 + v1 - 2*slope) / duration**2
        position = p0 + elapsed*(v0 + elapsed*(quadratic + elapsed*cubic))
        velocity = v0 + elapsed*(2*quadratic + 3*elapsed*cubic)
        return np.column_stack((position, velocity))
