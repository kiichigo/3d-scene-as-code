#!/usr/bin/env python3
"""Numeric search over scene parameters (v1.25).

Authoring-time search: the LLM (or author) declares what to
search, what must hold, and what is desirable; this tool does
the coordinate trial-and-error and returns a machine-readable
result whose values are then baked back into the scene text
(defaults / literals), with the search conditions kept as a
note + asserts in the scene. Evaluation-time search (the scene
itself solving on every eval, IK-style) is a different thing
and deliberately not this.

Spec (JSON):
  {
    "scene": "examples/search_room.scene",
    "params": {                      // searched parameters
      "chair_x": {"min": -2.0, "max": 2.0, "step": 0.25},
      ...
    },
    "fixed_params": {"detail": 0.5}, // optional, held constant
    "time": 0.0,                     // optional evaluation time
    "constraints": [                 // hard: must hold
      {"output": "pen_furniture", "op": "<=", "value": 0.0001},
      {"output": "clearance", "op": ">=", "value": 0.35}
    ],
    "objective": {"terms": [         // soft: weighted sum, minimized
      {"output": "dist_desired", "weight": 1.0},
      {"output": "yaw_err", "weight": 0.3}
    ]},
    "refine": {"rounds": 2, "factor": 0.25},   // optional
    "max_evaluations": 20000         // optional safety bound
  }

The scene publishes constraint/objective magnitudes as named
outputs (`output "pen_furniture" ...;`, v1.25); the search
ranks candidates by total constraint violation first, then by
objective among the feasible ones. Violation is a magnitude in
the output's own units, so "how infeasible" is visible, not
just pass/fail.

Evaluation path: compile once (dcc.py build, cached), then run
the executable per candidate with --values-only (shape emission
suppressed, v1.25) and --param overrides. Assert failures in a
candidate do not abort the search -- the scene's asserts pin
the baked pose, and a violating candidate still prints the
named outputs the search ranks by. A candidate whose outputs
are missing (runtime error, require failure) is recorded as an
evaluation error, distinct from infeasible.

Search is a deterministic grid (spec order, ascending values,
ties broken by parameter tuple) plus optional local refinement
rounds around the incumbent (3 points per dimension at
step*factor^round, clamped to the declared range, already
evaluated points skipped). "infeasible_in_grid" means no grid
point satisfied the constraints; it is NOT a proof that no
solution exists -- refine the grid or widen the range.

Result (JSON on stdout):
  status: "feasible" | "infeasible_in_grid" | "error"
  best: {params, objective, constraints: [{output, op, value,
         actual, violation, satisfied}], assert_failures}
  evaluations, grid_evaluations, refine_evaluations,
  feasible_count, elapsed_s, eval_ms_median, stop_reason,
  top: up to 5 best candidates (feasible first)
Exit code: 0 feasible, 1 infeasible_in_grid, 2 spec/tool error.
"""
import itertools
import json
import math
import os
import statistics
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OPS = ("<=", ">=", "<", ">", "==")


def violation(op, actual, value):
    """How much a constraint is violated, in its own units.
    0 when satisfied. NaN actual counts as infinite violation:
    a candidate that produces NaN magnitudes is never feasible."""
    if not math.isfinite(actual):
        return math.inf
    if op == "<=":
        return max(0.0, actual - value)
    if op == "<":
        return max(0.0, actual - value) + (0.0 if actual < value
                                           else 1e-12)
    if op == ">=":
        return max(0.0, value - actual)
    if op == ">":
        return max(0.0, value - actual) + (0.0 if actual > value
                                           else 1e-12)
    return abs(actual - value)  # ==


def grid_values(lo, hi, step):
    if step <= 0:
        raise ValueError("step must be positive")
    n = int(round((hi - lo) / step))
    if n < 0:
        raise ValueError("min must be <= max")
    vals = [lo + i * step for i in range(n + 1)]
    vals[-1] = hi  # exact endpoint, no float drift past the range
    return vals


def parse_named_outputs(text):
    """name -> float for `output <name> f32/i32/bool <v>` lines.
    Unnamed and non-scalar outputs are ignored; a duplicate name
    in one evaluation is an error (ambiguous value)."""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[0] == "output" and \
                parts[2] in ("f32", "i32", "bool"):
            name = parts[1]
            if name in out:
                raise ValueError(
                    f"duplicate named output {name!r} in one "
                    "evaluation")
            out[name] = float(parts[3])
    return out


