#############################################################################
# File    : comprehensive_handoff.py
# Author  : WingYeung Ma
# Version : 2026-11-25 - Initial version.
# Notes   : For each full pass, makes the folder for its L1/L2 products, then
#           writes the pass L2 as input for the Comprehensive pipeline, which
#           starts that pipeline.
#############################################################################

#############################################################################
# Imports
#############################################################################

from __future__ import annotations

import os
import shutil
from pathlib import Path

import yaml

from pipeline.nuclearizer_run import parse_l0_filename


#############################################################################
# Pass Run Folder
#############################################################################

def pass_run_root(l0_file: str | Path, output_root: str | Path) -> Path:
    l0_info = parse_l0_filename(l0_file)
    return Path(output_root) / l0_info.observation_id / f"v{l0_info.version:02d}"


def prepare_pass(l0_file: str | Path, output_root: str | Path) -> str:
    run_root = pass_run_root(l0_file, output_root)
    run_root.mkdir(parents=True, exist_ok=True)
    return str(run_root)


#############################################################################
# Comprehensive Input
#############################################################################

def fetch_large_files(config: dict, files_root: Path) -> None:
    # Download from COSI's Wasabi storage; skips files that are already there with the right MD5
    from cosipy.util import fetch_wasabi_file

    files_root.mkdir(parents=True, exist_ok=True)
    for large_file in config["large_files"].values():
        fetch_wasabi_file(
            large_file["wasabi"],
            output=files_root / Path(large_file["wasabi"]).name,
            unzip=large_file.get("unzip", False),
            checksum=large_file["md5"],
        )


def place_comprehensive_input(
    l0_file: str | Path,
    run_root: str | Path,
    config_file: str | Path,
    files_root: str | Path,
    data_root: str | Path,
) -> str:

    from pipeline.nuclearizer_l2_to_cosipy_event import convert_l2_to_events

    config = yaml.safe_load(Path(config_file).read_text())
    files_root = Path(files_root)
    data_root = Path(data_root)
    fetch_large_files(config, files_root)

    l0_info = parse_l0_filename(l0_file)
    day = l0_info.observation_date
    month = day.strftime("%Y_%m")
    day_dir = data_root / "obs" / month / day.strftime(config["day_folder"])
    transient_id = f"{day:%y%m%d}{l0_info.version:03d}"

    # Make new folder for the files if not exist yet
    for name in ("auxil", "gct", "acs", "bto"):
        (day_dir / name).mkdir(parents=True, exist_ok=True)
    for label in ("u", "t"):
        for version in ("current", "previous"):
            for name in ("products", "plots"):
                (data_root / "transient" / month / f"{transient_id}{label}" / version / name).mkdir(parents=True, exist_ok=True)

    # Small files from the Comprehensive pipeline's example
    example_dir = Path(config["example_dir"])
    for name in config["example_files"]:
        shutil.copyfile(example_dir / name, day_dir / "auxil" / name)

    # Large files, linked from the downloaded copies
    for large_file in config["large_files"].values():
        name = Path(large_file["wasabi"]).name
        if large_file.get("unzip"):
            name = name.removesuffix(".gz")
        target = day_dir / "auxil" / name
        if not target.exists():
            os.link(files_root / name, target)

    # Main config with our settings
    template = yaml.safe_load((example_dir / config["template"]).read_text())
    template["general_pipeline_config"].update(config["template_settings"])
    (data_root / config["template"]).write_text(yaml.safe_dump(template, sort_keys=False))

    # Events last: the Comprehensive pipeline starts when this file appears
    l2_files = sorted((Path(run_root) / "L2").glob("*_l2.fits"))
    if len(l2_files) != 1:
        raise ValueError(f"expected one L2 file in {Path(run_root) / 'L2'}, found {l2_files}")
    events_path = day_dir / "gct" / "data_grbdc3_full.fits"
    temporary_path = events_path.with_name(events_path.name + ".tmp")
    convert_l2_to_events(l2_files[0], temporary_path)
    temporary_path.rename(events_path)
    return str(events_path)


def run_place_comprehensive_input(kwargs: dict, pipeline_root: str):
    import sys

    if pipeline_root not in sys.path:
        sys.path.insert(0, pipeline_root)
    from pipeline.comprehensive_handoff import place_comprehensive_input

    return place_comprehensive_input(**kwargs)
