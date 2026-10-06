#############################################################################
# File    : backend_ops.py
# Author  : WingYeung Ma
# Version : 2026-07-23 - Initial version.
# Notes   : Prepares file-driven Nuclearizer L0-to-L2 processing runs.
#############################################################################

#############################################################################
# Imports
#############################################################################

from __future__ import annotations

import calendar
import re
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path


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
    maximum_day = 366 if calendar.isleap(year) else 365
    if day_of_year < 1 or day_of_year > maximum_day:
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

def bundle_root(info: L0FileInfo, output_root: str | Path) -> Path:
    root = Path(output_root) / info.observation_id
    if info.product == "transient":
        root = root / f"alert{info.alert_number}"
    return root


#############################################################################
# Nuclearizer Product Naming
#############################################################################

def nuclearizer_product_name(
    observation_id: str,
    level: str,
    split_number: int = 0,
) -> str:
    normalized_level = level.lower()
    if normalized_level not in {"l1a", "l1b", "l2"}:
        raise ValueError(f"Unsupported Nuclearizer product level: {level}")
    if split_number < 0 or split_number > 99:
        raise ValueError("Split number must be between 0 and 99")
    return (
        f"cs{observation_id}ged_{split_number:02d}_{normalized_level}.fits"
    )


#############################################################################
# Nuclearizer Configuration Rendering
#############################################################################

def _set_required_text(
    root: ElementTree.Element,
    xpath: str,
    value: str,
) -> None:
    element = root.find(xpath)
    if element is None:
        raise ValueError(f"Nuclearizer template is missing {xpath}")
    element.text = value


def prepare_nuclearizer_run(
    l0_file: str | Path,
    template_config: str | Path,
    saa_file: str | Path,
    output_root: str | Path,
    generated_config_root: str | Path,
    split_number: int = 0,
) -> str:
    info = parse_l0_filename(l0_file)
    if info.apid not in NUCLEARIZER_APIDS:
        raise ValueError(
            f"Nuclearizer does not support APID 0x{info.apid:03X}"
        )

    template_path = Path(template_config)
    if not template_path.is_file():
        raise FileNotFoundError(
            f"Nuclearizer template does not exist: {template_path}"
        )
    if not info.path.is_file():
        raise FileNotFoundError(f"L0 input does not exist: {info.path}")
    saa_path = Path(saa_file)
    if not saa_path.is_file():
        raise FileNotFoundError(
            f"SAA interval input does not exist: {saa_path}"
        )

    daily_root = bundle_root(info, output_root)
    l1a_dir = daily_root / "L1a"
    l1b_dir = daily_root / "L1b"
    l2_dir = daily_root / "L2"
    for directory in (l1a_dir, l1b_dir, l2_dir):
        directory.mkdir(parents=True, exist_ok=True)

    l1a_path = l1a_dir / nuclearizer_product_name(
        info.observation_id, "l1a", split_number
    )
    l1b_path = l1b_dir / nuclearizer_product_name(
        info.observation_id, "l1b", split_number
    )
    l2_path = l2_dir / nuclearizer_product_name(
        info.observation_id, "l2", split_number
    )
    event_path = l1b_dir / (
        f"cs{info.observation_id}ged_{split_number:02d}_l1b.tra"
    )

    tree = ElementTree.parse(template_path)
    root = tree.getroot()
    _set_required_text(
        root,
        "./ModuleOptions/XmlTagMeasurementLoaderL0/FileName",
        str(info.path),
    )
    _set_required_text(
        root,
        "./ModuleOptions/XmlTagSaverMeasurementsFITSL1a/FileName",
        str(l1a_path),
    )
    _set_required_text(
        root,
        "./ModuleOptions/XmlTagEventSaver/FileName",
        str(event_path),
    )
    _set_required_text(
        root,
        "./ModuleOptions/XmlTagSaverMeasurementsFITSL1b/FileName",
        str(l1b_path),
    )
    _set_required_text(
        root,
        "./ModuleOptions/XmlTagSaverMeasurementsFITSL2/FileName",
        str(l2_path),
    )
    _set_required_text(
        root,
        "./ModuleOptions/XmlTagSaverMeasurementsFITSL2/SAAFileName",
        str(saa_path),
    )

    config_directory = Path(generated_config_root) / info.observation_id
    config_directory.mkdir(parents=True, exist_ok=True)
    generated_path = config_directory / (
        f"{info.path.stem}_nuclearizer.cfg"
    )
    tree.write(generated_path, encoding="utf-8", xml_declaration=True)
    return str(generated_path)
