#############################################################################
# File    : test_burst_hk.py
# Author  : WingYeung Ma
# Version : 2026-11-26 - Initial version.
# Notes   : Burst HK succeeds only when all requested windows and products
#           are complete.
#############################################################################

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pipeline import aux_products  # noqa: E402

icd_hk = pytest.importorskip("auxiliary.src.instr_hk.icd_hk")


def burst(root, trigger, tstart, tstop, done=False):
    folder = root / f"20{trigger[:2]}_{trigger[2:4]}" / trigger / "work"
    folder.mkdir(parents=True)
    (folder / "alert_window.json").write_text(json.dumps(
        {"trigger_id": trigger, "hk_tstart": tstart, "hk_tstop": tstop}))
    if done:
        (folder / aux_products.BURST_HK_REPORT).write_text("{}")
    return folder   


@pytest.fixture
def setup(tmp_path, monkeypatch):
    ctm, smap, hk = tmp_path / "ctm.xlsx", tmp_path / "map.csv", tmp_path / "obs"
    ctm.write_text(""); smap.write_text(""); hk.mkdir()
    (hk / "COSI_L0_obs_2026_301_apid0x0C6_v02.dat").write_bytes(b"")
    calls = {}

    def fake_cut(inputs, ctm_file, strip_map, windows, kinds, require_coverage):
        calls.update(windows=windows, kinds=kinds, require_coverage=require_coverage)

        return {t: ({"pending": "not yet"} if w[1] > 2000 else
                    {f"cs{t}{k}_hk.fits": str(w[2] / f"cs{t}{k}_hk.fits") for k in kinds})
                for t, w in windows.items()}

    monkeypatch.setattr(icd_hk, "generate_window_sets", fake_cut)
    l0_file = hk / "COSI_L0_obs_2026_301_apid0x0E2_v02.dat"   # day 301 = 2026-10-28
    kwargs = dict(input_dir=hk, ctm_file=ctm, strip_map=smap)
    return tmp_path / "trigger", l0_file, kwargs, calls


def test_cuts_all_covered_bursts(setup):
    root, l0_file, kwargs, calls = setup
    covered = burst(root, "261028100", 1000, 1500)
    yesterday = burst(root, "261027999", 900, 1100)
    burst(root, "261028200", 1000, 1200, done=True)
    burst(root, "261025100", 1000, 1200)     

    message = aux_products.generate_burst_hk(l0_file, root, **kwargs)

    assert set(calls["windows"]) == {"261028100", "261027999"}
    assert calls["kinds"] == ("gct_gen", "gct_cryo", "acs_gen") and calls["require_coverage"] is True
    assert (covered / aux_products.BURST_HK_REPORT).exists() and (yesterday / aux_products.BURST_HK_REPORT).exists()
    report = json.loads((covered / aux_products.BURST_HK_REPORT).read_text())
    assert sorted(report["files"]) == ["cs261028100acs_gen_hk.fits", "cs261028100gct_cryo_hk.fits",
                                       "cs261028100gct_gen_hk.fits"]
    assert all("/current/" in path for path in report["files"].values())
    assert "261028100" in message and "261028900" not in message


def test_nothing_waiting_succeeds(setup):
    root, l0_file, kwargs, _ = setup
    burst(root, "261028100", 1000, 1500, done=True)
    message = aux_products.generate_burst_hk(l0_file, root, **kwargs)
    assert "no burst" in message


def test_uncovered_burst_fails_without_completion_report(setup):
    root, l0_file, kwargs, calls = setup
    pending = burst(root, "261028900", 2500, 2600)
    with pytest.raises(RuntimeError, match="incomplete HK coverage"):
        aux_products.generate_burst_hk(l0_file, root, **kwargs)
    assert set(calls["windows"]) == {"261028900"}
    assert not (pending / aux_products.BURST_HK_REPORT).exists()


def test_one_uncovered_burst_fails_the_whole_task(setup):
    root, l0_file, kwargs, _ = setup
    covered = burst(root, "261028100", 1000, 1500)
    uncovered = burst(root, "261028900", 2500, 2600)
    with pytest.raises(RuntimeError, match="incomplete HK coverage.*261028900"):
        aux_products.generate_burst_hk(l0_file, root, **kwargs)
    assert not (covered / aux_products.BURST_HK_REPORT).exists()
    assert not (uncovered / aux_products.BURST_HK_REPORT).exists()


def test_missing_burst_product_fails_without_completion_report(setup, monkeypatch):
    root, l0_file, kwargs, _ = setup
    folder = burst(root, "261028100", 1000, 1500)
    monkeypatch.setattr(icd_hk, "generate_window_sets", lambda *args, **kw: {
        "261028100": {"cs261028100gct_gen_hk.fits": "skipped: no data"}
    })
    with pytest.raises(RuntimeError, match="was not written"):
        aux_products.generate_burst_hk(l0_file, root, **kwargs)
    assert not (folder / aux_products.BURST_HK_REPORT).exists()
