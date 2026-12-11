#!/usr/bin/env python3
"""Tests for numeric search (v1.25): tools/search.py plus the
named-output / --values-only evaluation path it stands on.

Unit checks cover violation magnitudes, grid construction, and
named-output parsing. End-to-end checks run a coarse grid over
examples/search_room.scene (the baked pose must be feasible and
the search must land near it), an infeasible variant (clearance
demand no pose meets: status infeasible_in_grid, least-violation
candidate returned, exit 1 -- distinct from a tool error), and
--values-only suppression with summary counts intact.

Run: python3 tests/test_search.py
"""
import importlib.util
import json
import math
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "search_tool", os.path.join(ROOT, "tools", "search.py"))
search = importlib.util.module_from_spec(spec)
spec.loader.exec_module(search)

passed = 0


def check(cond, msg):
    global passed
    assert cond, msg
    passed += 1


# --- unit: violation magnitudes ---
check(search.violation("<=", 0.5, 0.0) == 0.5, "pen violation")
check(search.violation("<=", -1.0, 0.0) == 0.0, "separated ok")
check(math.isclose(search.violation(">=", 0.2, 0.35), 0.15),
      "clearance shortfall magnitude")
check(search.violation(">=", 0.5, 0.35) == 0.0, "clearance ok")
check(math.isclose(search.violation("==", 1.3, 1.0), 0.3),
      "equality violation")
check(search.violation("<=", float("nan"), 0.0) == math.inf,
      "NaN is never feasible")

# --- unit: grid values hit both endpoints exactly ---
vals = search.grid_values(-2.0, 2.0, 0.25)
check(len(vals) == 17 and vals[0] == -2.0 and vals[-1] == 2.0,
      f"grid endpoints {vals}")
vals = search.grid_values(-3.14159, 3.14159, 0.392699)
check(vals[-1] == 3.14159, "yaw grid endpoint exact")

# --- unit: named output parsing ---
out = search.parse_named_outputs(
    "instance leg 1 0 0 0\n"
    "output pen f32 -0.5\n"
    "output f32 1.5\n"
    "output count i32 3\n"
    "assert ok \"x\"\n")
check(out == {"pen": -0.5, "count": 3.0}, f"named parse {out}")
try:
    search.parse_named_outputs("output pen f32 1\noutput pen f32 2\n")
    check(False, "duplicate named output must error")
except ValueError:
    check(True, "duplicate named output errors")

# --- e2e: coarse search over the trial scene ---
with open(os.path.join(ROOT, "examples", "search_room.json")) as f:
    trial = json.load(f)
coarse = json.loads(json.dumps(trial))
for p in coarse["params"].values():
    p["step"] *= 2.0
coarse["refine"] = {"rounds": 2, "factor": 0.25}
result = search.run_search(
    coarse, os.path.join(ROOT, "examples", "search_room.scene"))
check(result["status"] == "feasible", f"coarse search {result}")
best = result["best"]
check(best["total_violation"] == 0.0, "best is feasible")
check(all(c["satisfied"] for c in best["constraints"]),
      "all constraints satisfied at best")
check(best["objective"] < 0.6,
      f"objective near baked optimum: {best['objective']}")
check(result["evaluations"] ==
      result["grid_evaluations"] + result["refine_evaluations"],
      "evaluation accounting")
check(result["feasible_count"] > 0, "feasible candidates exist")
check(result["feasible_count"] <= result["evaluations"],
      "feasible_count never exceeds evaluations (v1.27 dedupe)")

# determinism: same spec, same best (cache-warm build aside)
again = search.run_search(
    coarse, os.path.join(ROOT, "examples", "search_room.scene"))
check(again["best"]["params"] == best["params"],
      "search is deterministic")

# --- e2e: infeasible is distinguished from error ---
hard = json.loads(json.dumps(coarse))
for c in hard["constraints"]:
    if c["output"] == "clearance":
        c["value"] = 2.0
result = search.run_search(
    hard, os.path.join(ROOT, "examples", "search_room.scene"))
check(result["status"] == "infeasible_in_grid",
      f"infeasible status {result['status']}")
check(result["best"]["total_violation"] > 0.0,
      "least-violation candidate still returned")
check(result["feasible_count"] == 0, "no feasible candidates")
check("not a proof" in result["note"],
      "infeasible_in_grid is not nonexistence")

# --- e2e: --values-only suppresses shapes, keeps summary ---
exe = os.path.join(ROOT, "build", "search_room_search")
full = subprocess.run([exe, "--summary"], capture_output=True,
                      text=True)
vals_only = subprocess.run([exe, "--values-only", "--summary"],
                           capture_output=True, text=True)
check("instance " in full.stdout, "full output has instances")
check("instance " not in vals_only.stdout,
      "values-only suppresses instance lines")
check("output pen_furniture f32" in vals_only.stdout,
      "values-only keeps named outputs")
summary_full = [ln for ln in full.stdout.splitlines()
                if ln.startswith("summary ")]
summary_vals = [ln for ln in vals_only.stdout.splitlines()
                if ln.startswith("summary ")]
check(summary_full == summary_vals and summary_full,
      "summary counts unchanged under --values-only")
check(vals_only.returncode == 0, "baked pose asserts pass")

# --- unit: spec validation is strict (v1.27, experiment 14) ---
def spec_error(mutate):
    bad = json.loads(json.dumps(trial))
    mutate(bad)
    try:
        search.validate_spec(bad)
    except ValueError:
        return True
    return False


check(spec_error(lambda b: b.update(bogus=1)),
      "unknown top-level key rejected")
check(spec_error(lambda b: b["refine"].update(bogus=1)),
      "unknown refine key rejected")
check(spec_error(lambda b: b.update(objective={"terms": "x"})),
      "malformed objective.terms rejected, not traceback")
check(spec_error(lambda b: b["params"]["chair_x"].update(step=0)),
      "non-positive step rejected")
check(not spec_error(lambda b: None), "trial spec itself is valid")
help_run = subprocess.run(
    [sys.executable, os.path.join(ROOT, "tools", "search.py"),
     "--help"], capture_output=True, text=True)
check(help_run.returncode == 0 and "usage:" in help_run.stdout,
      "search.py --help prints usage")

print(f"search tests: {passed} passed")