class Evaluator:
    def __init__(self, exe, fixed_params, t):
        self.exe = exe
        self.fixed = fixed_params
        self.t = t
        self.cache = {}
        self.times = []

    def evaluate(self, params):
        """params: tuple of (name, value) in spec order.
        Returns dict with outputs / assert_failures / error."""
        key = tuple(v for _, v in params)
        if key in self.cache:
            return self.cache[key]
        args = [self.exe, "--values-only"]
        if self.t is not None:
            args += ["--time", repr(self.t)]
        merged = dict(self.fixed)
        merged.update(params)
        for name, value in merged.items():
            args += ["--param", f"{name}={value!r}"]
        start = time.perf_counter()
        r = subprocess.run(args, capture_output=True, text=True)
        self.times.append(time.perf_counter() - start)
        assert_failures = r.stdout.count("assert FAIL") + \
            r.stdout.count("require FAIL")
        try:
            outputs = parse_named_outputs(r.stdout)
            error = None
        except ValueError as e:
            outputs, error = {}, str(e)
        if error is None and r.returncode not in (0, 1):
            error = (f"exit {r.returncode}: "
                     f"{r.stderr.strip()[:200]}")
        result = {"outputs": outputs,
                  "assert_failures": assert_failures,
                  "error": error}
        self.cache[key] = result
        return result


def score(spec, outputs):
    """(total_violation, objective, constraint_rows) or None when
    a needed output is missing."""
    rows = []
    total = 0.0
    for c in spec["constraints"]:
        if c["output"] not in outputs:
            return None
        actual = outputs[c["output"]]
        v = violation(c["op"], actual, c["value"])
        total += v
        rows.append({"output": c["output"], "op": c["op"],
                     "value": c["value"], "actual": actual,
                     "violation": v, "satisfied": v == 0.0})
    objective = 0.0
    for term in spec["objective"]["terms"]:
        if term["output"] not in outputs:
            return None
        objective += term.get("weight", 1.0) * outputs[term["output"]]
    if not math.isfinite(objective):
        total = math.inf
    return total, objective, rows


def rank_key(cand):
    # feasible first (violation 0), then objective, then the
    # parameter tuple for a deterministic tie-break
    return (cand["total_violation"], cand["objective"],
            tuple(cand["params"].values()))


