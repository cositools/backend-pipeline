#############################################################################
# File    : cosidag_backend_fast.py
# Author  : WingYeung Ma
# Version : 2026-11-18 - Initial version.
# Notes   : Burst alert from TDRSS (0x0DA-0x0DE) -> burst window, attitude,
#           Nuclearizer L2, FasTP GeD handoff, joblog and catalog.
#############################################################################

#############################################################################
# Imports
#############################################################################

from datetime import datetime, timedelta
from pathlib import Path
import os
import sys

sys.path.append("/home/gamma/airflow/modules")
sys.path.append(str(Path(__file__).resolve().parent.parent))

from airflow.models import Variable
from airflow.sensors.python import PythonSensor
from airflow.operators.python import ExternalPythonOperator, PythonOperator
from cosidag import COSIDAG
from pipeline.burst_alert import check_sibling_files, prepare_burst_window
from pipeline.aux_products import render_joblog, run_auxiliary_writer
from pipeline.backend_image_task import backend_image_task
from pipeline.nuclearizer_run import nuclearizer_command, prepare_nuclearizer_run_from_config
from pipeline.fastp_handoff import create_ged_localization_tasks


#############################################################################
# Burst Task Builder
#############################################################################

def build_custom(dag):
    container_image = Variable.get(
        "backend_pipeline_image",
        default_var=os.getenv("BACKEND_PIPELINE_IMAGE", "backend-pipeline:latest"),
    )

    host_workspace_dir = os.getenv("COSI_WORKSPACE", os.path.expanduser("~/SSL/COSI"))
    container_data_dir = os.getenv("COSI_DATA_DIR", "/srv/cosi-sdc/data")
    host_data_dir = os.getenv("COSI_HOST_DATA_ROOT", f"{host_workspace_dir}/COSI-SDC/data")

    # Get Nuclearizer Config
    nuclearizer_config = Variable.get(
        "nuclearizer_config",
        default_var=str(Path(__file__).resolve().parents[2] / "config" / "nuclearizer.yaml"),
    )

    # Get Attitude Config (FD ephemeris and DUREVT files)
    attitude_config = Variable.get(
        "attitude_config",
        default_var=str(Path(__file__).resolve().parents[2] / "config" / "attitude.yaml"),
    )
    nuclearizer_staging_dir = f"{container_data_dir}/config/nuclearizer"

    trigger_products_dir = os.getenv(
        "COSI_TRIGGER_PRODUCT_ROOT", f"{container_data_dir}/trigger",
    )

    generated_configs_dir = f"{container_data_dir}/config/backend/generated"

    task_options = {
        "priority_weight": 100,
        "retries": 3,
        "retry_delay": timedelta(minutes=2),
    }

    trigger_l0_path = "{{ ti.xcom_pull(task_ids='resolve_inputs', key='trigger_file') }}"
    events_l0_path = "{{ ti.xcom_pull(task_ids='wait_for_alert_files', key='events_file') }}"
    attitude_l0_path = "{{ ti.xcom_pull(task_ids='wait_for_alert_files', key='attitude_file') }}"

    sdc_python_path = os.getenv("EXTERNAL_PYTHON_SDC", "/home/gamma/envs/sdc/bin/python")
    pipeline_source_dir = str(Path(__file__).resolve().parent.parent)
    sdc_environment = {
        "COSI_SDC_TOOLS_DIR": os.getenv("COSI_SDC_TOOLS_DIR", ""),
    }

    sibling_files = PythonSensor(
        task_id="wait_for_alert_files",
        python_callable=check_sibling_files,
        op_kwargs={"trigger_l0_path": trigger_l0_path},
        poke_interval=5,
        timeout=600,
        mode="reschedule",
        dag=dag,
        **task_options,
    )

    burst_window = PythonOperator(
        task_id="prepare_burst_window",
        python_callable=prepare_burst_window,
        op_kwargs={
            "output_root": trigger_products_dir,
            "alert_files": {
                "trigger_file": trigger_l0_path,
                "livetime_file": "{{ ti.xcom_pull(task_ids='wait_for_alert_files', key='livetime_file') }}",
                "attitude_file": attitude_l0_path,
                "events_file": events_l0_path,
                "acs_file": "{{ ti.xcom_pull(task_ids='wait_for_alert_files', key='acs_file') }}",
            },
        },
        dag=dag,
        **task_options,
    )

    attitude = ExternalPythonOperator(
        task_id="write_attitude",
        python=sdc_python_path,
        python_callable=run_auxiliary_writer,
        expect_airflow=False,
        op_kwargs={
            "function_name": "generate_attitude",
            "kwargs": {
                "reference_l0_path": trigger_l0_path,
                "attitude_l0_path": attitude_l0_path,
                "output_root": trigger_products_dir,
                "attitude_config": attitude_config,
            },
            "pipeline_root": pipeline_source_dir,
            "environment": sdc_environment,
        },
        dag=dag,
        **task_options,
    )

    prepare_run = PythonOperator(
        task_id="prepare_nuclearizer_run",
        python_callable=prepare_nuclearizer_run_from_config,
        op_kwargs={
            "l0_file": events_l0_path,
            "trigger_l0_path": trigger_l0_path,
            "nuclearizer_config": nuclearizer_config,
            "staging_root": nuclearizer_staging_dir,
            "output_root": trigger_products_dir,
            "generated_config_root": generated_configs_dir,
        },
        # Wait for write_attitude
        trigger_rule="all_done",
        dag=dag,
        **task_options,
    )

    nuclearizer = backend_image_task(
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
        **task_options,
    )

    localization = create_ged_localization_tasks(
        dag,
        nuclearizer,
        upstream_tasks=[burst_window, attitude],
        burst_inputs_template=(
            "{{ {'window': ti.xcom_pull(task_ids='prepare_burst_window'),"
            " 'attitude_file': ti.xcom_pull(task_ids='write_attitude')} | tojson }}"
        ),
        station_settings_path=os.getenv("COSI_TRANSIENT_GED_INPUTS", ""),
    )

    joblog = PythonOperator(
        task_id="write_joblog",
        python_callable=render_joblog,
        op_kwargs={"l0_file": trigger_l0_path, "output_root": trigger_products_dir},
        trigger_rule="all_done",
        dag=dag,
        **task_options,
    )

    catalog = ExternalPythonOperator(
        task_id="write_catalog",
        python=sdc_python_path,
        python_callable=run_auxiliary_writer,
        expect_airflow=False,
        op_kwargs={
            "function_name": "generate_catfile",
            "kwargs": {"l0_file": trigger_l0_path, "output_root": trigger_products_dir},
            "pipeline_root": pipeline_source_dir,
            "environment": sdc_environment,
        },
        trigger_rule="none_failed",
        dag=dag,
        **task_options,
    )

    sibling_files >> burst_window >> attitude
    burst_window >> prepare_run
    attitude >> prepare_run
    prepare_run >> nuclearizer
    [nuclearizer, attitude, localization] >> joblog
    [nuclearizer, attitude, joblog, localization] >> catalog


#############################################################################
# Burst DAG
#############################################################################

with COSIDAG(
    dag_id="cosidag_backend_fast",
    start_date=datetime(2025, 1, 1),
    schedule_interval=None,
    catchup=False,
    monitoring_folders=[os.getenv("COSI_TRANSIENT_DIR", os.getenv("COSI_DATA_DIR", "/srv/cosi-sdc/data") + "/l0/transient")],
    policy="file-driven",
    only_basename=r"regex:COSI_L0_transient_alert[1-9]\d*_\d{4}_\d{3}_apid0x0[Dd][Aa]_v\d{2}\.dat",
    file_patterns={
        "trigger_file": r"regex:COSI_L0_transient_alert[1-9]\d*_\d{4}_\d{3}_apid0x0[Dd][Aa]_v\d{2}\.dat",
    },
    select_policy="latest_mtime",
    input_timeout_seconds=600,
    idle_seconds=10,
    min_files=1,
    max_active_runs=2,
    max_active_tasks=4,
    auto_retrig=True,
    sensor_timeout_seconds=7 * 24 * 3600,
    build_custom=build_custom,
    tags=["cosidag", "transient", "tdrss", "fast"],
) as dag:
    pass
