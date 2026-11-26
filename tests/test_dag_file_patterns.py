
import ast
import re
from pathlib import Path

DAGS = Path(__file__).resolve().parents[1] / "src" / "dags"


def module_strings(name):
    tree = ast.parse((DAGS / name).read_text())
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                values[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return values, tree


def cosidag_kwargs(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "COSIDAG":
            return {k.arg: k.value for k in node.keywords}
    raise AssertionError("no COSIDAG(...) call")


def test_backend_claims_only_primary_science():
    values, tree = module_strings("cosidag_backend_daily.py")
    kw = cosidag_kwargs(tree)
    assert ast.unparse(kw["only_basename"]) == "f'regex:{L0_INPUT_PATTERN}'"
    pattern = values["L0_INPUT_PATTERN"]
    assert re.fullmatch(pattern, "COSI_L0_obs_2027_250_apid0x0E2_v04.dat")
    for other in ("COSI_L0_obs_2026_239_apid0x0C9_v01.dat", "COSI_L0_obs_2026_238_apid0x133_v01.dat",
                  "COSI_L0_obs_2026_300_apid0x0E3_v01.dat", "COSI_L0_obs_2027_250_apid0x0E2_v04.dat.part"):
        assert not re.fullmatch(pattern, other), other
    assert ast.literal_eval(kw["auto_retrig"]) is True


def test_fast_claims_one_file_per_alert_and_waits_for_the_whole_set():
    _, tree = module_strings("cosidag_backend_fast.py")
    kw = cosidag_kwargs(tree)
    claim_pattern = ast.literal_eval(kw["only_basename"]).removeprefix("regex:")
    patterns = ast.literal_eval(kw["file_patterns"])
    name = "COSI_L0_transient_alert5_2027_250_apid0x0{}_v01.dat"
 
    assert re.fullmatch(claim_pattern, name.format("DA"))
    for apid in ("DB", "DC", "DD", "DE"):
        assert not re.fullmatch(claim_pattern, name.format(apid))
 
    expected = {
        "trigger_file": "DA",
        "livetime_file": "DB",
        "attitude_file": "DC",
        "events_file": "DD",
        "acs_file": "DE",
    }
    assert patterns.keys() == expected.keys()
    for key, apid in expected.items():
        pattern = patterns[key].removeprefix("regex:")
        assert re.fullmatch(pattern, name.format(apid)), key
        assert re.fullmatch(pattern, name.format(apid.lower())), key
        for other in expected.values():
            if other != apid:
                assert not re.fullmatch(pattern, name.format(other)), key
        assert not re.fullmatch(pattern, name.format("DF")), key
        assert not re.fullmatch(pattern, name.format(apid) + ".part"), key

    assert ast.literal_eval(kw["input_timeout_seconds"]) == 600
    assert ast.literal_eval(kw["auto_retrig"]) is True


def test_pass_claims_every_primary_science_version_in_name_order():
    values, tree = module_strings("cosidag_backend_transient.py")
    kw = cosidag_kwargs(tree)
    pattern = values["L0_INPUT_PATTERN"]
    for version in ("v01", "v02", "v17"):
        assert re.fullmatch(pattern, f"COSI_L0_obs_2026_300_apid0x0E2_{version}.dat")
    for other in ("COSI_L0_obs_2026_300_apid0x0EC_v02.dat",
                  "COSI_L0_transient_alert1_2026_300_apid0x0DD_v01.dat",
                  "COSI_L0_obs_2026_300_apid0x0E2_v02.dat.part"):
        assert not re.fullmatch(pattern, other), other
    assert ast.literal_eval(kw["select_policy"]) == "first"
    assert ast.literal_eval(kw["auto_retrig"]) is True
