#############################################################################
# File    : comprehensive_handoff.py
# Author  : WingYeung Ma
# Version : 2026-11-25 - Initial version.
# Notes   : Pass ID and run folder for each full pass, and the handoff file
#           for the Comprehensive pipeline.
#############################################################################

#############################################################################
# Imports
#############################################################################

from __future__ import annotations

import json
from pathlib import Path

from pipeline.nuclearizer_run import parse_l0_filename


#############################################################################
# Globals
#############################################################################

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


def prepare_pass(l0_file: str | Path, output_root: str | Path) -> str:
    run_root = pass_run_root(l0_file, output_root)
    run_root.mkdir(parents=True, exist_ok=True)
    return str(run_root)


#############################################################################
# Comprehensive Handoff
#############################################################################

def write_comprehensive_handoff(l0_file: str | Path, run_root: str | Path) -> str:
    run_root = Path(run_root)
    l2_files = sorted(str(p) for p in (run_root / "L2").glob("*_l2.fits"))
    if not l2_files:
        raise FileNotFoundError(f"no L2 file in {run_root / 'L2'}")
    handoff = {
        "pass_id": pass_id(l0_file),
        "l0_file": str(l0_file),
        "l2_files": l2_files,
    }
    handoff_path = run_root / HANDOFF_NAME
    handoff_path.write_text(json.dumps(handoff, indent=2) + "\n")
    return str(handoff_path)
