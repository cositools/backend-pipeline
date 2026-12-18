#############################################################################
# File    : nuclearizer_run.py
# Author  : WingYeung Ma
# Version : 2026-07-23 - Initial version.
# Notes   : Prepares file-driven Nuclearizer L0-to-L2 processing runs, with
#           all inputs read from config/nuclearizer.yaml.
#############################################################################

#############################################################################
# Imports
#############################################################################

from __future__ import annotations

import calendar
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import yaml


#############################################################################
# APID Routing
#############################################################################

TRANSIENT_APIDS = frozenset(range(0x0DA, 0x0DF))
OBSERVATION_APIDS = frozenset(range(0x0E0, 0x0E5))
NUCLEARIZER_APIDS = frozenset({0x0DD, 0x0E2, 0x0E3})


#############################################################################
# L0 Filename Definitions
#############################################################################

OBSERVATION_FILENAME = re.compile(
    r"^COSI_L0_obs_(?P<year>\d{4})_(?P<day_of_year>\d{3})_"
    r"apid0x(?P<apid>[0-9A-Fa-f]{3})_v(?P<version>\d{2})\.dat$"
)
TRANSIENT_FILENAME = re.compile(
    r"^COSI_L0_transient_alert(?P<alert_number>[1-9]\d*)_"
    r"(?P<year>\d{4})_(?P<day_of_year>\d{3})_"
    r"apid0x(?P<apid>[0-9A-Fa-f]{3})_v(?P<version>\d{2})\.dat$"
)


#############################################################################
# L0 File Information
#############################################################################

@dataclass(frozen=True)
class L0FileInfo:
    path: Path
    product: str
    observation_date: date
    apid: int
    version: int
    alert_number: int | None = None

    @property
    def observation_id(self) -> str:
        return self.observation_date.strftime("%Y%m%d")


#############################################################################
# L0 Filename Parsing
#############################################################################

def parse_l0_filename(file_path: str | Path) -> L0FileInfo:
    path = Path(file_path)
    match = OBSERVATION_FILENAME.fullmatch(path.name)
    product = "observation"

    if match is None:
        match = TRANSIENT_FILENAME.fullmatch(path.name)
        product = "transient"

    if match is None:
        raise ValueError(f"Not a COSI ICD L0 filename: {path.name}")

    year = int(match.group("year"))
    day_of_year = int(match.group("day_of_year"))
    days_in_year = 366 if calendar.isleap(year) else 365
    if not 1 <= day_of_year <= days_in_year:
        raise ValueError(
            f"Invalid UTC day-of-year {day_of_year:03d} for {year}"
        )

    apid = int(match.group("apid"), 16)
    expected_apids = (
        OBSERVATION_APIDS if product == "observation" else TRANSIENT_APIDS
    )
    if apid not in expected_apids:
        raise ValueError(
            f"APID 0x{apid:03X} is not a documented {product} APID"
        )

    version = int(match.group("version"))
    if version < 1:
        raise ValueError("L0 file versions start at 01")

    observation_date = date(year, 1, 1) + timedelta(days=day_of_year - 1)
    alert_number = (
        int(match.group("alert_number")) if product == "transient" else None
    )
    return L0FileInfo(
        path=path,
        product=product,
        observation_date=observation_date,
        apid=apid,
        version=version,
        alert_number=alert_number,
    )


#############################################################################
# Bundle Layout
#############################################################################

def sequence_id(info: L0FileInfo) -> str:
    # sequence ID: YYYYMMDD (daily) or the trigger ID YYMMDDXXX (burst).
    if info.product == "transient":
        from pipeline.burst_alert import alert_trigger_id

        return alert_trigger_id(info.path)
    return info.observation_id


def bundle_root(info: L0FileInfo, output_root: str | Path) -> Path:
    if info.product == "transient":
        trigger_id = sequence_id(info)
        trigger_month = f"20{trigger_id[:2]}_{trigger_id[2:4]}"
        return Path(output_root) / trigger_month / trigger_id / "current"
    observation_month = info.observation_date.strftime("%Y_%m")
    return Path(output_root) / observation_month / info.observation_id


def work_root(info: L0FileInfo, output_root: str | Path) -> Path:
    bundle_dir = bundle_root(info, output_root)
    if info.product == "transient":
        return bundle_dir.parent / "work"
    return bundle_dir


#############################################################################
# Nuclearizer Product Naming
#############################################################################

def nuclearizer_product_name(sequence: str, level: str) -> str:
    #csYYYYMMDDgct_<level>.fits (daily) or csYYMMDDXXXgct_<level>.fits (burst)
    normalized_level = level.lower()
    if normalized_level not in {"l1a", "l1b", "l2"}:
        raise ValueError(f"Unsupported Nuclearizer product level: {level}")
    return f"cs{sequence}gct_{normalized_level}.fits"


