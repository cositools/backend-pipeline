### Load SSL's external SDC readers in Airflow's Python 3.9 environment.

import __future__
import importlib
import importlib.util
import sys
from pathlib import Path


def load(name):
    if sys.version_info >= (3, 10):
        return importlib.import_module(name)

    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.find_spec(name)
    if spec is None or spec.origin is None:
        raise ModuleNotFoundError(name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        source = Path(spec.origin).read_bytes()
        code = compile(source, spec.origin, "exec", flags=__future__.annotations.compiler_flag)
        exec(code, module.__dict__)
    except Exception:
        sys.modules.pop(name, None)
        raise
    return module
