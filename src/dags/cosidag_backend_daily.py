#############################################################################
# File    : cosidag_backend_daily.py
# Author  : WingYeung Ma
# Version : 2026-07-23 - Initial version.
# Notes   : Runs the file-driven Nuclearizer L0-to-L2 backend pipeline.
#############################################################################

from datetime import datetime
import os
from pathlib import Path
import sys

sys.path.append("/home/gamma/airflow/modules")
sys.path.append(str(Path(__file__).resolve().parent.parent))

from cosidag import COSIDAG
from pipeline.daily_tasks import create_daily_tasks

L0_INPUT_PATTERN = r"COSI_L0_obs_\d{4}_\d{3}_apid0x0[Ee]2_v\d{2}\.dat"


with COSIDAG(
    dag_id="cosidag_backend_daily",
    start_date=datetime(2025, 1, 1),
    schedule_interval=None,
    catchup=False,
    monitoring_folders=[os.getenv("COSI_OBS_DIR", "/srv/cosi-sdc/data/l0/obs")],
    policy="file-driven",
    only_basename=f"regex:{L0_INPUT_PATTERN}",
    file_patterns={"l0_file": f"regex:{L0_INPUT_PATTERN}"},
    select_policy="latest_mtime",
    idle_seconds=5,
    min_files=1,
    max_active_runs=1,
    max_active_tasks=1,
    auto_retrig=True,
    sensor_timeout_seconds=7 * 24 * 3600,
    build_custom=create_daily_tasks,
    tags=["cosidag", "backend", "nuclearizer", "ged"],
) as dag:
    pass
