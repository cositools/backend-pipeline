#############################################################################
# File    : backend_image_task.py
# Author  : WingYeung Ma
# Version : 2026-12-14 - Initial version.
# Notes   : One Airflow task that runs a command in the backend-pipeline image,
#           with Docker or as a Kubernetes pod
#############################################################################

#############################################################################
# Imports
#############################################################################

import os

from airflow.models import Variable


#############################################################################
# Globals
#############################################################################

# Airflow Variable: "docker" or "kubernetes"
EXECUTION_VARIABLE = "backend_execution"


#############################################################################
# Backend Image Task
#############################################################################

def backend_image_task(dag, task_id, image, command, entrypoint=None, docker_mounts=None, shared_data_dir=None, **operator_options):
    execution = Variable.get(EXECUTION_VARIABLE, default_var="docker").strip().lower()

    if execution == "docker":
        from airflow.providers.docker.operators.docker import DockerOperator
        from docker.types import Mount

        mounts = [Mount(type="bind", **mount) for mount in docker_mounts or []]
        return DockerOperator(
            task_id=task_id,
            image=image,
            api_version="auto",
            auto_remove="success",
            mount_tmp_dir=False,
            mounts=mounts,
            entrypoint=entrypoint,
            command=command,
            network_mode="bridge",
            do_xcom_push=False,
            dag=dag,
            **operator_options,
        )

    if execution == "kubernetes":
        from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
        from kubernetes.client import models as k8s
        from pendulum.tz import UTC, set_local_timezone

        # pendulum 3.0.0 crashes on the unnamed local time zone in the COSIflow image
        # Temp fix until cosiflow fixed it TODO:remove when fixed
        set_local_timezone(UTC)

        # Run the pod as the same user and group as this Airflow task (cosi_pipeline on the cluster)
        security_context = k8s.V1PodSecurityContext(
            run_as_user=os.getuid(),
            run_as_group=os.getgid(),
            fs_group=os.getgid(),
        )

        volumes = []
        volume_mounts = []
        if shared_data_dir:
            volumes.append(k8s.V1Volume(
                name="shared",
                persistent_volume_claim=k8s.V1PersistentVolumeClaimVolumeSource(
                    claim_name=os.getenv("COSI_SHARED_PVC", "cosiflow-shared"),
                ),
            ))
            volume_mounts.append(k8s.V1VolumeMount(name="shared", mount_path=shared_data_dir, sub_path="data"))

        return KubernetesPodOperator(
            task_id=task_id,
            name=task_id.replace("_", "-"),
            namespace=os.getenv("AIRFLOW__KUBERNETES_EXECUTOR__NAMESPACE", "cosiflow"),
            image=image,
            image_pull_policy="IfNotPresent",
            cmds=[entrypoint] if entrypoint else None,
            arguments=command,
            security_context=security_context,
            volumes=volumes,
            volume_mounts=volume_mounts,
            in_cluster=True,
            get_logs=True,
            on_finish_action="delete_succeeded_pod",
            do_xcom_push=False,
            dag=dag,
            **operator_options,
        )

    raise ValueError(f"Airflow Variable {EXECUTION_VARIABLE} must be docker or kubernetes, not {execution}")
