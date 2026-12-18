#############################################################################
# File    : aux_products.py
# Author  : WingYeung Ma
# Version : 2026-08-11 - Initial version.
# Notes   : Auxiliary bundle tasks (attitude, joblog, catalog)
#############################################################################

#############################################################################
# Imports
#############################################################################

from __future__ import annotations

import os
import sys
from pathlib import Path

import yaml

from pipeline.burst_alert import WINDOW_FILE, find_alert_file
from pipeline.nuclearizer_run import bundle_root, parse_l0_filename, sequence_id


#############################################################################
# Globals
#############################################################################

BURST_HK_REPORT = "hk_report.json"


#############################################################################
# External SDC tool
#############################################################################

def _add_sdc_tools_path():
    path = os.getenv("COSI_SDC_TOOLS_DIR")
    if path and path not in sys.path:
        sys.path.insert(0, path)


#############################################################################
# External Python Runner (called by ExternalPythonOperator)
#############################################################################

def run_auxiliary_writer(function_name, kwargs, pipeline_root, environment):
    import os
    import sys

    os.environ.update({name: value for name, value in environment.items() if value})
    if pipeline_root not in sys.path:
        sys.path.insert(0, pipeline_root)
    from pipeline import aux_products

    return getattr(aux_products, function_name)(**kwargs)


#############################################################################
# Attitude File (transient runs only, immediate generation)
#############################################################################

def generate_attitude(
    reference_l0_path: str | Path,
    output_root: str | Path,
    attitude_l0_path: str | Path | None = None,
    ephemeris_path: str | Path | None = None,
    saa_path: str | Path | None = None,
    attitude_config: str | Path | None = None,
) -> str:
    reference_info = parse_l0_filename(reference_l0_path)
    if reference_info.product != "transient":
        raise ValueError("attitude generation only applies to transient-alert runs")


    # FD files from either config/attitude.yaml or from params
    if attitude_config:
        config = yaml.safe_load(Path(attitude_config).read_text())
        ephemeris_path = ephemeris_path or config.get("ephemeris_file")
        if not saa_path:
            saa_files = [path for path in (config.get("saa_file"), config.get("durevt_file")) if path]
            for path in saa_files:
                if Path(path).is_file():
                    saa_path = path
                    break
            if saa_files and not saa_path:
                raise FileNotFoundError(f"SAA interval files not found: {', '.join(saa_files)}")
    if not ephemeris_path:
        raise ValueError("FD ephemeris not configured (ephemeris_file in config/attitude.yaml)")
    if not saa_path:
        raise ValueError("SAA intervals not configured (saa_file or durevt_file in config/attitude.yaml)")

    if attitude_l0_path:
        attitude_path = Path(attitude_l0_path)
    else:
        attitude_path = find_alert_file(reference_info.path, 0x0DC)
        if attitude_path is None:
            raise FileNotFoundError(f"no APID 0x0DC L0 file for alert{reference_info.alert_number}")

    if not attitude_path.is_file():
        raise FileNotFoundError(f"attitude L0 file not found: {attitude_path}")
    if not Path(ephemeris_path).is_file():
        raise FileNotFoundError(f"FD ephemeris file not found: {ephemeris_path}")
    if not Path(saa_path).is_file():
        raise FileNotFoundError(f"SAA interval file not found: {saa_path}")

    _add_sdc_tools_path()
    from pipeline.auxiliary.attitude import generate

    attitude_fits_path = generate(
        attitude_path,
        ephemeris_path,
        bundle_root(reference_info, output_root),
        sequence_number=sequence_id(reference_info),
        saa_path=saa_path,
    )
    return str(attitude_fits_path)


#############################################################################
# Background Monitoring File (daily runs only; ICD Table 6.2c)
#############################################################################

BKG_MAX_BINS = 500_000


