#!/usr/bin/env python3
"""Tests for numeric search (v1.25): tools/search.py plus the
named-output / --values-only evaluation path it stands on.

Unit checks cover violation magnitudes, grid construction, and
named-output parsing. End-to-end checks run a coarse grid over
examples/search_room.scene (the baked pose must be feasible and
the search must land near it), an infeasible variant (clearance
demand no pose meets: status infeasible_in_grid, least-violation
candidate returned, exit 1 -- distinct from a tool error), and
--values-only suppression with summary counts intact, and a
reduced camera-composition search over the street-corner
scene (v1.29: lib/camera projection outputs as constraints
and objective, baked view.camera note as the full result).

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

# --- unit: random strategy sampling (v1.28) ---
names = list(trial["params"])
pts = search.lhs_samples(trial, names, 101, 1)
check(len(pts) == 101, "lhs sample count includes center")
check(pts[0] == (0.0, 0.0, 0.0), "lhs first point is center")
check(pts == search.lhs_samples(trial, names, 101, 1),
      "lhs is reproducible from the seed")
check(pts != search.lhs_samples(trial, names, 101, 2),
      "lhs depends on the seed")
lo = trial["params"]["chair_x"]["min"]
hi = trial["params"]["chair_x"]["max"]
strata = sorted(int((p[0] - lo) / (hi - lo) * 100)
                for p in pts[1:])
check(strata == list(range(100)),
      "lhs covers every stratum exactly once per dimension")
check(all(trial["params"][n]["min"] <= p[i]
          <= trial["params"][n]["max"]
          for p in pts for i, n in enumerate(names)),
      "lhs points stay in range")
six = json.load(open(os.path.join(
    ROOT, "examples", "search_two_chairs.json")))
check(search.planned_random_evaluations(six, 6) == 2928,
      "planned bound = samples + starts * refine budget")
check(spec_error(lambda b: b.update(
        strategy={"method": "random"})),
      "random without samples rejected")
check(spec_error(lambda b: b.update(
        strategy={"method": "random", "samples": 10,
                  "starts": 11})),
      "starts exceeding samples rejected")
check(spec_error(lambda b: b.update(
        strategy={"method": "grid", "samples": 10})),
      "random-only keys rejected under grid")
check(spec_error(lambda b: b.update(
        strategy={"method": "anneal", "samples": 10})),
      "unknown strategy method rejected")
check(not spec_error(lambda b: b.update(
        strategy={"method": "random", "samples": 10})),
      "minimal random strategy is valid")

# --- e2e: six-dimensional random search (v1.28) ---
# Two chairs at once: the same steps on a Cartesian grid would
# be 3,757^2 = 14.1M candidates. Reduced declaration for the
# test; the full one is examples/search_two_chairs.json.
reduced = json.loads(json.dumps(six))
reduced["strategy"] = {"method": "random", "seed": 1,
                       "samples": 300, "starts": 3,
                       "refine_evaluations": 144}
result = search.run_search(
    reduced, os.path.join(ROOT, "examples",
                          "search_two_chairs.scene"))
check(result["status"] == "feasible",
      f"six-dim random search {result['status']}")
check(result["best"]["objective"] < 0.7,
      f"six-dim objective {result['best']['objective']}")
check(result["evaluations"]
      <= result["strategy"]["planned_max_evaluations"],
      "evaluations within the declared bound")
check(result["evaluations"] ==
      result["sample_evaluations"]
      + result["refine_evaluations"],
      "random evaluation accounting")
check(result["starts_used"] == 3, "all starts refined")
again = search.run_search(
    reduced, os.path.join(ROOT, "examples",
                          "search_two_chairs.scene"))
check(again["best"]["params"] == result["best"]["params"]
      and again["evaluations"] == result["evaluations"],
      "random search reproducible from the seed")

# --- e2e: infeasible_in_samples, distinct from grid status ---
hard_random = json.loads(json.dumps(trial))
hard_random["strategy"] = {"method": "random", "seed": 1,
                           "samples": 200, "starts": 2,
                           "refine_evaluations": 96}
for c in hard_random["constraints"]:
    if c["output"] == "clearance":
        c["value"] = 2.0
result = search.run_search(
    hard_random, os.path.join(ROOT, "examples",
                              "search_room.scene"))
check(result["status"] == "infeasible_in_samples",
      f"random infeasible status {result['status']}")
check(result["best"]["total_violation"] > 0.0,
      "least-violation sample still returned")
check("not a proof" in result["note"],
      "infeasible_in_samples is not nonexistence")

# --- e2e: camera composition search (v1.29) ---
# Full declaration is experiments/exp_n_street_corner_camera.json
# (992 evaluations, ~32 s: the street scene costs ~31 ms per
# values-only evaluation because the whole scene still builds).
# Reduced here; the baked defaults in the scene are the full
# search result and its asserts pin centre/size errors < 0.01.
with open(os.path.join(
        ROOT, "experiments",
        "exp_n_street_corner_camera.json")) as f:
    camera_spec = json.load(f)
camera_spec["strategy"] = {"method": "random", "seed": 1,
                           "samples": 90, "starts": 2,
                           "refine_evaluations": 72}
result = search.run_search(
    camera_spec,
    os.path.join(ROOT, "experiments",
                 "exp_n_street_corner.scene"))
check(result["status"] == "feasible",
      f"camera search {result['status']}")
check(result["best"]["objective"] < 0.08,
      f"camera objective {result['best']['objective']}")
check(all(c["satisfied"]
          for c in result["best"]["constraints"]),
      "camera constraints satisfied at best")
check(result["evaluations"]
      <= result["strategy"]["planned_max_evaluations"],
      "camera evaluations within the declared bound")
check(result["best"]["assert_failures"] == 0,
      "camera best pose passes scene asserts")

# --- e2e: cloth parameter search (v1.30) ---
# Full declaration is examples/search_cloth.json (569
# evaluations, ~98 s: each candidate integrates the fold
# simulation from t = 0, ~170 ms median, and the checkpoint
# cache cannot help across candidates because the tuned
# parameters are part of its key). Reduced here; the baked
# defaults in the scene are the full search result and its
# assert pins the target shape at t = 2.0.
with open(os.path.join(ROOT, "examples",
                       "search_cloth.json")) as f:
    cloth_spec = json.load(f)
cloth_spec["strategy"] = {"method": "random", "seed": 1,
                          "samples": 40, "starts": 2,
                          "refine_evaluations": 40}
cloth_spec["max_evaluations"] = 200
result = search.run_search(
    cloth_spec,
    os.path.join(ROOT, "examples", "search_cloth.scene"))
check(result["status"] == "feasible",
      f"cloth search {result['status']}")
check(result["best"]["objective"] < 0.06,
      f"cloth objective {result['best']['objective']}")
check(all(c["satisfied"]
          for c in result["best"]["constraints"]),
      "cloth constraints satisfied at best")
check(result["evaluations"]
      <= result["strategy"]["planned_max_evaluations"],
      "cloth evaluations within the declared bound")
# (no assert_failures check: the scene assert pins the
# full-search baked target, which a reduced search need
# not reach -- candidate assert failures are counted, not
# part of feasibility, per the v1.27 schema note)

# --- e2e: batch evaluation (v1.34) ---
# One persistent --batch process pipelines candidate lists;
# results must match the one-process-per-candidate path
# exactly, and a candidate whose evaluation dies with a
# runtime error is isolated (process restart) and recorded
# as an evaluation error, not a search failure.
batch_run = subprocess.run(
    [exe, "--values-only", "--batch"],
    input="chair_x=0 chair_z=0 chair_yaw=0\n"
          "chair_x=99 chair_z=0 chair_yaw=0\n"
          "\nquit\n",
    capture_output=True, text=True)
ends = [ln for ln in batch_run.stdout.splitlines()
        if ln.startswith("batch-end ")]
check(ends == ["batch-end 1", "batch-end 2", "batch-end 0"],
      f"batch protocol rc sequence {ends}")
check(batch_run.stdout.count("output dist_desired") == 2,
      "rejected parameter does not evaluate")
check(spec_error(lambda b: b.update(batch="yes")),
      "non-boolean batch rejected")
check(not spec_error(lambda b: b.update(batch=False)),
      "batch false is valid")

process_spec = json.loads(json.dumps(coarse))
process_spec["batch"] = False
process_result = search.run_search(
    process_spec,
    os.path.join(ROOT, "examples", "search_room.scene"))
batch_result = search.run_search(
    coarse, os.path.join(ROOT, "examples", "search_room.scene"))
check(batch_result["best"]["params"]
      == process_result["best"]["params"]
      and batch_result["evaluations"]
      == process_result["evaluations"]
      and batch_result["best"]["objective"]
      == process_result["best"]["objective"],
      "batch and process paths agree exactly")
check(batch_result["timing"]["evaluation_mode"] == "batch"
      and batch_result["timing"]["batch_processes"] == 1,
      "batch timing reports one process")
check(process_result["timing"]["evaluation_mode"] == "process",
      "process timing reports process mode")

oob_scene = os.path.join(ROOT, "build", "search_oob.scene")
with open(oob_scene, "w") as f:
    f.write("scene(idx: i32 = 0 in [0, 10]) {\n"
            "  let xs = [1.0, 2.0];\n"
            "  output \"v\" xs[f32(idx)];\n"
            "}\n")
oob_spec = {
    "scene": "build/search_oob.scene",
    "params": {"idx": {"min": 0, "max": 5, "step": 1}},
    "constraints": [{"output": "v", "op": ">=", "value": 0}],
    "objective": {"terms": [{"output": "v", "weight": 1.0}]},
}
oob_result = search.run_search(oob_spec, oob_scene)
check(oob_result["status"] == "feasible",
      f"runtime-error candidates do not abort {oob_result}")
check(oob_result["best"]["params"] == {"idx": 0},
      "best survives erroring candidates")
check(oob_result["evaluations"] == 6
      and oob_result["evaluation_errors"] == 4,
      "erroring candidates counted as evaluation errors")
check(oob_result["timing"]["batch_processes"] >= 2,
      "batch process restarted after runtime error")

# --- start_from_defaults (v1.43) ---
with open(os.path.join(ROOT, "examples",
                       "search_room.json")) as f:
    defaults_trial = json.load(f)
defaults_trial["start_from_defaults"] = True
for p in defaults_trial["params"].values():
    p["step"] *= 4  # coarse grid: the baked pose is off-grid
defaults_trial["refine"] = {"rounds": 0}
search.validate_spec(defaults_trial)
defaults_result = search.run_search(
    defaults_trial,
    os.path.join(ROOT, "examples", "search_room.scene"))
check(defaults_result["status"] == "feasible",
      "defaults-start grid search feasible")
dc = defaults_result["default_candidate"]
check(dc is not None and dc["total_violation"] == 0.0,
      "default candidate scored and feasible (baked pose)")
check(defaults_result["best"]["objective"]
      <= dc["objective"] + 1e-12,
      "best is at least as good as the starting defaults")
check(defaults_result["evaluations"]
      == defaults_result["grid_evaluations"] + 1
      and defaults_result["timing"]["planned_evaluations"]
      == defaults_result["evaluations"],
      "planned bound counts the extra default candidate")
# random: planned bound +1 and the default candidate present
with open(os.path.join(ROOT, "examples",
                       "search_two_chairs.json")) as f:
    defaults_random = json.load(f)
defaults_random["start_from_defaults"] = True
defaults_random["strategy"] = {
    "method": "random", "seed": 1, "samples": 40,
    "starts": 2, "refine_evaluations": 30}
search.validate_spec(defaults_random)
check(search.planned_random_evaluations(defaults_random, 6)
      == 40 + 1 + 2 * 30,
      "random planned bound includes the default candidate")
defaults_random_result = search.run_search(
    defaults_random,
    os.path.join(ROOT, "examples", "search_two_chairs.scene"))
check(defaults_random_result["default_candidate"] is not None
      and defaults_random_result["strategy"]
      ["start_from_defaults"] is True
      and defaults_random_result["best"]["objective"]
      <= defaults_random_result["default_candidate"]
      ["objective"] + 1e-12,
      "random defaults start scored, best no worse")
# a default outside the declared range is an error, not a clamp
outside = json.loads(json.dumps(defaults_trial))
outside["params"]["chair_x"] = {"min": -2.0, "max": 0.0,
                                "step": 0.5}
outside_result = search.run_search(
    outside, os.path.join(ROOT, "examples",
                          "search_room.scene"))
check(outside_result["status"] == "error"
      and "outside the declared range"
      in outside_result["error"],
      "default outside range is a declaration error")
bad_flag = json.loads(json.dumps(defaults_trial))
bad_flag["start_from_defaults"] = "yes"
try:
    search.validate_spec(bad_flag)
    flag_rejected = False
except ValueError:
    flag_rejected = True
check(flag_rejected, "start_from_defaults must be a boolean")

print(f"search tests: {passed} passed")
