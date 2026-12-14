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
from airflow.providers.docker.operators.docker import DockerOperator
from cosidag import COSIDAG
from docker.types import Mount

from pipeline.aux_products import render_joblog, run_auxiliary_writer
from pipeline.nuclearizer_run import prepare_nuclearizer_run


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

    nuclearizer_templates_dir = f"{container_data_dir}/config/backend/template"
    saa_intervals_path = os.getenv(
        "COSI_SAA_INTERVALS_FILE",
        f"{container_data_dir}/config/backend/inputs/cosi_view_intervals.csv",
    )
    products_dir = os.getenv(
        "COSI_BACKEND_PRODUCT_ROOT",
        f"{container_data_dir}/products/ged",
    )
    generated_configs_dir = f"{container_data_dir}/config/backend/generated"

    science_l0_path = "{{ ti.xcom_pull(task_ids='resolve_inputs', key='l0_file') }}"

    prepare_nuclearizer_config = PythonOperator(
        task_id="prepare_nuclearizer_run",
        python_callable=prepare_nuclearizer_run,
        op_kwargs={
            "l0_file": science_l0_path,
            "template_config": nuclearizer_templates_dir,
            "saa_file": saa_intervals_path,
            "output_root": products_dir,
            "generated_config_root": generated_configs_dir,
        },
        dag=dag,
    )

    run_nuclearizer = DockerOperator(
        task_id="nuclearizer_l0_to_l2",
        image=container_image,
        api_version="auto",
        auto_remove="success",
        mount_tmp_dir=False,
        mounts=[
            Mount(source=host_data_dir, target=container_data_dir, type="bind"),
            Mount(
                source=host_workspace_dir,
                target=host_workspace_dir,
                type="bind",
                read_only=True,
            ),
        ],
        command=["-c", "{{ ti.xcom_pull(task_ids='prepare_nuclearizer_run') }}", "-a"],
        network_mode="bridge",
        do_xcom_push=False,
        dag=dag,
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

    instr_hk_generate = ExternalPythonOperator(
        task_id="instr_hk_generate",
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
    [instr_hk_generate, run_nuclearizer] >> bundle_complete

    if Variable.get("backend_generate_auxiliary", default_var="false").strip().lower() != "true":
        return

    bkg_generate = ExternalPythonOperator(
        task_id="bkg_generate",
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

    joblog_render = PythonOperator(
        task_id="joblog_render",
        python_callable=render_joblog,
        op_kwargs=bundle_inputs,
        trigger_rule="all_done",
        dag=dag,
    )

    catfile_generate = ExternalPythonOperator(
        task_id="catfile_generate",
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

    run_nuclearizer >> bkg_generate
    [run_nuclearizer, bkg_generate, instr_hk_generate] >> joblog_render
    [run_nuclearizer, bkg_generate, instr_hk_generate, joblog_render] >> catfile_generate
    catfile_generate >> bundle_complete


#############################################################################
# Daily DAG
#############################################################################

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
    build_custom=build_custom,
    tags=["cosidag", "backend", "nuclearizer", "ged"],
) as dag:
    pass