def generate_bkg(
    l0_file: str | Path,
    output_root: str | Path,
    timedel: float = 10.0,
) -> str:
    l0_info = parse_l0_filename(l0_file)
    if l0_info.product != "observation":
        raise ValueError("bkg is a daily-bundle file; transient runs do not produce it")

    from pipeline.nuclearizer_run import nuclearizer_product_name
    bundle_dir = bundle_root(l0_info, output_root)
    l1a_path = bundle_dir / "gct" / nuclearizer_product_name(l0_info.observation_id, "l1a")
    if not l1a_path.is_file():
        raise FileNotFoundError(f"L1a product not found for bkg feeder: {l1a_path}")

    from pipeline.auxiliary.background import ged_rates_from_l1a, write_bkg_file

    time, singlesite, guardring = ged_rates_from_l1a(l1a_path, timedel=timedel)
    if len(time) > BKG_MAX_BINS:
        raise RuntimeError(f"bkg time span too large ({len(time)} bins) — sim data, not a real day")

    output_path = write_bkg_file(
        bundle_dir / f"cs{l0_info.observation_id}all_bkg.fits",
        time=time, timedel=timedel, obs_id=l0_info.observation_id,
        singlesite_rate=singlesite, guardring_rate=guardring,
    )
    return str(output_path)


#############################################################################
# Instrument HK File (configured C9 capture and CTM telemetry definitions)
#############################################################################

def _hk_inputs(l0_info, hk_config, input_dir, ctm_file, strip_map):
    # HK inputs from config/housekeeping.yaml
    if hk_config:
        config = yaml.safe_load(Path(hk_config).read_text()) or {}
        input_dir = input_dir or config.get("input_dir")
        ctm_file = ctm_file or config.get("ctm_file")
        strip_map = strip_map or config.get("strip_map")
    if not (ctm_file and strip_map):
        raise ValueError("HK conversion inputs not configured (ctm_file, strip_map in config/housekeeping.yaml)")

    return input_dir or l0_info.path.parent, ctm_file, strip_map


def generate_instr_hk(
    l0_file: str | Path,
    output_root: str | Path,
    *,
    input_dir: str | Path | None = None,
    ctm_file: str | Path | None = None,
    strip_map: str | Path | None = None,
    hk_config: str | Path | None = None,
) -> str:
    l0_info = parse_l0_filename(l0_file)
    if l0_info.product != "observation":
        raise ValueError("instr_hk is a daily-bundle file; transient runs do not produce it")

    input_dir, ctm_file, strip_map = _hk_inputs(l0_info, hk_config, input_dir, ctm_file, strip_map)
    for path in (ctm_file, strip_map):
        if not Path(path).is_file():
            raise FileNotFoundError(f"HK input file not found: {path}")
    if not Path(input_dir).is_dir():
        raise FileNotFoundError(f"HK input folder not found: {input_dir}")

    _add_sdc_tools_path()
    from pipeline.auxiliary import housekeeping as icd_hk

    hk_inputs = icd_hk.find_inputs(input_dir)
    if not any(hk_inputs.values()):
        raise FileNotFoundError(f"no HK APID files (0x0C6/0x0ED/0x0EC/0x0D8/0x0F3) in {input_dir}")
    print("[aux_products] instr_hk inputs: "
          + ", ".join(f"{kind} {len(paths)}" for kind, paths in hk_inputs.items()))

    report = icd_hk.generate_daily_set(hk_inputs, ctm_file, strip_map, output_root)
    written_count = 0
    for day, files in report.items():
        for name, result in files.items():
            print(f"[aux_products] {day} {name}: {result}")
            if not str(result).endswith(".fits"):
                raise RuntimeError(f"HK product {day}/{name} was not written: {result}")
            written_count += 1
    if written_count == 0:
        raise RuntimeError(f"instr_hk wrote no files: {report}")
    return f"{written_count} HK files for {len(report)} days under {output_root}"


#############################################################################
# Burst HK Files (cut from the full-pass HK for each waiting burst)
#############################################################################

