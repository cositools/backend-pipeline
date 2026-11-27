#############################################################################
# File    : cosidag_hello.py
# Author  : WingYeung Ma
# Version : 2026-11-26 - Initial version.
# Notes   : Manual health test of the backend-pipeline image: MEGAlib env,
#           nuclearizer binary and its shared libraries.
#############################################################################

#############################################################################
# Imports
#############################################################################

from datetime import datetime
import sys

sys.path.append("/home/gamma/airflow/modules")

from cosidag import COSIDAG
from airflow.providers.docker.operators.docker import DockerOperator
from airflow.models import Variable


#############################################################################
# Smoke Test Script
#############################################################################

HEALTH_CHECK_SCRIPT = r"""
set -e
echo "================================================="
echo "  backend-pipeline smoke test"
echo "================================================="

echo ""
echo "[1/5] Sourcing MEGAlib env hook..."
if [ ! -f /etc/profile.d/megalib.sh ]; then
    echo "  ✗ /etc/profile.d/megalib.sh NOT FOUND"
    exit 1
fi
source /etc/profile.d/megalib.sh
echo "  ✓ sourced /etc/profile.d/megalib.sh"

echo ""
echo "[2/5] Checking env vars..."
echo "  ROOTSYS  = ${ROOTSYS:-<unset>}"
echo "  MEGALIB  = ${MEGALIB:-<unset>}"
if [ -z "${ROOTSYS:-}" ] || [ -z "${MEGALIB:-}" ]; then
    echo "  ✗ One or both env vars unset"
    exit 1
fi
echo "  ✓ env vars set"

echo ""
echo "[3/5] Checking nuclearizer binary exists..."

NUCLEARIZER_BIN=$(command -v nuclearizer 2>/dev/null || true)
if [ -z "${NUCLEARIZER_BIN}" ] || [ ! -x "${NUCLEARIZER_BIN}" ]; then
    echo "  ✗ nuclearizer not found in PATH"
    echo "  PATH=${PATH}"
    echo "  Looking in MEGAlib's bin:"
    ls "${MEGALIB}/bin/" 2>&1 | head -20
    exit 1
fi
echo "  ✓ ${NUCLEARIZER_BIN}"

echo ""
echo "[4/5] Checking nuclearizer can load its shared libraries..."
library_report=$(ldd "${NUCLEARIZER_BIN}" 2>&1)
printf '%s\n' "$library_report" | head -5
if printf '%s\n' "$library_report" | grep -q "not found"; then
    echo "  ✗ Some shared library not found"
    printf '%s\n' "$library_report" | grep "not found"
    exit 1
fi
echo "  ✓ all shared libraries resolve"

echo ""
echo "[5/5] Running nuclearizer --help (should exit cleanly)..."
help_output=$("${NUCLEARIZER_BIN}" --help 2>&1) || {
    status=$?
    printf '%s\n' "$help_output"
    echo "  ✗ nuclearizer --help failed (exit ${status})"
    exit "$status"
}
printf '%s\n' "$help_output" | head -10
echo "  ✓ nuclearizer ran without crashing"

echo ""
echo "================================================="
echo "  All smoke checks PASSED"
echo "================================================="
"""


#############################################################################
# Smoke Test Task
#############################################################################

def build_custom(dag):
    # Single task: spawn backend-pipeline, run health checks, exit.
    container_image = Variable.get(
        "backend_pipeline_image", default_var="backend-pipeline:latest"
    )

    DockerOperator(
        task_id="image_smoke_test",
        image=container_image,
        api_version="auto",
        auto_remove="success",
        entrypoint="/bin/bash",
        command=["-c", HEALTH_CHECK_SCRIPT],
        network_mode="bridge",
        do_xcom_push=False,
        dag=dag,
    )


#############################################################################
# Smoke Test DAG
#############################################################################

with COSIDAG(
    dag_id="cosidag_hello",
    start_date=datetime(2025, 1, 1),
    schedule_interval=None,
    catchup=False,
    monitoring_folders=[],          # manual trigger only
    auto_retrig=False,
    build_custom=build_custom,
    tags=["cosidag", "backend-pipeline", "smoke-test"],
) as dag:
    pass
