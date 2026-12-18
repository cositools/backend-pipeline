#############################################################################
# File    : fastp_handoff.py
# Author  : WingYeung Ma
# Version : 2026-11-26 - Initial version.
# Notes   : Prepare the GeD inputs from our L2 and trigger FasTP's
#           cosidag_GeD_prepared.
#############################################################################

#############################################################################
# Imports
#############################################################################

import os
from pathlib import Path


#############################################################################
# GeD Input Preparation (runs in the cosipy env)
#############################################################################

def prepare_ged_inputs(
    nuclearizer_config_path,
    run_settings_json,
    station_settings_path,
    fastp_source_dir,
    dag_id,
    run_id,
    burst_inputs_json="null",
    pipeline_source_dir="",
):
    import hashlib
    import json
    from pathlib import Path
    import sys
    import tempfile
    import xml.etree.ElementTree as ElementTree

    import yaml

    settings = {}
    if station_settings_path:
        station_settings = yaml.safe_load(Path(station_settings_path).read_text())
        if not isinstance(station_settings, dict):
            raise ValueError(f"GeD settings file {station_settings_path} is not a mapping")
        settings.update(station_settings)

    burst_inputs = json.loads(burst_inputs_json or "null") or {}
    burst_window = burst_inputs.get("window") or {}
    for name in ("tstart", "tstop", "trigger_time"):
        if burst_window.get(name) is not None:
            settings[name] = float(burst_window[name])
    if burst_inputs.get("attitude_file"):
        settings["attitude_file"] = burst_inputs["attitude_file"]

    run_settings = json.loads(run_settings_json or "null")
    if run_settings:
        settings.update(run_settings)

    required_settings = ("tstart", "tstop", "attitude_file", "response_file", "background_file")
    missing_settings = [name for name in required_settings if name not in settings]
    if missing_settings:
        raise ValueError(f"GeD handoff settings are missing {missing_settings}")

    tree = ElementTree.parse(nuclearizer_config_path)
    l2_path = tree.findtext("./ModuleOptions/XmlTagSaverMeasurementsFITSL2/FileName")
    if not l2_path:
        raise ValueError("Generated Nuclearizer configuration has no L2 output path")
    l2_path = Path(l2_path)
    if not l2_path.is_absolute():
        l2_path = Path(nuclearizer_config_path).resolve().parent / l2_path

    sys.path.insert(0, fastp_source_dir)
    if pipeline_source_dir:
        sys.path.insert(0, pipeline_source_dir)
    from pipeline.nuclearizer_l2_to_cosipy_event import convert_l2_to_events
    from pipeline.ged_preparation import prepare_ged
    from ged_functions import validate_prepared_inputs

    work_dir = l2_path.parent.parent
    if l2_path.parent.name == "current":
        work_dir = work_dir / "work"

    parent_run = f"{dag_id}/{run_id}"
    localization_run_id = "backend__" + hashlib.sha256(parent_run.encode()).hexdigest()
    prepared_inputs_dir = work_dir / "fast_ged" / localization_run_id

    # Convert the L2 to cosipy events in a new folder
    prepared_inputs_dir.mkdir(parents=True, exist_ok=True)
    events_dir = Path(tempfile.mkdtemp(prefix="events_", dir=prepared_inputs_dir))
    events_path = convert_l2_to_events(l2_path, events_dir / "events_all.fits")
    prepared_config_path = prepare_ged(events_path, prepared_inputs_dir, settings)
    validate_prepared_inputs(prepared_config_path)
    return {"config_path": str(prepared_config_path), "run_id": localization_run_id}


#############################################################################
# FasTP Handoff Tasks
#############################################################################

def create_ged_localization_tasks(
    dag,
    nuclearizer_task,
    upstream_tasks=(),
    burst_inputs_template=None,
    station_settings_path=None,
):
    from airflow.operators.python import ExternalPythonOperator
    from airflow.operators.trigger_dagrun import TriggerDagRunOperator

    prepare_inputs_task = ExternalPythonOperator(
        task_id="prepare_ged_inputs",
        python_callable=prepare_ged_inputs,
        python=os.getenv("EXTERNAL_PYTHON_COSIPY", "/home/gamma/envs/cosipy/bin/python"),
        expect_airflow=False,
        op_kwargs={
            "nuclearizer_config_path": "{{ ti.xcom_pull(task_ids='prepare_nuclearizer_run') }}",
            "run_settings_json": "{{ dag_run.conf.get('ged') | tojson }}",
            "station_settings_path": station_settings_path or "",
            "fastp_source_dir": os.getenv(
                "FAST_GRB_LIB_DIR",
                "/home/gamma/airflow/pipeline/fast-transient-analysis-pipeline.cfmodule/fast_transient_pipeline",
            ),
            "dag_id": "{{ dag.dag_id }}",
            "run_id": "{{ run_id }}",
            "burst_inputs_json": burst_inputs_template or "null",
            # backend-pipeline src, for GeD preparation and the L2 converter
            "pipeline_source_dir": str(Path(__file__).resolve().parent.parent),
        },
        trigger_rule="none_failed_min_one_success" if upstream_tasks else "all_success",
        dag=dag,
    )
    trigger_localization_task = TriggerDagRunOperator(
        task_id="trigger_fast_transient_analysis",
        trigger_dag_id="cosidag_GeD_prepared",
        trigger_run_id="{{ ti.xcom_pull(task_ids='prepare_ged_inputs')['run_id'] }}",
        conf={"config_path": "{{ ti.xcom_pull(task_ids='prepare_ged_inputs')['config_path'] }}"},
        wait_for_completion=False,
        reset_dag_run=False,
        skip_when_already_exists=True,
        dag=dag,
    )
    nuclearizer_task >> prepare_inputs_task
    for task in upstream_tasks:
        task >> prepare_inputs_task
    prepare_inputs_task >> trigger_localization_task
    return trigger_localization_task