def generate_burst_hk(
    l0_file: str | Path,
    trigger_root: str | Path,
    *,
    input_dir: str | Path | None = None,
    ctm_file: str | Path | None = None,
    strip_map: str | Path | None = None,
    hk_config: str | Path | None = None,
) -> str:
    import json
    from datetime import timedelta

    l0_info = parse_l0_filename(l0_file)
    pass_date = l0_info.observation_date
    search_dates = (pass_date, pass_date - timedelta(days=1))

    pending_windows = {}
    for day in search_dates:
        window_pattern = f"{day:%Y_%m}/{day:%y%m%d}[0-9][0-9][0-9]/work/{WINDOW_FILE}"
        for window_path in sorted(Path(trigger_root).glob(window_pattern)):
            if (window_path.parent / BURST_HK_REPORT).exists():
                continue
            window = json.loads(window_path.read_text())
            trigger_id = window["trigger_id"]
            hk_start_unix = float(window["hk_tstart"])
            hk_stop_unix = float(window["hk_tstop"])
            burst_products_dir = window_path.parent.parent / "current"
            pending_windows[trigger_id] = (hk_start_unix, hk_stop_unix, burst_products_dir)

    if not pending_windows:
        return f"no burst of {pass_date:%Y%m%d} or the day before is waiting for HK"

    input_dir, ctm_file, strip_map = _hk_inputs(l0_info, hk_config, input_dir, ctm_file, strip_map)

    _add_sdc_tools_path()
    from pipeline.auxiliary import housekeeping as icd_hk

    hk_inputs = icd_hk.find_inputs(input_dir)
    if not any(hk_inputs.values()):
        raise FileNotFoundError(f"no HK APID files in {input_dir}")

    report = icd_hk.generate_window_sets(
        hk_inputs,
        ctm_file,
        strip_map,
        pending_windows,
        kinds=icd_hk.EVENT_KINDS,
        require_coverage=True,
    )

    for trigger_id in pending_windows:
        if trigger_id not in report:
            raise RuntimeError(f"no housekeeping result for burst {trigger_id}")
        files = report[trigger_id]
        if "pending" in files:
            raise RuntimeError(f"incomplete HK coverage for burst {trigger_id}: {files['pending']}")
        for kind in icd_hk.EVENT_KINDS:
            filename = icd_hk.hk_name(trigger_id, kind)
            result = files.get(filename)
            if result is None or not str(result).endswith(".fits"):
                raise RuntimeError(f"HK product {filename} was not written: {result}")

    written_trigger_ids = []
    for trigger_id, files in report.items():
        print(f"[aux_products] burst {trigger_id}: {files}")
        _, _, burst_products_dir = pending_windows[trigger_id]
        report_path = burst_products_dir.parent / "work" / BURST_HK_REPORT
        report_record = {
            "trigger_id": trigger_id,
            "pass_l0_file": str(l0_file),
            "files": files,
        }
        report_path.write_text(json.dumps(report_record, indent=2) + "\n")
        written_trigger_ids.append(trigger_id)

    return f"burst HK written for {', '.join(written_trigger_ids)}"


#############################################################################
# Joblog (rendered before the catalog so the catalog can list it)
#############################################################################

def render_joblog(
    l0_file: str | Path,
    output_root: str | Path,
    **context,
) -> str:
    from pipeline.auxiliary.joblog import write_joblog

    l0_info = parse_l0_filename(l0_file)
    bundle_dir = bundle_root(l0_info, output_root)

    tasks = []
    started = finished = ""
    dag_run = context.get("dag_run")
    pipeline = "backend-pipeline"
    if dag_run is not None:
        pipeline = f"{dag_run.dag_id} run {dag_run.run_id}"
        started = str(dag_run.start_date or "")
        finished = str(dag_run.end_date or "")
        for task_instance in dag_run.get_task_instances():
            tasks.append({
                "name": task_instance.task_id,
                "status": str(task_instance.state),
                "started": str(task_instance.start_date or ""),
                "finished": str(task_instance.end_date or ""),
                "detail": "",
            })

    sequence = sequence_id(l0_info)
    output_path = write_joblog(bundle_dir / f"cs{sequence}_joblog.html", {
        "sequence": sequence,
        "stream": l0_info.product,
        "pipeline": pipeline,
        "started": started,
        "finished": finished,
        "tasks": tasks,
    })
    return str(output_path)


#############################################################################
# Bundle Catalog (must run after every other writer)
#############################################################################

def generate_catfile(
    l0_file: str | Path,
    output_root: str | Path,
) -> str:
    from pipeline.auxiliary.catalog import write_catfile

    l0_info = parse_l0_filename(l0_file)
    bundle_dir = bundle_root(l0_info, output_root)
    sequence = sequence_id(l0_info)

    day = l0_info.observation_date.strftime("%Y-%m-%d")
    output_path = write_catfile(
        bundle_dir,
        sequence=sequence,
        obs_id=sequence,
        date_obs=f"{day}T00:00:00",
        date_end=f"{day}T23:59:59",
    )
    return str(output_path)