#############################################################################
# Nuclearizer Configuration Rendering
#############################################################################

# Take input file from config/nuclearizer.yaml and pass it to Nuclearizer configuration
INPUT_XPATHS = {
    "geometry": ["./GeometryFileName"],
    "revan_config": ["./ModuleOptions/XmlTagRevan/RevanConfigurationFileName"],
    "strip_map": [
        "./ModuleOptions/XmlTagMeasurementLoaderL0/FileNameStripMap",
        "./ModuleOptions/XmlTagTACCalibration/StripMapFileName",
    ],
    "energy": ["./ModuleOptions/XmlTagEnergyCalibration/FileName"],
    "tac": ["./ModuleOptions/XmlTagTACCalibration/TACCalFileName"],
    "depth_coefficients": ["./ModuleOptions/XmlTagDepthCalibration/CoeffsFileName"],
    "depth_splines": ["./ModuleOptions/XmlTagDepthCalibration/SplinesFileName"],
}


def _set_required_text(
    xml_root: ElementTree.Element,
    xpath: str,
    value: str,
) -> None:
    element = xml_root.find(xpath)
    if element is None:
        raise ValueError(f"Nuclearizer template is missing {xpath}")
    element.text = value


def prepare_nuclearizer_run(
    l0_file: str | Path,
    template_config: str | Path,
    saa_file: str | Path,
    output_root: str | Path,
    generated_config_root: str | Path,
    trigger_l0_path: str | Path | None = None,
    input_paths: dict[str, str | Path] | None = None,
) -> str:
    l0_info = parse_l0_filename(l0_file)
    if l0_info.apid not in NUCLEARIZER_APIDS:
        raise ValueError(
            f"Nuclearizer does not support APID 0x{l0_info.apid:03X}"
        )

    template_config_path = Path(template_config)

    if template_config_path.is_dir():
        template_name = "L0_to_L2_transient.cfg" if l0_info.product == "transient" else "L0_to_L2.cfg"
        template_config_path = template_config_path / l0_info.observation_id / template_name
    if not template_config_path.is_file():
        raise FileNotFoundError(
            f"Nuclearizer template does not exist: {template_config_path}"
        )
    if not l0_info.path.is_file():
        raise FileNotFoundError(f"L0 input does not exist: {l0_info.path}")
    saa_intervals_path = Path(saa_file)
    if not saa_intervals_path.is_file():
        raise FileNotFoundError(
            f"SAA interval input does not exist: {saa_intervals_path}"
        )

    if l0_info.product == "transient":
        # Burst FITS go in current/ and TRA goes in work/.
        reference_info = l0_info
        if trigger_l0_path is not None:
            from pipeline.burst_alert import check_same_alert

            reference_info = parse_l0_filename(trigger_l0_path)
            if reference_info.apid != 0x0DA or reference_info.product != "transient":
                raise ValueError(f"not a transient trigger file: {trigger_l0_path}")
            check_same_alert({"events_file": l0_info.path, "trigger_file": reference_info.path})
        sequence = sequence_id(reference_info)
        l1a_dir = l1b_dir = l2_dir = bundle_root(reference_info, output_root)
        tra_dir = work_root(reference_info, output_root)
        attitude_path = bundle_root(reference_info, output_root) / f"cs{sequence}_att.fits"
    else:
        # Daily and full-pass FITS go in the obs/YYYY_MM/YYYYMMDD/gct/.
        sequence = l0_info.observation_id
        l1a_dir = l1b_dir = l2_dir = tra_dir = bundle_root(l0_info, output_root) / "gct"
        attitude_path = bundle_root(l0_info, output_root) / f"cs{sequence}_att.fits"
    fits_filenames = {
        level: nuclearizer_product_name(sequence, level)
        for level in ("l1a", "l1b", "l2")
    }
    tra_filename = f"cs{sequence}gct_l1b.tra"
    for directory in (l1a_dir, l1b_dir, l2_dir, tra_dir):
        directory.mkdir(parents=True, exist_ok=True)

    l1a_path = l1a_dir / fits_filenames["l1a"]
    l1b_path = l1b_dir / fits_filenames["l1b"]
    l2_path = l2_dir / fits_filenames["l2"]
    tra_path = tra_dir / tra_filename

    dated_configs_dir = Path(generated_config_root) / l0_info.observation_id
    dated_configs_dir.mkdir(parents=True, exist_ok=True)
    config_stem = l0_info.path.stem
    generated_config_path = dated_configs_dir / f"{config_stem}_nuclearizer.cfg"

    # Copy the SAA file in the shared data directory.
    saa_copy_path = dated_configs_dir / f"{config_stem}_saa_intervals.csv"
    shutil.copyfile(saa_intervals_path, saa_copy_path)

    tree = ElementTree.parse(template_config_path)
    xml_root = tree.getroot()
    runtime_paths = {
        "./ModuleOptions/XmlTagMeasurementLoaderL0/FileName": l0_info.path,
        "./ModuleOptions/XmlTagSaverMeasurementsFITSL1a/FileName": l1a_path,
        "./ModuleOptions/XmlTagEventSaver/FileName": tra_path,
        "./ModuleOptions/XmlTagSaverMeasurementsFITSL1b/FileName": l1b_path,
        "./ModuleOptions/XmlTagSaverMeasurementsFITSL2/FileName": l2_path,
        "./ModuleOptions/XmlTagSaverMeasurementsFITSL2/SAAFileName": saa_copy_path,
    }
    for xpath, path in runtime_paths.items():
        _set_required_text(xml_root, xpath, str(path))

    # The L2 Galactic columns need the attitude file. Without it Nuclearizer writes them as NaN
    if attitude_path.is_file():
        _set_required_text(xml_root, "./ModuleOptions/XmlTagSaverMeasurementsFITSL2/AttitudeFileName", str(attitude_path))
    else:
        print(f"[nuclearizer_run] no attitude file {attitude_path}, the L2 Galactic columns will be NaN")

    for name, path in (input_paths or {}).items():
        if name not in INPUT_XPATHS:
            raise ValueError(f"Unknown Nuclearizer input: {name}")
        for xpath in INPUT_XPATHS[name]:
            _set_required_text(xml_root, xpath, str(path))

    tree.write(generated_config_path, encoding="utf-8", xml_declaration=True)
    return str(generated_config_path)


