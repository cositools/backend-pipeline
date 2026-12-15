#############################################################################
# File    : test_image_basic.py
# Author  : WingYeung Ma
# Version : 2026-11-26 - Initial version.
# Notes   : Tests that the cosidag_hello script fails when nuclearizer
#           or its shared libraries fail.
#############################################################################

import ast
import os
from pathlib import Path
import subprocess

import pytest

DAG_PATH = Path(__file__).resolve().parents[1] / "src/dags/cosidag_hello.py"


@pytest.mark.parametrize("nuclearizer_exit,ldd_exit,missing_library,expected_exit", [
    (0, 0, False, 0),
    (1, 0, False, 1),
    (139, 0, False, 139),
    (0, 1, False, 1),
    (0, 0, True, 1),
])


def test_image_binary_and_library_failures(
    tmp_path, nuclearizer_exit, ldd_exit, missing_library, expected_exit,
):
    tree = ast.parse(DAG_PATH.read_text())
    script = next(ast.literal_eval(node.value) for node in tree.body
                  if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "HEALTH_CHECK_SCRIPT" for t in node.targets))
    hook = tmp_path / "megalib.sh"
    hook.write_text("export ROOTSYS=/fake/root\nexport MEGALIB=/fake/megalib\n")
    script = script.replace("/etc/profile.d/megalib.sh", str(hook))
    nuclearizer = tmp_path / "nuclearizer"
    nuclearizer.write_text(f"#!/bin/bash\nfor i in {{1..5000}}; do echo help; done\nexit {nuclearizer_exit}\n")
    nuclearizer.chmod(0o755)
    ldd = tmp_path / "ldd"
    report = "libROOT.so => not found" if missing_library else "libROOT.so => /fake/libROOT.so"
    ldd.write_text(f"#!/bin/bash\necho '{report}'\nexit {ldd_exit}\n")
    ldd.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    result = subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True, text=True)

    assert result.returncode == expected_exit, result.stdout + result.stderr
    assert ("All checks PASSED" in result.stdout) == (expected_exit == 0)
