#!/usr/bin/env python3
"""Tests for time reporting (v1.31): tools/time_report.py plus
its wiring into dcc.py, render.py, preview_iso.py, and
tools/search.py result timing.

The point under test: every major tool reports how long it
took as one machine-readable stderr line (stdout unchanged),
a declared budget that was exceeded becomes a warning (not
an error, exit code unchanged), and search results carry
compile/total time, per-evaluation cost distribution, and a
planned-cost estimate.

Run: python3 tests/test_time_report.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "time_report", os.path.join(ROOT, "tools", "time_report.py"))
time_report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(time_report)

passed = 0


def check(cond, msg):
    global passed
    assert cond, msg
    passed += 1


def run(argv, env=None):
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run(argv, capture_output=True, text=True,
                          cwd=ROOT, env=full_env)


def parse_report(stderr):
    lines = [l for l in stderr.splitlines()
             if l.startswith("time-report ")]
    assert len(lines) == 1, f"time-report lines: {lines}"
    return json.loads(lines[0][len("time-report "):])


# --- unit: formatting ---
check(time_report.format_s(0.012) == "12ms", "ms format")
check(time_report.format_s(1.234) == "1.23s", "s format")
check(time_report.format_s(125.0) == "2m05.0s", "m format")
check(time_report.format_s(3780.0) == "1h03m", "h format")

# --- unit: warnings ---
check(time_report.warnings_for(5.0, 60.0) == [],
      "within budget: no warning")
w = time_report.warnings_for(120.0, 60.0, estimate_s=90.0)
check([x["kind"] for x in w]
      == ["estimate_exceeded", "budget_exceeded"],
      f"estimate + budget warnings {w}")
check(abs(w[1]["ratio"] - 2.0) < 1e-9, "budget ratio")
w = time_report.warnings_for(3600.0, None)
check(w and w[0]["kind"] == "long_operation",
      "no budget + long: long_operation notice")
check(time_report.warnings_for(5.0, None) == [],
      "no budget + short: silent")

# --- unit: budget extraction ---
budget, rest = time_report.extract_budget(
    ["scene", "--time-budget", "30", "--width", "400"])
check(budget == 30.0 and rest == ["scene", "--width", "400"],
      f"extract_budget {budget} {rest}")
for bad in (["--time-budget"], ["--time-budget", "x"],
            ["--time-budget", "-1"]):
    try:
        time_report.extract_budget(bad)
        check(False, f"extract_budget should reject {bad}")
    except ValueError:
        check(True, f"extract_budget rejects {bad}")

# --- dcc.py run: stderr report, stdout is scene output only ---
r = run([sys.executable, "dcc.py", "run", "examples/chair.scene",
         "--values-only", "--time-budget", "0.0001"])
check(r.returncode == 0,
      f"budget warning must not fail the run: {r.returncode}")
check("time-report" not in r.stdout, "stdout stays scene output")
rep = parse_report(r.stderr)
check(rep["tool"] == "dcc run" and rep["total_s"] > 0
      and set(rep["phases_s"]) == {"compile", "run"},
      f"dcc phases {rep}")
check(rep["warnings"]
      and rep["warnings"][0]["kind"] == "budget_exceeded",
      f"dcc budget warning {rep['warnings']}")

# env budget applies when no flag is given
r = run([sys.executable, "dcc.py", "build", "examples/chair.scene"],
        env={"DCC_TIME_BUDGET_S": "0.0001"})
rep = parse_report(r.stderr)
check(rep["budget_s"] == 0.0001 and rep["warnings"],
      f"env budget {rep}")

# --- render.py / preview_iso.py report lines ---
with tempfile.TemporaryDirectory() as tmp:
    out = os.path.join(tmp, "chair.png")
    r = run([sys.executable, "tools/render.py",
             "examples/chair.scene", "-o", out,
             "--width", "160", "--height", "120"])
    check(r.returncode == 0, f"render failed: {r.stderr}")
    rep = parse_report(r.stderr)
    check(rep["tool"] == "render"
          and set(rep["phases_s"])
          == {"scene_eval", "render", "write"},
          f"render phases {rep}")
    r = run([sys.executable, "tools/preview_iso.py",
             "examples/chair.scene", "-o", out, "--width", "400",
             "--time-budget", "0.0001"])
    check(r.returncode == 0, f"preview failed: {r.stderr}")
    rep = parse_report(r.stderr)
    check(rep["tool"] == "preview_iso" and rep["warnings"]
          and rep["warnings"][0]["kind"] == "budget_exceeded",
          f"preview report {rep}")

# --- search.py: timing object in the result JSON ---
search_spec = {
    "scene": "examples/search_room.scene",
    "params": {
        "chair_x": {"min": 1.5, "max": 2.0, "step": 0.25},
        "chair_z": {"min": 0.5, "max": 1.0, "step": 0.25},
        "chair_yaw": {"min": -2.356, "max": -2.356,
                      "step": 0.392699},
    },
    "constraints": [
        {"output": "pen_furniture", "op": "<=", "value": 0.0001},
        {"output": "pen_walls", "op": "<=", "value": 0.0001},
        {"output": "pen_entry", "op": "<=", "value": 0.0001},
        {"output": "clearance", "op": ">=", "value": 0.35},
        {"output": "floor_margin", "op": ">=", "value": 0.02},
    ],
    "objective": {"terms": [{"output": "dist_desired"},
                            {"output": "yaw_err",
                             "weight": 0.3}]},
    "time_budget_s": 0.0001,
}
with tempfile.TemporaryDirectory() as tmp:
    spec_path = os.path.join(tmp, "spec.json")
    with open(spec_path, "w") as f:
        json.dump(search_spec, f)
    r = run([sys.executable, "tools/search.py", spec_path])
    check(r.returncode == 0, f"search failed: {r.stdout}{r.stderr}")
    result = json.loads(r.stdout)
    t = result["timing"]
    check(t["total_s"] >= t["compile_s"] > 0
          and t["search_s"] > 0, f"search timing split {t}")
    check(t["planned_evaluations"] == 9
          and t["planned_is_max"] is False,
          f"grid planned evaluations {t}")
    check(t["estimate_s"] is not None and t["estimate_s"] > 0,
          f"planned-cost estimate {t}")
    check(t["eval_ms_median"] is not None
          and t["eval_ms_p95"] >= t["eval_ms_median"]
          and t["eval_ms_max"] >= t["eval_ms_p95"],
          f"eval cost distribution {t}")
    kinds = [w["kind"] for w in t["warnings"]]
    check("budget_exceeded" in kinds
          and "estimate_exceeded" in kinds,
          f"search budget warnings {kinds}")
    # legacy fields stay
    check(result["elapsed_s"] > 0
          and result["eval_ms_median"] is not None,
          "legacy elapsed/median fields remain")

# bad time_budget_s is a spec error, not silently ignored
search_spec["time_budget_s"] = -1
with tempfile.TemporaryDirectory() as tmp:
    spec_path = os.path.join(tmp, "spec.json")
    with open(spec_path, "w") as f:
        json.dump(search_spec, f)
    r = run([sys.executable, "tools/search.py", spec_path])
    check(r.returncode == 2
          and json.loads(r.stdout)["status"] == "error",
          f"bad time_budget_s rejected: {r.stdout}")

print(f"test_time_report: {passed} checks passed")
