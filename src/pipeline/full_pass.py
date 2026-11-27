#############################################################################
# File    : full_pass.py
# Author  : WingYeung Ma
# Version : 2026-11-25 - Initial version.
# Notes   : Pass ID, delta L0 and summary for each full pass, and the handoff
#           file for the Comprehensive pipeline.
#############################################################################

#############################################################################
# Imports
#############################################################################

from __future__ import annotations

import json
from pathlib import Path

from pipeline.nuclearizer_run import parse_l0_filename
from pipeline.l0_delta import DEFAULT_MAX_GAP_S, make_delta


#############################################################################
# Globals
#############################################################################

SUMMARY_NAME = "pass_summary.json"
HANDOFF_NAME = "comprehensive_handoff.json"


#############################################################################
# Pass Naming
#############################################################################

def pass_id(l0_file: str | Path) -> str:
    l0_info = parse_l0_filename(l0_file)
    return f"{l0_info.observation_id}_v{l0_info.version:02d}"


def pass_run_root(l0_file: str | Path, output_root: str | Path) -> Path:
    l0_info = parse_l0_filename(l0_file)
    return Path(output_root) / l0_info.observation_id / f"v{l0_info.version:02d}"


#############################################################################
# Pass Delta
#############################################################################

def prepare_pass(
    l0_file: str | Path,
    work_root: str | Path,
    output_root: str | Path,
    max_gap_s: float = DEFAULT_MAX_GAP_S,
) -> dict:
    pass_identifier = pass_id(l0_file)
    run_root = pass_run_root(l0_file, output_root)
    delta_l0_dir = Path(work_root) / pass_identifier
    summary = make_delta(l0_file, delta_l0_dir, max_gap_s=max_gap_s)
    summary.update(pass_id=pass_identifier, run_root=str(run_root))
    run_root.mkdir(parents=True, exist_ok=True)
    (run_root / SUMMARY_NAME).write_text(json.dumps(summary, indent=2) + "\n")
    return summary


#############################################################################
# Comprehensive Handoff
#############################################################################

def write_comprehensive_handoff(run_root: str | Path) -> str:
    run_root = Path(run_root)
    summary = json.loads((run_root / SUMMARY_NAME).read_text())
    l2_files = sorted(str(p) for p in (run_root / "L2").glob("*_l2.fits"))
    if not l2_files:
        raise FileNotFoundError(f"no L2 file in {run_root / 'L2'}")
    handoff = {
        "pass_id": summary["pass_id"],
        "l0_file": summary["new_file"],
        "previous_l0_file": summary["previous_file"],
        "delta_l0_file": summary["delta_file"],
        "l2_files": l2_files,
        "time_ranges_gps": summary["time_ranges_gps"],
        "time_ranges_unix": summary["time_ranges_unix"],
        "packet_counts": summary["counts"],
    }
    handoff_path = run_root / HANDOFF_NAME
    handoff_path.write_text(json.dumps(handoff, indent=2) + "\n")
    return str(handoff_path)
