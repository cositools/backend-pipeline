#############################################################################
# File    : cosidag_backend_daily.py
# Author  : WingYeung Ma
# Version : 2026-07-23 - Initial version.
# Notes   : Daily 0x0E2 observation file -> Nuclearizer L2, plus the daily
#           HK, background, joblog and catalog files.
#############################################################################

#############################################################################
# Imports
#############################################################################

from datetime import datetime
import os
from pathlib import Path
import sys

sys.path.append("/home/gamma/airflow/modules")
sys.path.append(str(Path(__file__).resolve().parent.parent))

from airflow.models import Variable
from airflow.operators.empty import EmptyOperator
from airflow.operators.python import ExternalPythonOperator, PythonOperator
from cosidag import COSIDAG

from pipeline.aux_products import render_joblog, run_auxiliary_writer
from pipeline.backend_image_task import backend_image_task
from pipeline.nuclearizer_run import nuclearizer_command, prepare_nuclearizer_run_from_config


#############################################################################
# Globals
#############################################################################

L0_INPUT_PATTERN = r"COSI_L0_obs_\d{4}_\d{3}_apid0x0[Ee]2_v\d{2}\.dat"


#############################################################################
# Daily Task Builder
#############################################################################

def build_custom(dag):
    container_image = Variable.get(
        "backend_pipeline_image",
        default_var=os.getenv("BACKEND_PIPELINE_IMAGE", "backend-pipeline:latest"),
    )

    host_workspace_dir = os.path.normpath(
        os.getenv("COSI_WORKSPACE")
        or os.getenv("HOST_WORKSPACE_PATH")
        or os.path.expanduser("~/SSL/COSI")
    )
    container_data_dir = os.getenv("COSI_DATA_DIR", "/srv/cosi-sdc/data")
    host_data_dir = os.path.normpath(
        os.getenv("COSI_HOST_DATA_ROOT")
        or os.getenv("HOST_DATA_PATH")
        or f"{host_workspace_dir}/COSI-SDC/data"
    )

    # Get Nuclearizer Config
    nuclearizer_config = Variable.get(
        "nuclearizer_config",
        default_var=str(Path(__file__).resolve().parents[2] / "config" / "nuclearizer.yaml"),
    )
    nuclearizer_staging_dir = f"{container_data_dir}/config/nuclearizer"
    products_dir = os.getenv(
        "COSI_BACKEND_PRODUCT_ROOT",
        f"{container_data_dir}/obs",
    )
    generated_configs_dir = f"{container_data_dir}/config/backend/generated"

    science_l0_path = "{{ ti.xcom_pull(task_ids='resolve_inputs', key='l0_file') }}"

    prepare_nuclearizer_config = PythonOperator(
        task_id="prepare_nuclearizer_run",
        python_callable=prepare_nuclearizer_run_from_config,
        op_kwargs={
            "l0_file": science_l0_path,
            "nuclearizer_config": nuclearizer_config,
            "staging_root": nuclearizer_staging_dir,
            "output_root": products_dir,
            "generated_config_root": generated_configs_dir,
        },
        dag=dag,
    )

    run_nuclearizer = backend_image_task(
        dag,
        task_id="nuclearizer_l0_to_l2",
        image=container_image,
        entrypoint="bash",
        command=nuclearizer_command("{{ ti.xcom_pull(task_ids='prepare_nuclearizer_run') }}"),
        docker_mounts=[
            {"source": host_data_dir, "target": container_data_dir},
            {"source": host_workspace_dir, "target": host_workspace_dir, "read_only": True},
        ],
        shared_data_dir=container_data_dir,
    )

    prepare_nuclearizer_config >> run_nuclearizer

    bundle_inputs = {"l0_file": science_l0_path, "output_root": products_dir}

    sdc_python_path = os.getenv("EXTERNAL_PYTHON_SDC", "/home/gamma/envs/sdc/bin/python")
    pipeline_source_dir = str(Path(__file__).resolve().parent.parent)
    sdc_environment = {
        "COSI_SDC_ROOT": os.getenv("COSI_SDC_ROOT", ""),
        "COSI_SDC_TOOLS_DIR": os.getenv("COSI_SDC_TOOLS_DIR", ""),
        "COSI_HK_INPUT_DIR": os.getenv("COSI_HK_INPUT_DIR", ""),
        "COSI_HK_CTM_FILE": os.getenv("COSI_HK_CTM_FILE", ""),
        "COSI_HK_STRIP_MAP": os.getenv("COSI_HK_STRIP_MAP", ""),
    }

    write_instrument_hk = ExternalPythonOperator(
        task_id="write_instrument_hk",
        python=sdc_python_path,
        python_callable=run_auxiliary_writer,
        expect_airflow=False,
        op_kwargs={
            "function_name": "generate_instr_hk",
            "kwargs": bundle_inputs,
            "pipeline_root": pipeline_source_dir,
            "environment": sdc_environment,
        },
        dag=dag,
    )

    bundle_complete = EmptyOperator(
        task_id="bundle_complete", trigger_rule="none_failed", dag=dag,
    )
    [write_instrument_hk, run_nuclearizer] >> bundle_complete

    if Variable.get("backend_generate_auxiliary", default_var="false").strip().lower() != "true":
        return

    write_background = ExternalPythonOperator(
        task_id="write_background",
        python=sdc_python_path,
        python_callable=run_auxiliary_writer,
        expect_airflow=False,
        op_kwargs={
            "function_name": "generate_bkg",
            "kwargs": bundle_inputs,
            "pipeline_root": pipeline_source_dir,
            "environment": sdc_environment,
        },
        trigger_rule="none_failed",
        dag=dag,
    )

    write_joblog = PythonOperator(
        task_id="write_joblog",
        python_callable=render_joblog,
        op_kwargs=bundle_inputs,
        trigger_rule="all_done",
        dag=dag,
    )

    write_catalog = ExternalPythonOperator(
        task_id="write_catalog",
        python=sdc_python_path,
        python_callable=run_auxiliary_writer,
        expect_airflow=False,
        op_kwargs={
            "function_name": "generate_catfile",
            "kwargs": bundle_inputs,
            "pipeline_root": pipeline_source_dir,
            "environment": sdc_environment,
        },
        trigger_rule="none_failed",
        dag=dag,
    )

    run_nuclearizer >> write_background
    [run_nuclearizer, write_background, write_instrument_hk] >> write_joblog
    [run_nuclearizer, write_background, write_instrument_hk, write_joblog] >> write_catalog
    write_catalog >> bundle_complete


#############################################################################
# Daily DAG
#############################################################################

with COSIDAG(
    dag_id="cosidag_backend_daily",
    start_date=datetime(2025, 1, 1),
    schedule_interval=None,
    catchup=False,
    monitoring_folders=[os.getenv("COSI_OBS_DIR", os.getenv("COSI_DATA_DIR", "/srv/cosi-sdc/data") + "/l0/obs")],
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
    build_custom=build_custom,
    tags=["cosidag", "backend", "nuclearizer", "ged"],
) as dag:
    pass
