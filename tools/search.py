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
    "max_evaluations": 20000,        // optional safety bound
    "time_budget_s": 120,            // optional time budget;
                                     // exceeding it (or the
                                     // planned-cost estimate
                                     // exceeding it) is a
                                     // warning in the result,
                                     // not an error (v1.31)
    "strategy": {"method": "grid"}   // optional, default grid;
                                     // see below for "random"
  }

Strategies (v1.28): the default "grid" walks the full
Cartesian grid (exponential in dimension) plus pattern
refinement with a 3^d neighborhood -- fine at 3-4 dimensions,
unusable beyond. "random" is the high-dimensional form:

    "strategy": {"method": "random", "seed": 1,
                 "samples": 1200, "starts": 6,
                 "refine_evaluations": 288}

Initial candidates are the range center plus a Latin-hypercube
sample (each dimension's range split into equal strata, one
sample per stratum) driven by a self-contained splitmix64
PRNG, so a seed reproduces the exact candidate sequence on
any Python. The best `starts` mutually distant candidates
then get coordinate pattern refinement (2d neighbors per
sweep, not 3^d), each capped at `refine_evaluations` new
evaluations (default 48 per dimension). Total evaluations are
therefore bounded by samples + starts * refine_evaluations,
known from the declaration before running; a declaration
whose bound exceeds max_evaluations is an error, not a
silent truncation. `step` per parameter is the refinement's
initial step under this strategy. Status on failure is
"infeasible_in_samples" (the sampled set held no feasible
candidate; not a proof of nonexistence, same distinction as
the grid form).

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
  status: "feasible" | "infeasible_in_grid" |
          "infeasible_in_samples" | "error"
  best: {params, objective, constraints: [{output, op, value,
         actual, violation, satisfied}], assert_failures}
  evaluations, grid_evaluations, refine_evaluations,
  feasible_count, elapsed_s, eval_ms_median, stop_reason,
  timing: {total_s, compile_s, search_s, eval_ms_median,
           eval_ms_mean, eval_ms_p95, eval_ms_max,
           planned_evaluations, estimate_s, budget_s,
           warnings} -- time report (v1.31). estimate_s is
           compile + planned_evaluations * median eval cost
           (grid: grid size, refinement excluded; random:
           the planned maximum). Warnings flag a budget the
           run or its estimate exceeded, a long operation
           with no budget declared, and eval-cost skew
           (p95 far above the median: a few candidates cost
           much more than the typical one). elapsed_s /
           eval_ms_median stay as the legacy fields.
  top: up to 5 best candidates (feasible first)
  (random strategy instead reports strategy {...,
   planned_max_evaluations}, sample_evaluations, starts_used)
Exit code: 0 feasible, 1 infeasible_*, 2 spec/tool error.
"""
import itertools
import json
import math
import os
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import time_report  # noqa: E402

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


class SplitMix64:
    """Deterministic PRNG (splitmix64), self-contained so a
    seed reproduces the same candidate sequence regardless of
    Python version -- random.Random's shuffle is not a stable
    cross-version contract, and a baked search result should
    be reproducible from its declaration alone."""

    def __init__(self, seed):
        self.state = seed & 0xFFFFFFFFFFFFFFFF

    def next_u64(self):
        self.state = (self.state + 0x9E3779B97F4A7C15) \
            & 0xFFFFFFFFFFFFFFFF
        z = self.state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) \
            & 0xFFFFFFFFFFFFFFFF
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) \
            & 0xFFFFFFFFFFFFFFFF
        return z ^ (z >> 31)

    def uniform(self):
        return (self.next_u64() >> 11) / float(1 << 53)

    def permutation(self, n):
        perm = list(range(n))
        for i in range(n - 1, 0, -1):
            j = int(self.uniform() * (i + 1))
            perm[i], perm[j] = perm[j], perm[i]
        return perm


def lhs_samples(spec, names, samples, seed):
    """Range center + Latin-hypercube samples: `samples` points
    total. Each dimension's range is split into samples-1 equal
    strata with exactly one sample per stratum, so coverage per
    dimension is even at any dimension count -- the property
    the Cartesian grid buys exponentially, bought here at
    samples evaluations. Deterministic given the seed."""
    center = tuple((spec["params"][n]["min"]
                    + spec["params"][n]["max"]) / 2.0
                   for n in names)
    points = [center]
    m = samples - 1
    if m <= 0:
        return points
    rng = SplitMix64(seed)
    columns = []
    for n in names:
        lo = spec["params"][n]["min"]
        hi = spec["params"][n]["max"]
        perm = rng.permutation(m)
        columns.append([
            lo + (perm[i] + rng.uniform()) / m * (hi - lo)
            for i in range(m)])
    for i in range(m):
        points.append(tuple(col[i] for col in columns))
    return points


def pick_starts(candidates, spec, names, starts):
    """Best `starts` candidates, greedily preferring ones at
    least 0.18 RMS-normalized distance from those already
    picked (multi-start only helps if the starts explore
    different basins); fills by rank when the sample set is
    too clustered to spread that far."""
    ranked = sorted(candidates, key=rank_key)
    spans = [spec["params"][n]["max"] - spec["params"][n]["min"]
             or 1.0 for n in names]

    def distant(a, b):
        sq = sum(((a["params"][n] - b["params"][n]) / spans[i])
                 ** 2 for i, n in enumerate(names))
        return math.sqrt(sq / len(names)) >= 0.18

    picked = []
    for cand in ranked:
        if len(picked) >= starts:
            break
        if all(distant(cand, p) for p in picked):
            picked.append(cand)
    for cand in ranked:
        if len(picked) >= starts:
            break
        if cand not in picked:
            picked.append(cand)
    return picked


def random_strategy_params(spec, dim):
    """Resolved random-strategy numbers with defaults applied:
    seed 1, starts 4, refine budget 48 evaluations per
    dimension per start. samples has no default -- the sample
    count is the author's cost decision, stated explicitly."""
    strategy = spec.get("strategy", {})
    return {
        "seed": strategy.get("seed", 1),
        "samples": strategy["samples"],
        "starts": strategy.get("starts", 4),
        "refine_evaluations": strategy.get(
            "refine_evaluations", 48 * dim),
    }