def run_search(spec, scene_path, build=True):
    names = list(spec["params"].keys())
    axes = [grid_values(spec["params"][n]["min"],
                        spec["params"][n]["max"],
                        spec["params"][n]["step"]) for n in names]
    grid_size = 1
    for axis in axes:
        grid_size *= len(axis)
    max_evals = spec.get("max_evaluations", 20000)
    if grid_size > max_evals:
        return {"status": "error",
                "error": f"grid of {grid_size} exceeds "
                         f"max_evaluations {max_evals}; coarsen "
                         "the step or raise the bound"}

    stem = os.path.splitext(os.path.basename(scene_path))[0]
    exe = os.path.join(ROOT, "build", stem + "_search")
    if build:
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "dcc.py"), "build",
             scene_path, "-o", exe],
            capture_output=True, text=True, cwd=ROOT)
        if r.returncode != 0:
            return {"status": "error",
                    "error": f"build failed: {r.stderr.strip()[:500]}"}

    evaluator = Evaluator(exe, spec.get("fixed_params", {}),
                          spec.get("time"))
    candidates = []
    errors = 0

    def consider(values):
        nonlocal errors
        params = tuple(zip(names, values))
        result = evaluator.evaluate(params)
        if result["error"] is not None:
            errors += 1
            return None
        scored = score(spec, result["outputs"])
        if scored is None:
            errors += 1
            return None
        total, objective, rows = scored
        cand = {"params": dict(params), "objective": objective,
                "total_violation": total, "constraints": rows,
                "assert_failures": result["assert_failures"]}
        candidates.append(cand)
        return cand

    start = time.perf_counter()
    for values in itertools.product(*axes):
        consider(values)
    grid_evals = len(evaluator.cache)

    # Pattern-search refinement: at each shrink level, walk the
    # 3^d neighborhood at that step until the incumbent stops
    # improving, then shrink. One neighborhood per level (the
    # first cut) crawls a single step toward a boundary optimum
    # and stops short of it -- measured on the trial scene,
    # where the optimum sits against the entry-probe constraint.
    refine = spec.get("refine", {})
    rounds = refine.get("rounds", 0)
    factor = refine.get("factor", 0.25)
    stop_reason = "grid exhausted"
    for rnd in range(1, rounds + 1):
        if not candidates:
            stop_reason = "no scored candidates to refine around"
            break
        for _move in range(64):
            if len(evaluator.cache) >= max_evals:
                stop_reason = "max_evaluations reached"
                break
            incumbent = min(candidates, key=rank_key)
            center = [incumbent["params"][n] for n in names]
            refine_axes = []
            for i, n in enumerate(names):
                step = spec["params"][n]["step"] * factor ** rnd
                lo = spec["params"][n]["min"]
                hi = spec["params"][n]["max"]
                vals = sorted({min(hi, max(lo, center[i] + d * step))
                               for d in (-1.0, 0.0, 1.0)})
                refine_axes.append(vals)
            before_key = rank_key(incumbent)
            for values in itertools.product(*refine_axes):
                if len(evaluator.cache) >= max_evals:
                    break
                consider(values)
            if rank_key(min(candidates, key=rank_key)) == before_key:
                break  # no improvement at this step: shrink
        else:
            stop_reason = "refinement move bound reached"
            break
        if stop_reason == "max_evaluations reached":
            break
        stop_reason = (f"grid + pattern refinement to step "
                       f"factor {factor ** rnd:g} exhausted")
    elapsed = time.perf_counter() - start

    if not candidates:
        return {"status": "error",
                "error": "no candidate produced the named outputs "
                         "the spec reads (check output names)",
                "evaluations": len(evaluator.cache),
                "evaluation_errors": errors}
    candidates.sort(key=rank_key)
    best = candidates[0]
    feasible = best["total_violation"] == 0.0
    return {
        "status": "feasible" if feasible else "infeasible_in_grid",
        "scene": spec["scene"],
        "best": best,
        "top": candidates[:5],
        "evaluations": len(evaluator.cache),
        "grid_evaluations": grid_evals,
        "refine_evaluations": len(evaluator.cache) - grid_evals,
        "feasible_count": sum(
            1 for c in candidates if c["total_violation"] == 0.0),
        "evaluation_errors": errors,
        "elapsed_s": elapsed,
        "eval_ms_median": (statistics.median(evaluator.times)
                           * 1000.0 if evaluator.times else None),
        "stop_reason": stop_reason,
        "note": ("infeasible_in_grid is not a proof that no "
                 "solution exists; it is a statement about this "
                 "grid" if not feasible else
                 "bake best.params into the scene and keep the "
                 "search conditions as note/assert"),
    }


def validate_spec(spec):
    for key in ("scene", "params", "constraints", "objective"):
        if key not in spec:
            raise ValueError(f"spec is missing {key!r}")
    if not spec["params"]:
        raise ValueError("spec params must not be empty")
    for name, p in spec["params"].items():
        for key in ("min", "max", "step"):
            if key not in p:
                raise ValueError(f"param {name!r} is missing {key!r}")
    for c in spec["constraints"]:
        if c.get("op") not in OPS:
            raise ValueError(f"constraint op must be one of {OPS}: {c}")
    if not spec["objective"].get("terms"):
        raise ValueError("objective.terms must not be empty")


def main(argv):
    if len(argv) < 2:
        print("usage: search.py <spec.json>", file=sys.stderr)
        return 2
    with open(argv[1]) as f:
        spec = json.load(f)
    try:
        validate_spec(spec)
    except ValueError as e:
        print(json.dumps({"status": "error", "error": str(e)}))
        return 2
    scene_path = spec["scene"]
    if not os.path.isabs(scene_path):
        scene_path = os.path.join(ROOT, scene_path)
    result = run_search(spec, scene_path)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return {"feasible": 0, "infeasible_in_grid": 1}.get(
        result["status"], 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