#############################################################################
# Nuclearizer Inputs
#############################################################################

def checkout_repository_file(pinned_file: dict, repositories_root: str | Path) -> Path:
    repository = pinned_file["repository"]
    commit = pinned_file["commit"]
    
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError(f"Commit must be a full 40-character SHA, not {commit}")

    # Reuse the checkout stored under <repositories_root>/<repository>/.
    repository_name = Path(repository).name.removesuffix(".git")
    checkout_dir = Path(repositories_root) / repository_name

    if not checkout_dir.is_dir():
        checkout_dir.parent.mkdir(parents=True, exist_ok=True)

        # Clone the whole repository in a temporary directory 
        with tempfile.TemporaryDirectory(prefix=".clone-", dir=checkout_dir.parent) as temporary_dir:
            source = Path(temporary_dir) / "source"
            subprocess.run(["git", "clone", "--quiet", "--", repository, str(source)], check=True)
            try:
                # Make the checkout available only after it is complete.
                source.rename(checkout_dir)
            except OSError:
                if not checkout_dir.is_dir():
                    raise

    # Move the checkout to the pinned commit if it is at another commit.
    current_commit = subprocess.run(
        ["git", "-C", str(checkout_dir), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if current_commit != commit:
        subprocess.run(["git", "-C", str(checkout_dir), "fetch", "--quiet", "origin"], check=True)
        subprocess.run(["git", "-C", str(checkout_dir), "checkout", "--quiet", "--detach", commit], check=True)
        
        # Remove files made for the old commit, such as the absorption tables
        subprocess.run(["git", "-C", str(checkout_dir), "clean", "-fdxq"], check=True)

    path = checkout_dir / pinned_file["file"]
    if not path.is_file():
        raise FileNotFoundError(f"{pinned_file['file']} does not exist in {repository} at {commit}")
    return path


#############################################################################
# Nuclearizer Run From Config
#############################################################################

def prepare_nuclearizer_run_from_config(
    l0_file: str | Path,
    nuclearizer_config: str | Path,
    staging_root: str | Path,
    output_root: str | Path,
    generated_config_root: str | Path,
    trigger_l0_path: str | Path | None = None,
) -> str:
    config_path = Path(nuclearizer_config)
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))

    calibration_dir = Path(config["calibration_dir"])
    input_paths = {
        name: calibration_dir / filename
        for name, filename in config["calibration"].items()
    }

    # Geometry and Revan settings come from pinned repositories.
    repositories_root = Path(staging_root) / "repositories"
    for name in ("geometry", "revan_config"):
        input_paths[name] = checkout_repository_file(config[name], repositories_root)

    return prepare_nuclearizer_run(
        l0_file=l0_file,
        template_config=config_path.parent / config["template"],
        saa_file=config_path.parent / config["saa_intervals"],
        output_root=output_root,
        generated_config_root=generated_config_root,
        trigger_l0_path=trigger_l0_path,
        input_paths=input_paths,
    )


#############################################################################
# Nuclearizer Command
#############################################################################

def nuclearizer_command(config_file: str) -> list[str]:
    script = Path(__file__).with_name("run_nuclearizer.sh").read_text(encoding="utf-8")
    return ["-c", script, "run_nuclearizer", config_file]