def planned_random_evaluations(spec, dim):
    """Upper bound on evaluations, from the declaration alone:
    samples + starts * per-start refine budget. The actual
    count is at most this (cache hits and early step
    exhaustion only lower it), so cost is readable before
    running -- the property the grid + 3^d refinement lacked
    at high dimension."""
    p = random_strategy_params(spec, dim)
    return p["samples"] + p["starts"] * p["refine_evaluations"]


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


def _percentile(sorted_vals, q):
    if not sorted_vals:
        return None
    idx = min(len(sorted_vals) - 1,
              int(q * len(sorted_vals)))
    return sorted_vals[idx]


def timing_dict(spec, evaluator, compile_s, total_s, planned,
                planned_is_max):
    """Time report for the result JSON (v1.31): total and
    compile time, per-evaluation cost distribution, the
    planned-cost estimate (compile + planned evaluations at
    the measured median -- the number to check before
    repeating a search at a bigger scale), and warnings."""
    times = sorted(evaluator.times)
    median = statistics.median(times) if times else None
    estimate = None
    if median is not None and planned is not None:
        estimate = compile_s + planned * median
    budget = spec.get("time_budget_s")
    if budget is None:
        budget = time_report.env_budget()
    warnings = time_report.warnings_for(total_s, budget, estimate)
    p95 = _percentile(times, 0.95)
    if median and p95 and p95 > 5.0 * median and p95 > 0.05:
        warnings.append({
            "kind": "eval_cost_skew",
            "eval_ms_median": median * 1000.0,
            "eval_ms_p95": p95 * 1000.0,
            "ratio": p95 / median,
        })
    return {
        "total_s": total_s,
        "compile_s": compile_s,
        "search_s": total_s - compile_s,
        "eval_ms_median": median * 1000.0 if median else None,
        "eval_ms_mean": (statistics.mean(times) * 1000.0
                         if times else None),
        "eval_ms_p95": p95 * 1000.0 if p95 else None,
        "eval_ms_max": times[-1] * 1000.0 if times else None,
        "planned_evaluations": planned,
        "planned_is_max": planned_is_max,
        "estimate_s": estimate,
        "budget_s": budget,
        "warnings": warnings,
    }


