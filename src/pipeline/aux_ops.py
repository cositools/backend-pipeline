#############################################################################
# File    : aux_ops.py
# Author  : WingYeung Ma
# Version : 2026-08-11 - Initial version.
# Notes   : Auxiliary bundle tasks (attitude, joblog, catalog)
#############################################################################

#############################################################################
# Imports
#############################################################################

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from pipeline.backend_ops import bundle_root, parse_l0_filename

#############################################################################
### Auxiliary Import Path
#############################################################################

COSI_SDC_ROOT_DEFAULT = "/home/gamma/airflow/modules_pool_sdc"

def _import_auxiliary():
    sdc_root = os.getenv("COSI_SDC_ROOT") or COSI_SDC_ROOT_DEFAULT
    if sdc_root not in sys.path:
        sys.path.insert(0, sdc_root)
    import auxiliary.src 


def _skip_exception() -> type[Exception]:
    # AirflowSkipException inside Airflow; plain RuntimeError elsewhere
    try:
        from airflow.exceptions import AirflowSkipException
        return AirflowSkipException
    except ImportError:
        return RuntimeError


#############################################################################
# Attitude File (transient runs only, immediate generation)
#############################################################################

def generate_attitude(
    l0_file: str | Path,
    output_root: str | Path,
    attitude_l0_file: str | Path | None = None,
    fd_ephemeris_file: str | Path | None = None,
) -> str:

    skip = _skip_exception()
    info = parse_l0_filename(l0_file)
    if info.product != "transient":
        raise skip("attitude generation only applies to transient-alert runs")

    attitude_l0_file = attitude_l0_file or os.getenv("COSI_ATT_L0_FILE", "")
    fd_ephemeris_file = fd_ephemeris_file or os.getenv("COSI_FD_EPHEMERIS_FILE", "")
    if not fd_ephemeris_file:
        raise skip("FD ephemeris feed not configured (COSI_FD_EPHEMERIS_FILE)")

    if attitude_l0_file:
        attitude_path = Path(attitude_l0_file)
    else:
        name = re.sub(r"apid0x[0-9A-Fa-f]{3}", "apid0x0DC", info.path.name)
        attitude_path = next(
            (path for path in info.path.parent.glob("*.dat")
             if path.name.lower() == name.lower()),
            None,
        )
        if attitude_path is None:
            raise skip(f"no APID 0x0DC L0 file for alert{info.alert_number}: {name}")

    if not attitude_path.is_file():
        raise FileNotFoundError(f"attitude L0 file not found: {attitude_path}")
    if not Path(fd_ephemeris_file).is_file():
        raise FileNotFoundError(f"FD ephemeris file not found: {fd_ephemeris_file}")

    _import_auxiliary()
    from auxiliary.src.att.generate import generate

    out = generate(attitude_path, fd_ephemeris_file, bundle_root(info, output_root))
    return str(out)


#############################################################################
# Background Monitoring File (daily runs only; ICD Table 6.2c)
#############################################################################

BKG_MAX_BINS = 500_000     # guard against sim data spanning months of mission time


def generate_bkg(
    l0_file: str | Path,
    output_root: str | Path,
    timedel: float = 10.0,
) -> str:
    # Daily-bundle file: skip on transient runs (not in the transient/TDRSS bundles).
    skip = _skip_exception()
    info = parse_l0_filename(l0_file)
    if info.product != "observation":
        raise skip("bkg is a daily-bundle file; transient runs do not produce it")

    from pipeline.backend_ops import nuclearizer_product_name
    root = bundle_root(info, output_root)
    l1a = root / "L1a" / nuclearizer_product_name(info.observation_id, "l1a")
    if not l1a.is_file():
        raise FileNotFoundError(f"L1a product not found for bkg feeder: {l1a}")

    _import_auxiliary()
    from auxiliary.src.bkg.ged_rates import ged_rates_from_l1a
    from auxiliary.src.bkg.generate import write_bkg_file

    time, singlesite, guardring = ged_rates_from_l1a(l1a, timedel=timedel)
    if len(time) > BKG_MAX_BINS:
        raise skip(f"bkg time span too large ({len(time)} bins) — sim data, not a real day")

    out = write_bkg_file(
        root / f"cs{info.observation_id}all_bkg.fits",
        time=time, timedel=timedel, obs_id=info.observation_id,
        singlesite_rate=singlesite, guardring_rate=guardring,
    )
    return str(out)


#############################################################################
### Instrument HK File (configured C9 capture and CTM telemetry definitions)
#############################################################################

def generate_instr_hk(
    l0_file: str | Path,
    output_root: str | Path,
    *,
    packet_file: str | Path | None = None,
    ctm_file: str | Path | None = None,
) -> str:
    skip = _skip_exception()
    info = parse_l0_filename(l0_file)
    if info.product != "observation":
        raise skip("instr_hk is a daily-bundle file; transient runs do not produce it")

    packet_file = packet_file or os.getenv("COSI_HK_PACKET_FILE", "")
    ctm_file = ctm_file or os.getenv("COSI_HK_CTM_FILE", "")
    if not (packet_file and ctm_file):
        raise skip("HK feeds not configured (COSI_HK_PACKET_FILE, COSI_HK_CTM_FILE)")
    for path in (packet_file, ctm_file):
        if not Path(path).is_file():
            raise FileNotFoundError(f"HK input file not found: {path}")

    _import_auxiliary()
    from auxiliary.src.instr_hk.generate import generate
    out = generate(packet_file, ctm_file, bundle_root(info, output_root))
    return str(out)


#############################################################################
# Joblog (rendered before the catalog so the catalog can list it)
#############################################################################

def render_joblog(
    l0_file: str | Path,
    output_root: str | Path,
    **context,
) -> str:
    _import_auxiliary()
    from auxiliary.src.joblog.generate import write_joblog

    info = parse_l0_filename(l0_file)
    root = bundle_root(info, output_root)

    tasks = []
    started = finished = ""
    dag_run = context.get("dag_run")
    pipeline = "backend-pipeline"
    if dag_run is not None:
        pipeline = f"cosidag_backend run {dag_run.run_id}"
        started = str(dag_run.start_date or "")
        finished = str(dag_run.end_date or "")
        for ti in dag_run.get_task_instances():
            tasks.append({
                "name": ti.task_id,
                "status": str(ti.state),
                "started": str(ti.start_date or ""),
                "finished": str(ti.end_date or ""),
                "detail": "",
            })

    out = write_joblog(root / f"cs{info.observation_id}_joblog.html", {
        "sequence": info.observation_id,
        "stream": info.product,
        "pipeline": pipeline,
        "started": started,
        "finished": finished,
        "tasks": tasks,
    })
    return str(out)


#############################################################################
# Bundle Catalog (must run after every other writer)
#############################################################################

def generate_catfile(
    l0_file: str | Path,
    output_root: str | Path,
) -> str:
    _import_auxiliary()
    from auxiliary.src.catfile.generate import write_catfile

    info = parse_l0_filename(l0_file)
    root = bundle_root(info, output_root)

    # Transient sequence naming for the archive is still TBD; keep the alert
    # number in the sequence so same-day bundles never collide.
    sequence = info.observation_id
    if info.product == "transient":
        sequence = f"{info.observation_id}_alert{info.alert_number}"

    day = info.observation_date.strftime("%Y-%m-%d")
    out = write_catfile(
        root,
        sequence=sequence,
        obs_id=info.observation_id,
        date_obs=f"{day}T00:00:00",
        date_end=f"{day}T23:59:59",
    )
    return str(out)
