#############################################################################
# File    : cosidag_backend.py
# Author  : WingYeung Ma
# Version : 2026-07-23 - Initial version.
# Notes   : Runs the file-driven Nuclearizer L0-to-L2 backend pipeline.
#############################################################################

#############################################################################
# Imports
#############################################################################

from datetime import datetime
from pathlib import Path
import os
import sys

sys.path.append("/home/gamma/airflow/modules")
sys.path.append(str(Path(__file__).resolve().parent.parent))

from airflow.models import Variable
from airflow.operators.python import PythonOperator
from airflow.providers.docker.operators.docker import DockerOperator
from cosidag import COSIDAG
from docker.types import Mount
from pipeline.backend_ops import prepare_nuclearizer_run


#############################################################################
# Globals
#############################################################################

# Daily observation runs only - transient alerts are handled by
# cosidag_fast_transient (see README, "DAG tiers")
L0_INPUT_PATTERN = (
    r"COSI_L0_obs_\d{4}_\d{3}_apid0x0[Ee]2_v\d{2}\.dat"
)


#############################################################################
# Backend Task Builder
#############################################################################

def build_custom(dag):
    container_image = Variable.get(
        "backend_pipeline_image",
        default_var=os.getenv(
            "BACKEND_PIPELINE_IMAGE",
            "backend-pipeline:latest",
        ),
    )

    cosi_workspace = os.path.normpath(
        os.getenv("COSI_WORKSPACE")
        or os.getenv("HOST_WORKSPACE_PATH")
        or "/Users/wing/SSL/COSI"
    )
    container_data_root = os.getenv(
        "COSI_DATA_DIR",
        "/srv/cosi-sdc/data",
    )
    host_data_root = os.path.normpath(
        os.getenv("COSI_HOST_DATA_ROOT")
        or os.getenv("HOST_DATA_PATH")
        or f"{cosi_workspace}/COSI-SDC/data"
    )
    template_config = os.getenv(
        "COSI_NUCLEARIZER_TEMPLATE",
        f"{container_data_root}/config/backend/configs/L0_to_L2.cfg",
    )
    saa_file = os.getenv(
        "COSI_SAA_INTERVALS_FILE",
        f"{container_data_root}/config/backend/inputs/cosi_view_intervals.csv",
    )
    output_root = os.getenv(
        "COSI_BACKEND_PRODUCT_ROOT",
        f"{container_data_root}/products/ged",
    )
    generated_config_root = os.getenv(
        "COSI_BACKEND_GENERATED_CONFIG_ROOT",
        f"{container_data_root}/work/backend/configs",
    )

    prepare_run = PythonOperator(
        task_id="prepare_nuclearizer_run",
        python_callable=prepare_nuclearizer_run,
        op_kwargs={
            "l0_file": (
                "{{ ti.xcom_pull("
                "task_ids='resolve_inputs', key='l0_file') }}"
            ),
            "template_config": template_config,
            "saa_file": saa_file,
            "output_root": output_root,
            "generated_config_root": generated_config_root,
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
            Mount(
                source=host_data_root,
                target=container_data_root,
                type="bind",
            ),
            Mount(
                source=cosi_workspace,
                target=cosi_workspace,
                type="bind",
                read_only=True,
            ),
        ],
        command=[
            "-c",
            "{{ ti.xcom_pull(task_ids='prepare_nuclearizer_run') }}",
            "-a",
        ],
        network_mode="bridge",
        do_xcom_push=False,
        dag=dag,
    )

    prepare_run >> run_nuclearizer

    ### Start with L0-to-L2 only; enable auxiliary tasks through Airflow Variables.
    if Variable.get("backend_generate_auxiliary", default_var="false").strip().lower() != "true":
        return

    from pipeline.aux_ops import (
        generate_attitude,
        generate_bkg,
        generate_catfile,
        generate_instr_hk,
        render_joblog,
    )

    l0_file_template = (
        "{{ ti.xcom_pull(task_ids='resolve_inputs', key='l0_file') }}"
    )

    att_generate = PythonOperator(
        task_id="att_generate",
        python_callable=generate_attitude,
        op_kwargs={
            "l0_file": l0_file_template,
            "output_root": output_root,
        },
        dag=dag,
    )

    bkg_generate = PythonOperator(
        task_id="bkg_generate",
        python_callable=generate_bkg,
        op_kwargs={
            "l0_file": l0_file_template,
            "output_root": output_root,
        },
        trigger_rule="none_failed",
        dag=dag,
    )

    instr_hk_generate = PythonOperator(
        task_id="instr_hk_generate",
        python_callable=generate_instr_hk,
        op_kwargs={
            "l0_file": l0_file_template,
            "output_root": output_root,
        },
        dag=dag,
    )

    joblog_render = PythonOperator(
        task_id="joblog_render",
        python_callable=render_joblog,
        op_kwargs={
            "l0_file": l0_file_template,
            "output_root": output_root,
        },
        trigger_rule="all_done",
        dag=dag,
    )

    # Catalog runs last
    catfile_generate = PythonOperator(
        task_id="catfile_generate",
        python_callable=generate_catfile,
        op_kwargs={
            "l0_file": l0_file_template,
            "output_root": output_root,
        },
        trigger_rule="none_failed",
        dag=dag,
    )

    run_nuclearizer >> bkg_generate
    [run_nuclearizer, att_generate, bkg_generate, instr_hk_generate] >> joblog_render
    [run_nuclearizer, att_generate, bkg_generate, instr_hk_generate,
     joblog_render] >> catfile_generate


#############################################################################
# Backend DAG
#############################################################################

with COSIDAG(
    dag_id="cosidag_backend",
    start_date=datetime(2025, 1, 1),
    schedule_interval=None,
    catchup=False,
    monitoring_folders=[
        os.getenv(
            "COSI_OBS_DIR",
            "/srv/cosi-sdc/data/l0/obs",
        ),
    ],
    policy="file-driven",
    only_basename=f"regex:{L0_INPUT_PATTERN}",
    file_patterns={
        "l0_file": f"regex:{L0_INPUT_PATTERN}",
    },
    select_policy="latest_mtime",
    idle_seconds=5,
    min_files=1,
    max_active_runs=1,
    max_active_tasks=1,
    concurrency=1,
    auto_retrig=False,
    build_custom=build_custom,
    tags=["cosidag", "backend", "nuclearizer", "ged"],
) as dag:
    pass