def run_random(spec, names, evaluator, candidates, consider):
    """Random strategy (v1.28): center + Latin-hypercube
    samples, then coordinate pattern refinement from the best
    mutually distant starts, each start capped at a declared
    evaluation budget. Coordinate moves (2d neighbors per
    sweep) replace the grid refinement's 3^d neighborhood, so
    refinement cost is linear in dimension and the total is
    bounded by the declaration (planned_random_evaluations)."""
    dim = len(names)
    p = random_strategy_params(spec, dim)
    refine = spec.get("refine", {})
    rounds = refine.get("rounds", 3)
    factor = refine.get("factor", 0.25)
    start = time.perf_counter()
    for values in lhs_samples(spec, names, p["samples"],
                              p["seed"]):
        consider(values)
    sample_evals = len(evaluator.cache)
    starts = pick_starts(candidates, spec, names,
                         p["starts"]) if candidates else []
    budget_hit = 0
    for incumbent in starts:
        steps = [spec["params"][n]["step"] for n in names]
        spent = 0  # new evaluations charged to this start
        for _level in range(rounds + 1):
            improved = True
            while improved and spent < p["refine_evaluations"]:
                improved = False
                center = [incumbent["params"][n] for n in names]
                best = incumbent
                for i, n in enumerate(names):
                    lo = spec["params"][n]["min"]
                    hi = spec["params"][n]["max"]
                    for d in (-1.0, 1.0):
                        if spent >= p["refine_evaluations"]:
                            break
                        values = list(center)
                        values[i] = min(hi, max(
                            lo, center[i] + d * steps[i]))
                        before = len(evaluator.cache)
                        cand = consider(tuple(values))
                        spent += len(evaluator.cache) - before
                        if cand is not None and \
                                rank_key(cand) < rank_key(best):
                            best = cand
                if rank_key(best) < rank_key(incumbent):
                    incumbent = best
                    improved = True
            steps = [s * factor for s in steps]
        if spent >= p["refine_evaluations"]:
            budget_hit += 1
    elapsed = time.perf_counter() - start
    errors = len(evaluator.cache) - len(candidates)
    if not candidates:
        return {"status": "error",
                "error": "no candidate produced the named outputs "
                         "the spec reads (check output names)",
                "evaluations": len(evaluator.cache),
                "evaluation_errors": errors}
    candidates.sort(key=rank_key)
    best = candidates[0]
    feasible = best["total_violation"] == 0.0
    stop_reason = (
        f"random samples + {len(starts)}-start coordinate "
        f"refinement exhausted"
        + (f" ({budget_hit} start(s) hit the refine budget)"
           if budget_hit else ""))
    return {
        "status": "feasible" if feasible
                  else "infeasible_in_samples",
        "scene": spec["scene"],
        "strategy": {"method": "random", "seed": p["seed"],
                     "samples": p["samples"],
                     "starts": p["starts"],
                     "refine_evaluations_per_start":
                         p["refine_evaluations"],
                     "planned_max_evaluations":
                         planned_random_evaluations(spec, dim)},
        "best": best,
        "top": candidates[:5],
        "evaluations": len(evaluator.cache),
        "sample_evaluations": sample_evals,
        "refine_evaluations": len(evaluator.cache)
                              - sample_evals,
        "starts_used": len(starts),
        "feasible_count": sum(
            1 for c in candidates if c["total_violation"] == 0.0),
        "evaluation_errors": errors,
        "elapsed_s": elapsed,
        "eval_ms_median": (statistics.median(evaluator.times)
                           * 1000.0 if evaluator.times else None),
        "stop_reason": stop_reason,
        "note": ("infeasible_in_samples is not a proof that no "
                 "solution exists; it is a statement about this "
                 "sample set -- raise samples/starts or change "
                 "the seed" if not feasible else
                 "bake best.params into the scene and keep the "
                 "search conditions as note/assert"),
    }


