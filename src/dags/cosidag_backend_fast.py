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
from airflow.providers.docker.operators.docker import DockerOperator
from cosidag import COSIDAG
from docker.types import Mount
from pipeline.burst_alert import check_sibling_files, prepare_burst_window
from pipeline.aux_products import render_joblog, run_auxiliary_writer
from pipeline.nuclearizer_run import prepare_nuclearizer_run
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

    nuclearizer_templates_dir = f"{container_data_dir}/config/backend/template"

    saa_intervals_path = os.getenv(
        "COSI_SAA_INTERVALS_FILE",
        f"{container_data_dir}/config/backend/inputs/cosi_view_intervals.csv",
    )

    trigger_products_dir = os.getenv(
        "COSI_TRIGGER_PRODUCT_ROOT", f"{container_data_dir}/products/trigger",
    )

    generated_configs_dir = f"{container_data_dir}/config/backend/generated"

    task_options = {
        "priority_weight": 100,
        "retries": 3,
        "retry_delay": timedelta(minutes=2),
    }

    trigger_l0_path = "{{ ti.xcom_pull(task_ids='resolve_inputs', key='trigger_file') }}"
    events_l0_path = "{{ ti.xcom_pull(task_ids='check_sibling_files', key='events_file') }}"
    attitude_l0_path = "{{ ti.xcom_pull(task_ids='check_sibling_files', key='attitude_file') }}"

    sdc_python_path = os.getenv("EXTERNAL_PYTHON_SDC", "/home/gamma/envs/sdc/bin/python")
    pipeline_source_dir = str(Path(__file__).resolve().parent.parent)
    sdc_environment = {
        "COSI_SDC_ROOT": os.getenv("COSI_SDC_ROOT", ""),
        "COSI_SDC_TOOLS_DIR": os.getenv("COSI_SDC_TOOLS_DIR", ""),
        "COSI_FD_EPHEMERIS_FILE": os.getenv("COSI_FD_EPHEMERIS_FILE", ""),
        "COSI_ATT_L0_FILE": os.getenv("COSI_ATT_L0_FILE", ""),
    }

    sibling_files = PythonSensor(
        task_id="check_sibling_files",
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
                "livetime_file": "{{ ti.xcom_pull(task_ids='check_sibling_files', key='livetime_file') }}",
                "attitude_file": attitude_l0_path,
                "events_file": events_l0_path,
                "acs_file": "{{ ti.xcom_pull(task_ids='check_sibling_files', key='acs_file') }}",
            },
        },
        dag=dag,
        **task_options,
    )

    attitude = ExternalPythonOperator(
        task_id="att_generate",
        python=sdc_python_path,
        python_callable=run_auxiliary_writer,
        expect_airflow=False,
        op_kwargs={
            "function_name": "generate_attitude",
            "kwargs": {
                "reference_l0_path": trigger_l0_path,
                "attitude_l0_path": attitude_l0_path,
                "output_root": trigger_products_dir,
                "trigger_time_unix": "{{ ti.xcom_pull(task_ids='prepare_burst_window')['trigger_time'] }}",
            },
            "pipeline_root": pipeline_source_dir,
            "environment": sdc_environment,
        },
        dag=dag,
        **task_options,
    )

    prepare_run = PythonOperator(
        task_id="prepare_nuclearizer_run",
        python_callable=prepare_nuclearizer_run,
        op_kwargs={
            "l0_file": events_l0_path,
            "trigger_l0_path": trigger_l0_path,
            "template_config": nuclearizer_templates_dir,
            "saa_file": saa_intervals_path,
            "output_root": trigger_products_dir,
            "generated_config_root": generated_configs_dir,
        },
        dag=dag,
        **task_options,
    )

    nuclearizer = DockerOperator(
        task_id="nuclearizer_l0_to_l2",
        image=container_image,
        api_version="auto",
        auto_remove="success",
        mount_tmp_dir=False,
        mounts=[
            Mount(source=host_data_dir, target=container_data_dir, type="bind"),
            Mount(source=host_workspace_dir, target=host_workspace_dir, type="bind", read_only=True),
        ],
        command=["-c", "{{ ti.xcom_pull(task_ids='prepare_nuclearizer_run') }}", "-a"],
        network_mode="bridge",
        do_xcom_push=False,
        dag=dag,
        **task_options,
    )

    localization = create_ged_localization_tasks(
        dag,
        nuclearizer,
        upstream_tasks=[burst_window, attitude],
        burst_inputs_template=(
            "{{ {'window': ti.xcom_pull(task_ids='prepare_burst_window'),"
            " 'attitude_file': ti.xcom_pull(task_ids='att_generate')} | tojson }}"
        ),
        station_settings_path=os.getenv("COSI_TRANSIENT_GED_INPUTS", ""),
    )

    joblog = PythonOperator(
        task_id="joblog_render",
        python_callable=render_joblog,
        op_kwargs={"l0_file": trigger_l0_path, "output_root": trigger_products_dir},
        trigger_rule="all_done",
        dag=dag,
        **task_options,
    )

    catalog = ExternalPythonOperator(
        task_id="catfile_generate",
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
    monitoring_folders=[os.getenv("COSI_TRANSIENT_DIR", "/srv/cosi-sdc/data/l0/transient")],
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
