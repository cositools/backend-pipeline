# Read SAA intervals from Nuclearizer CSV or Flight Dynamics DUREVT files.

from __future__ import annotations

import csv
from pathlib import Path

import numpy as np

from . import fitsbase

SAA_TITLE = "SAA-South-Atlantic-Anomaly"


def read_saa_intervals(path: Path | str) -> np.ndarray:
    # SAA (start, stop) in mission seconds, one row per SAA pass
    path = Path(path)
    lines = [line.strip() for line in path.read_text().splitlines()]

    if path.suffix.lower() == ".csv":
        rows = csv.reader(line for line in lines if line)
        if next(rows, None) != ["start", "stop"]:
            raise ValueError(f"{path}: SAA CSV needs a start,stop header")
        
        intervals = [(float(start), float(stop)) for start, stop in rows]
    else:
        if SAA_TITLE not in lines:
            raise ValueError(f"{path}: no {SAA_TITLE} section")

        # Skip the section title and the column header.
        first_row = lines.index(SAA_TITLE) + 2
        intervals = []
        for line in lines[first_row:]:
            parts = line.split(",")
            # Another section or a blank line ends the SAA section.
            if len(parts) != 5:
                break
            intervals.append((fitsbase.fd_time_to_mission(parts[0]), fitsbase.fd_time_to_mission(parts[2])))

    intervals = np.array(intervals, dtype=float).reshape(-1, 2)
    if np.any(~np.isfinite(intervals)) or np.any(intervals[:, 1] < intervals[:, 0]):
        raise ValueError(f"{path}: SAA intervals must be finite with stop >= start")
    return intervals