def run_search(spec, scene_path, build=True):
    total_start = time.perf_counter()
    names = list(spec["params"].keys())
    strategy = spec.get("strategy", {"method": "grid"})
    method = strategy.get("method", "grid")
    max_evals = spec.get("max_evaluations", 20000)
    axes = []
    if method == "grid":
        axes = [grid_values(spec["params"][n]["min"],
                            spec["params"][n]["max"],
                            spec["params"][n]["step"])
                for n in names]
        grid_size = 1
        for axis in axes:
            grid_size *= len(axis)
        planned, planned_is_max = grid_size, False
        if grid_size > max_evals:
            return {"status": "error",
                    "error": f"grid of {grid_size} exceeds "
                             f"max_evaluations {max_evals}; "
                             "coarsen the step or raise the "
                             "bound, or use strategy random"}
    else:  # random: the evaluation bound is known up front
        planned = planned_random_evaluations(spec, len(names))
        planned_is_max = True
        if planned > max_evals:
            return {"status": "error",
                    "error": f"random strategy plans up to "
                             f"{planned} evaluations, exceeding "
                             f"max_evaluations {max_evals}; "
                             "lower samples/starts/"
                             "refine_evaluations or raise the "
                             "bound"}

    stem = os.path.splitext(os.path.basename(scene_path))[0]
    exe = os.path.join(ROOT, "build", stem + "_search")
    compile_start = time.perf_counter()
    if build:
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "dcc.py"), "build",
             scene_path, "-o", exe],
            capture_output=True, text=True, cwd=ROOT)
        if r.returncode != 0:
            return {"status": "error",
                    "error": f"build failed: {r.stderr.strip()[:500]}"}
    compile_s = time.perf_counter() - compile_start

    evaluator = Evaluator(exe, spec.get("fixed_params", {}),
                          spec.get("time"))
    candidates = []
    seen = set()
    cand_by_key = {}
    errors = 0

    def consider(values):
        nonlocal errors
        key = tuple(values)
        if key in seen:
            # already evaluated; hand back the candidate (or
            # None for an errored point) without recounting
            return cand_by_key.get(key)
        seen.add(key)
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
        cand_by_key[key] = cand
        return cand

    if method == "random":
        result = run_random(spec, names, evaluator, candidates,
                            consider)
        result["timing"] = timing_dict(
            spec, evaluator, compile_s,
            time.perf_counter() - total_start, planned,
            planned_is_max)
        return result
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
                "evaluation_errors": errors,
                "timing": timing_dict(
                    spec, evaluator, compile_s,
                    time.perf_counter() - total_start, planned,
                    planned_is_max)}
    candidates.sort(key=rank_key)
    best = candidates[0]
    feasible = best["total_violation"] == 0.0
    return {
        "timing": timing_dict(
            spec, evaluator, compile_s,
            time.perf_counter() - total_start, planned,
            planned_is_max),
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


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) \
        and math.isfinite(v)


def _check_keys(obj, allowed, where):
    if not isinstance(obj, dict):
        raise ValueError(f"{where} must be an object")
    unknown = sorted(set(obj) - set(allowed))
    if unknown:
        raise ValueError(
            f"{where} has unknown key(s) {unknown}; "
            f"allowed: {sorted(allowed)}")


def validate_spec(spec):
    _check_keys(spec, ("scene", "params", "fixed_params", "time",
                       "constraints", "objective", "refine",
                       "max_evaluations", "strategy",
                       "time_budget_s"), "spec")
    for key in ("scene", "params", "constraints", "objective"):
        if key not in spec:
            raise ValueError(f"spec is missing {key!r}")
    if not isinstance(spec["scene"], str) or not spec["scene"]:
        raise ValueError("spec scene must be a non-empty string")
    if not isinstance(spec["params"], dict) or not spec["params"]:
        raise ValueError("spec params must be a non-empty object")
    for name, p in spec["params"].items():
        _check_keys(p, ("min", "max", "step"), f"param {name!r}")
        for key in ("min", "max", "step"):
            if key not in p:
                raise ValueError(f"param {name!r} is missing {key!r}")
            if not _is_number(p[key]):
                raise ValueError(
                    f"param {name!r} {key} must be a finite number")
        if p["step"] <= 0:
            raise ValueError(f"param {name!r} step must be positive")
        if p["min"] > p["max"]:
            raise ValueError(f"param {name!r} min must be <= max")
    fixed = spec.get("fixed_params", {})
    if not isinstance(fixed, dict) or not all(
            _is_number(v) for v in fixed.values()):
        raise ValueError(
            "fixed_params must be an object of finite numbers")
    if "time" in spec and not _is_number(spec["time"]):
        raise ValueError("time must be a finite number")
    if "time_budget_s" in spec and (
            not _is_number(spec["time_budget_s"])
            or spec["time_budget_s"] <= 0):
        raise ValueError("time_budget_s must be a positive number")
    if not isinstance(spec["constraints"], list):
        raise ValueError("constraints must be a list")
    for c in spec["constraints"]:
        _check_keys(c, ("output", "op", "value"), "constraint")
        if not isinstance(c.get("output"), str) or not c["output"]:
            raise ValueError(f"constraint output must be a name: {c}")
        if c.get("op") not in OPS:
            raise ValueError(f"constraint op must be one of {OPS}: {c}")
        if not _is_number(c.get("value")):
            raise ValueError(
                f"constraint value must be a finite number: {c}")
    _check_keys(spec["objective"], ("terms",), "objective")
    terms = spec["objective"].get("terms")
    if not isinstance(terms, list) or not terms:
        raise ValueError("objective.terms must be a non-empty list")
    for term in terms:
        _check_keys(term, ("output", "weight"), "objective term")
        if not isinstance(term.get("output"), str) \
                or not term["output"]:
            raise ValueError(
                f"objective term output must be a name: {term}")
        if "weight" in term and not _is_number(term["weight"]):
            raise ValueError(
                f"objective term weight must be finite: {term}")
    refine = spec.get("refine", {})
    _check_keys(refine, ("rounds", "factor"), "refine")
    rounds = refine.get("rounds", 0)
    if not isinstance(rounds, int) or isinstance(rounds, bool) \
            or rounds < 0:
        raise ValueError("refine.rounds must be a non-negative int")
    factor = refine.get("factor", 0.25)
    if not _is_number(factor) or not 0.0 < factor < 1.0:
        raise ValueError("refine.factor must be in (0, 1)")
    max_evals = spec.get("max_evaluations", 20000)
    if not isinstance(max_evals, int) \
            or isinstance(max_evals, bool) or max_evals <= 0:
        raise ValueError("max_evaluations must be a positive int")
    strategy = spec.get("strategy", {"method": "grid"})
    _check_keys(strategy, ("method", "seed", "samples", "starts",
                           "refine_evaluations"), "strategy")
    method = strategy.get("method", "grid")
    if method not in ("grid", "random"):
        raise ValueError(
            f"strategy.method must be 'grid' or 'random': "
            f"{method!r}")
    if method == "grid":
        extra = sorted(set(strategy) - {"method"})
        if extra:
            raise ValueError(
                f"strategy keys {extra} only apply to method "
                "'random'")
    else:
        if "samples" not in strategy:
            raise ValueError(
                "strategy random requires samples (the sample "
                "count is the author's cost decision)")
        for key in ("samples", "starts", "refine_evaluations"):
            if key in strategy:
                v = strategy[key]
                if not isinstance(v, int) \
                        or isinstance(v, bool) or v <= 0:
                    raise ValueError(
                        f"strategy.{key} must be a positive int")
        if "seed" in strategy:
            v = strategy["seed"]
            if not isinstance(v, int) or isinstance(v, bool):
                raise ValueError("strategy.seed must be an int")
        if strategy.get("starts", 4) > strategy["samples"]:
            raise ValueError(
                "strategy.starts must not exceed samples")

