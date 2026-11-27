#############################################################################
# File    : cosidag_backend_transient.py
# Author  : WingYeung Ma
# Version : 2026-11-25 - Initial version.
# Notes   : Full-pass 0x0E2 file from the MOC -> delta L0 (packets new since
#           the last version), Nuclearizer L2, Comprehensive handoff and burst HK.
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

from airflow.exceptions import AirflowSkipException
from airflow.models import Variable
from airflow.operators.empty import EmptyOperator
from airflow.operators.python import ExternalPythonOperator, PythonOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.providers.docker.operators.docker import DockerOperator
from cosidag import COSIDAG
from docker.types import Mount
from pipeline.nuclearizer_run import prepare_nuclearizer_run
from pipeline.full_pass import prepare_pass, write_comprehensive_handoff
from pipeline.aux_products import run_auxiliary_writer


#############################################################################
# Globals
#############################################################################

L0_INPUT_PATTERN = (
    r"COSI_L0_obs_\d{4}_\d{3}_apid0x0[Ee]2_v\d{2}\.dat"
)


#############################################################################
# Pass Delta Task
#############################################################################

def prepare_pass_delta(science_l0_path, pass_work_dir, products_dir, packet_gap_seconds):
    pass_summary = prepare_pass(
        science_l0_path,
        pass_work_dir,
        products_dir,
        max_gap_s=float(packet_gap_seconds),
    )
    print(f"[pass] {pass_summary['pass_id']}: {pass_summary['counts']}")
    if pass_summary["counts"]["changed"] or pass_summary["counts"]["dropped"]:
        print("[pass] WARNING: packets changed or dropped since the previous version")
    if pass_summary["delta_file"] is None:
        raise AirflowSkipException(f"{pass_summary['pass_id']} adds no new packets")
    return pass_summary


#############################################################################
# Full-Pass Task Builder
#############################################################################

def build_custom(dag):
    container_image = Variable.get(
        "backend_pipeline_image",
        default_var=os.getenv("BACKEND_PIPELINE_IMAGE", "backend-pipeline:latest"),
    )
    host_workspace_dir = os.path.normpath(
        os.getenv("COSI_WORKSPACE")
        or os.getenv("HOST_WORKSPACE_PATH")
        or "/Users/wing/SSL/COSI"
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
    products_dir = os.getenv("COSI_PASS_PRODUCT_ROOT", f"{container_data_dir}/products/pass")
    pass_work_dir = os.getenv("COSI_PASS_WORK_ROOT", f"{container_data_dir}/work/pass")
    generated_configs_dir = f"{container_data_dir}/config/backend/generated"
    packet_gap_seconds = os.getenv("COSI_PASS_MAX_GAP_S", "60")

    trigger_products_dir = os.getenv(
        "COSI_TRIGGER_PRODUCT_ROOT", f"{container_data_dir}/products/trigger",
    )
    sdc_python_path = os.getenv("EXTERNAL_PYTHON_SDC", "/home/gamma/envs/sdc/bin/python")
    pipeline_source_dir = str(Path(__file__).resolve().parent.parent)
    sdc_environment = {
        "COSI_SDC_ROOT": os.getenv("COSI_SDC_ROOT", ""),
        "COSI_SDC_TOOLS_DIR": os.getenv("COSI_SDC_TOOLS_DIR", ""),
        "COSI_HK_INPUT_DIR": os.getenv("COSI_HK_INPUT_DIR", ""),
        "COSI_HK_CTM_FILE": os.getenv("COSI_HK_CTM_FILE", ""),
        "COSI_HK_STRIP_MAP": os.getenv("COSI_HK_STRIP_MAP", ""),
    }

    science_l0_path = "{{ ti.xcom_pull(task_ids='resolve_inputs', key='l0_file') }}"
    delta_l0_path = "{{ ti.xcom_pull(task_ids='pass_delta')['delta_file'] }}"
    pass_run_dir = "{{ ti.xcom_pull(task_ids='pass_delta')['run_root'] }}"

    pass_delta = PythonOperator(
        task_id="pass_delta",
        python_callable=prepare_pass_delta,
        op_kwargs={
            "science_l0_path": science_l0_path,
            "pass_work_dir": pass_work_dir,
            "products_dir": products_dir,
            "packet_gap_seconds": packet_gap_seconds,
        },
        dag=dag,
    )

    prepare_nuclearizer_config = PythonOperator(
        task_id="prepare_nuclearizer_run",
        python_callable=prepare_nuclearizer_run,
        op_kwargs={
            "l0_file": delta_l0_path,
            "template_config": nuclearizer_templates_dir,
            "saa_file": saa_intervals_path,
            "output_root": products_dir,
            "generated_config_root": generated_configs_dir,
            "run_root": pass_run_dir,
        },
        dag=dag,
    )

    run_nuclearizer = DockerOperator(
        task_id="nuclearizer_pass_l0_to_l2",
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
    )

    write_handoff = PythonOperator(
        task_id="comprehensive_handoff",
        python_callable=write_comprehensive_handoff,
        op_kwargs={"run_root": pass_run_dir},
        dag=dag,
    )

    pass_complete = EmptyOperator(task_id="pass_complete", trigger_rule="none_failed", dag=dag)

    pass_delta >> prepare_nuclearizer_config >> run_nuclearizer >> write_handoff

    burst_hk = ExternalPythonOperator(
        task_id="burst_hk",
        python=sdc_python_path,
        python_callable=run_auxiliary_writer,
        expect_airflow=False,
        op_kwargs={
            "function_name": "generate_burst_hk",
            "kwargs": {"l0_file": science_l0_path, "trigger_root": trigger_products_dir},
            "pipeline_root": pipeline_source_dir,
            "environment": sdc_environment,
        },
        dag=dag,
    )
    burst_hk >> pass_complete

    if Variable.get("pass_trigger_comprehensive", default_var="false").strip().lower() == "true":
        trigger_comprehensive = TriggerDagRunOperator(
            task_id="trigger_comprehensive",
            trigger_dag_id=Variable.get("comprehensive_dag_id", default_var="Comprehensive_GeD_v6"),
            conf={"handoff_file": "{{ ti.xcom_pull(task_ids='comprehensive_handoff') }}"},
            wait_for_completion=False,
            dag=dag,
        )
        write_handoff >> trigger_comprehensive >> pass_complete
    else:
        write_handoff >> pass_complete


#############################################################################
# Full-Pass DAG
#############################################################################

with COSIDAG(
    dag_id="cosidag_backend_transient",
    start_date=datetime(2025, 1, 1),
    schedule_interval=None,
    catchup=False,
    monitoring_folders=[os.getenv("COSI_OBS_DIR", "/srv/cosi-sdc/data/l0/obs")],
    policy="file-driven",
    only_basename=f"regex:{L0_INPUT_PATTERN}",
    file_patterns={"l0_file": f"regex:{L0_INPUT_PATTERN}"},
    select_policy="first",
    idle_seconds=5,
    min_files=1,
    max_active_runs=1,
    max_active_tasks=1,
    auto_retrig=True,
    sensor_timeout_seconds=7 * 24 * 3600,
    build_custom=build_custom,
    tags=["cosidag", "backend", "pass", "comprehensive"],
) as dag:
    pass