USAGE = """usage: search.py <spec.json>

Numeric search over scene parameters. The spec JSON declares:
  scene          path to the .scene file (relative to repo root)
  params         {name: {min, max, step}} searched parameters
  fixed_params   {name: value} held constant (optional)
  time           evaluation time (optional)
  constraints    [{output, op, value}] hard constraints on
                 named outputs; op one of <= >= < > ==
  objective      {terms: [{output, weight}]} weighted sum,
                 minimized among feasible candidates
  refine         {rounds, factor} pattern-search refinement
                 (optional; factor default 0.25, step shrinks
                 by factor each round, walking while improving)
  max_evaluations  safety bound (optional, default 20000)
  time_budget_s    time budget in seconds (optional);
                   exceeding it, or the planned-cost
                   estimate exceeding it, is a warning in
                   result.timing, not an error
  strategy       {method: "grid"} (default; full Cartesian
                 grid, exponential in dimension) or
                 {method: "random", seed, samples, starts,
                 refine_evaluations} for high dimension:
                 center + Latin-hypercube samples from a
                 seeded PRNG, then coordinate pattern
                 refinement from the best `starts` distant
                 candidates, each capped at
                 refine_evaluations new evaluations (default
                 48/dimension). Total evaluations are bounded
                 by samples + starts*refine_evaluations, known
                 before running. seed default 1, starts
                 default 4; samples is required. Under random,
                 refine.rounds (default 3) counts step shrinks
                 after the declared step.

Result JSON on stdout. Exit: 0 feasible, 1 infeasible_in_grid
/ infeasible_in_samples, 2 spec/tool error. See SPEC.md
numeric search section."""


def main(argv):
    if len(argv) == 2 and argv[1] in ("-h", "--help"):
        print(USAGE)
        return 0
    if len(argv) != 2:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        with open(argv[1]) as f:
            spec = json.load(f)
        validate_spec(spec)
    except (OSError, ValueError) as e:
        print(json.dumps({"status": "error", "error": str(e)}))
        return 2
    scene_path = spec["scene"]
    if not os.path.isabs(scene_path):
        scene_path = os.path.join(ROOT, scene_path)
    result = run_search(spec, scene_path)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return {"feasible": 0, "infeasible_in_grid": 1,
            "infeasible_in_samples": 1}.get(result["status"], 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
