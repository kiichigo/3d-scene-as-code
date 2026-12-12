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
    "start_from_defaults": true      // optional (v1.43): also
                                     // evaluate the scene's
                                     // current parameter
                                     // defaults as a candidate
                                     // (and, under random, force
                                     // it as a refinement start)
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
PRNG. With "start_from_defaults" (v1.43, experiment 15
friction: re-searching from a baked pose had to rediscover
it, the random center being the range center) the scene's
current defaults -- read from the built executable's
--list-params, never re-typed in the declaration -- join as
one extra candidate (planned bound +1) and are forced as
the first refinement start; under grid the default point is
evaluated alongside the grid. A searched parameter with no
numeric default, or a default outside the declared range,
is a declaration error, not a silent clamp. The result
reports the default candidate's score as default_candidate,
so "did the search actually beat where we were" is a number.
The seed reproduces the exact candidate sequence on any
Python. The best `starts` mutually distant candidates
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

Evaluation path: compile once (dcc.py build, cached), then
evaluate candidates in one persistent --batch process
(v1.34): parameter assignments go in as stdin lines, named
outputs come back framed by "batch-end <rc>", shape emission
suppressed with --values-only (v1.25). Candidate lists the
strategy already knows (grid, samples, a refinement
neighborhood) are pipelined as one batch, so process startup
is paid once per search, not per candidate; per-evaluation
times in the timing report are then the batch wall time
amortized over its candidates. A runtime error inside a
candidate exits the batch process; the search restarts it and
re-runs the unanswered candidates one at a time to isolate
the erroring one, recording it as an evaluation error,
distinct from infeasible -- the same outcome the old
one-process-per-candidate path produced. "batch": false in
the spec selects that old path (kept for comparison and as a
fallback). Assert failures in a candidate do not abort the
search -- the scene's asserts pin the baked pose, and a
violating candidate still prints the named outputs the
search ranks by.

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

Silhouette objective (v1.36): an optional "silhouette"
declaration connects shape-difference measurement
(tools/silhouette.py) to the objective. The reference shape
is generated once (target_scene, default the searched
scene, at target_params over fixed_params), its orthographic
outline masks are rasterized in the declared frame, and each
candidate evaluation -- which then runs without
--values-only, since the shape itself is the measurement --
gets synthetic named outputs injected before scoring:
silhouette_iou (weighted mean over views), silhouette_loss
(1 - iou), silhouette_iou_<view> per view. Constraints and
objective terms read them like scene-published magnitudes,
so "match this reference outline" is an ordinary search:

    "silhouette": {
      "target_scene": "examples/search_silhouette_target.scene",
      "views": ["front", "side", "top"],
      "resolution": 96,
      "bounds": [[-1.15, 0, -0.8], [1.15, 1.35, 0.8]]
    },
    "objective": {"terms": [{"output": "silhouette_loss"}]}

With "surface": true (or {"depth_weight": w,
"normal_weight": w}) in the silhouette declaration (v1.37)
the visible surface is also rasterized per view and
depth_loss / normal_loss / surface_loss (weighted mean over
views) plus depth_mae_<view> / normal_angle_<view> /
surface_loss_<view> are injected: the interior difference
the outline cannot see (relief inside a frame has IoU 1).
Coverage stays silhouette_iou's measurement; compose both
in the objective when both matter. Per-group contributions
surface_contrib_<group> (v1.43; group path sanitized to
[A-Za-z0-9_], weighted mean over views, summing to
surface_loss) are injected too, so an objective can weight
one part's surface error -- or a constraint can cap it --
without the whole-shape mean diluting it. A group occluded
in every view contributes 0; groups must be stable across
candidates for an objective to read them.

bounds (the shared world frame) is required, not derived:
auto-fitting would normalize away the size/position error
being measured. The per-evaluation cost then includes
parsing the full shape output and rasterizing the candidate
(the timing report shows it); reference masks are computed
once. See SPEC.md silhouette section.
"""
import itertools
import json
import math
import os
import statistics
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import silhouette as silhouette_tool  # noqa: E402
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
    extra = 1 if spec.get("start_from_defaults") else 0
    return p["samples"] + extra \
        + p["starts"] * p["refine_evaluations"]


def scene_param_defaults(exe):
    """{name: float} of the scene's numeric parameter
    defaults, read from the built executable's --list-params
    (v1.43): the defaults live in the scene text, so the
    search declaration must not re-type them. bool/vec3
    parameters are omitted (not searchable axes)."""
    r = subprocess.run([exe, "--list-params"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise ValueError(
            f"--list-params failed (exit {r.returncode}): "
            f"{r.stderr.strip()[:200]}")
    defaults = {}
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "param" \
                and parts[2] in ("f32", "i32") \
                and parts[3] == "default":
            defaults[parts[1]] = float(parts[4])
    return defaults


def default_candidate_values(spec, names, exe):
    """The start_from_defaults point (v1.43) as a tuple in
    spec order. Strict: a searched parameter without a
    numeric scene default, or a default outside the declared
    search range, is a declaration error -- clamping would
    silently start somewhere the author did not declare."""
    defaults = scene_param_defaults(exe)
    values = []
    for n in names:
        if n not in defaults:
            raise ValueError(
                f"start_from_defaults: parameter {n!r} has no "
                "numeric scene default to start from")
        value = defaults[n]
        lo = spec["params"][n]["min"]
        hi = spec["params"][n]["max"]
        if not lo <= value <= hi:
            raise ValueError(
                f"start_from_defaults: default {n}={value} is "
                f"outside the declared range [{lo}, {hi}]; "
                "widen the range or drop the flag")
        values.append(value)
    return tuple(values)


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
    """Candidate evaluation, cached by parameter tuple.

    Batch mode (default, v1.34) keeps one --batch process
    alive and pipelines candidate lists through it; process
    mode ("batch": false) is the pre-v1.34 one-process-per-
    candidate path, kept for comparison/fallback. Both return
    the same result dicts; batch per-evaluation times are the
    batch wall time amortized over its new candidates."""

    def __init__(self, exe, fixed_params, t, batch=True,
                 values_only=True, augment=None):
        self.exe = exe
        self.fixed = fixed_params
        self.t = t
        self.batch = batch
        # silhouette search (v1.36) needs the shape output
        # itself, so values_only turns off and augment(text)
        # injects synthetic outputs (silhouette_iou/loss)
        # into each candidate before scoring
        self.values_only = values_only
        self.augment = augment
        self.cache = {}
        self.times = []
        self.processes = 0  # batch process starts (incl. restarts)
        self._proc = None

    # -- process mode (pre-v1.34) --
    def _evaluate_process(self, params):
        args = [self.exe]
        if self.values_only:
            args.append("--values-only")
        if self.t is not None:
            args += ["--time", repr(self.t)]
        merged = dict(self.fixed)
        merged.update(params)
        for name, value in merged.items():
            args += ["--param", f"{name}={value!r}"]
        start = time.perf_counter()
        r = subprocess.run(args, capture_output=True, text=True)
        self.times.append(time.perf_counter() - start)
        return self._result(r.stdout, r.returncode,
                            r.stderr.strip()[:200])

    def _result(self, text, rc, stderr_note=""):
        assert_failures = text.count("assert FAIL") + \
            text.count("require FAIL")
        try:
            outputs = parse_named_outputs(text)
            error = None
            if self.augment is not None and rc in (0, 1):
                extra = self.augment(text)
                clash = sorted(set(extra) & set(outputs))
                if clash:
                    raise ValueError(
                        f"scene publishes {clash}, which the "
                        "shape-difference measurement also "
                        "injects; "
                        "rename the scene output")
                outputs.update(extra)
        except ValueError as e:
            outputs, error = {}, str(e)
        if error is None and rc not in (0, 1):
            error = f"exit {rc}" + (f": {stderr_note}"
                                    if stderr_note else "")
        return {"outputs": outputs,
                "assert_failures": assert_failures,
                "error": error}

    # -- batch mode (v1.34) --
    def _start_batch(self):
        args = [self.exe]
        if self.values_only:
            args.append("--values-only")
        args.append("--batch")
        if self.t is not None:
            args += ["--time", repr(self.t)]
        for name, value in self.fixed.items():
            args += ["--param", f"{name}={value!r}"]
        # stderr to DEVNULL: a rejected parameter's reason is
        # on stderr, but an unread pipe could deadlock a long
        # search; the batch-end 2 code carries the outcome
        self._proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True)
        self.processes += 1

    def close(self):
        if self._proc is not None:
            try:
                self._proc.stdin.close()
                self._proc.wait(timeout=5)
            except Exception:
                self._proc.kill()
            self._proc = None

    def _batch_round(self, params_list):
        """Pipeline one candidate list through the batch
        process. Returns (results, unanswered): results aligned
        with the answered prefix, unanswered the remaining
        params when the process died mid-batch (runtime error
        inside a candidate exits it without a batch-end line)."""
        if self._proc is None or self._proc.poll() is not None:
            self._start_batch()
        proc = self._proc
        requests = [" ".join(f"{name}={value!r}"
                             for name, value in params) + "\n"
                    for params in params_list]

        def writer():
            try:
                for req in requests:
                    proc.stdin.write(req)
                proc.stdin.flush()
            except (BrokenPipeError, ValueError):
                pass

        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        results = []
        lines = []
        while len(results) < len(params_list):
            line = proc.stdout.readline()
            if not line:  # EOF: process died mid-batch
                break
            if line.startswith("batch-end "):
                rc = int(line.split()[1])
                note = ("parameter rejected" if rc == 2 else "")
                results.append(self._result("".join(lines), rc,
                                            note))
                lines = []
            else:
                lines.append(line)
        thread.join(timeout=5)
        if len(results) < len(params_list):
            # isolate the erroring candidate: the caller
            # re-runs the unanswered tail one at a time
            self.close()
            return results, params_list[len(results):]
        return results, []

    def _evaluate_batch(self, params_list):
        """Results aligned with params_list (all uncached).
        A mid-batch death re-runs the unanswered tail singly;
        a candidate that kills a fresh process on its own is
        an evaluation error, exactly as in process mode."""
        results, unanswered = self._batch_round(params_list)
        while unanswered:
            single, rest = self._batch_round(unanswered[:1])
            if single:
                results.extend(single)
                unanswered = unanswered[1:]
            else:
                results.append({
                    "outputs": {}, "assert_failures": 0,
                    "error": "exit 1: runtime error during "
                             "evaluation (batch process died)"})
                unanswered = unanswered[1:]
        return results

    def evaluate_many(self, params_list):
        """params_list: list of tuples of (name, value) in spec
        order. Returns aligned result dicts, using the cache
        for repeats and evaluating the rest in one batch."""
        results = [None] * len(params_list)
        todo = []
        for i, params in enumerate(params_list):
            key = tuple(v for _, v in params)
            if key in self.cache:
                results[i] = self.cache[key]
            else:
                todo.append(i)
        if todo:
            start = time.perf_counter()
            if self.batch:
                fresh = self._evaluate_batch(
                    [params_list[i] for i in todo])
            else:
                fresh = [self._evaluate_process(params_list[i])
                         for i in todo]
            if self.batch:
                # amortized per-candidate cost of this batch
                per = (time.perf_counter() - start) / len(todo)
                self.times.extend([per] * len(todo))
            for i, result in zip(todo, fresh):
                key = tuple(v for _, v in params_list[i])
                self.cache[key] = result
                results[i] = result
        return results

    def evaluate(self, params):
        """params: tuple of (name, value) in spec order."""
        return self.evaluate_many([params])[0]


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
        "evaluation_mode": "batch" if evaluator.batch
                           else "process",
        "batch_processes": evaluator.processes,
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


def run_random(spec, names, evaluator, candidates, consider,
               consider_many, default_values=None):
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
    samples = lhs_samples(spec, names, p["samples"], p["seed"])
    if default_values is not None:
        # v1.43: the baked pose joins as one extra candidate
        # (planned bound accounts for it) and is forced as
        # the first refinement start below
        samples = [default_values] + samples
    for i in range(0, len(samples), 512):
        consider_many(samples[i:i + 512])
    sample_evals = len(evaluator.cache)
    default_cand = None
    if default_values is not None:
        for cand in candidates:
            if tuple(cand["params"][n] for n in names) \
                    == default_values:
                default_cand = cand
                break
    if candidates and default_cand is not None:
        rest = [c for c in candidates if c is not default_cand]
        starts = [default_cand] + (
            pick_starts(rest, spec, names, p["starts"] - 1)
            if rest and p["starts"] > 1 else [])
    else:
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
                # one sweep's neighbors as a single batch
                # (v1.34); truncation keeps the per-start
                # budget exact -- cached points are free,
                # new ones stop at the remaining budget, in
                # the same order the sequential form walked
                neighbors = []
                new_count = 0
                queued = set()
                for i, n in enumerate(names):
                    lo = spec["params"][n]["min"]
                    hi = spec["params"][n]["max"]
                    for d in (-1.0, 1.0):
                        values = list(center)
                        values[i] = min(hi, max(
                            lo, center[i] + d * steps[i]))
                        key = tuple(values)
                        if key not in evaluator.cache \
                                and key not in queued:
                            if spent + new_count >= \
                                    p["refine_evaluations"]:
                                continue
                            new_count += 1
                            queued.add(key)
                        neighbors.append(key)
                before = len(evaluator.cache)
                for cand in consider_many(neighbors):
                    if cand is not None and \
                            rank_key(cand) < rank_key(best):
                        best = cand
                spent += len(evaluator.cache) - before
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
                     "start_from_defaults":
                         default_values is not None,
                     "planned_max_evaluations":
                         planned_random_evaluations(spec, dim)},
        "default_candidate": default_cand,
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


def silhouette_setup(spec, scene_path, exe, build=True):
    """Prepare the silhouette objective (v1.36): build and
    evaluate the reference shape once, rasterize its outline
    masks, and return (augment, info) where augment(text)
    maps a candidate's full numeric output to the synthetic
    outputs silhouette_iou / silhouette_loss /
    silhouette_iou_<view>. Raises ValueError with a clean
    message on setup failure (the caller turns it into a
    status error result)."""
    decl = spec["silhouette"]
    views = silhouette_tool.resolve_views(decl["views"])
    bounds = decl["bounds"]
    resolution = decl.get("resolution", 96)
    target_scene = decl.get("target_scene", spec["scene"])
    target_path = target_scene
    if not os.path.isabs(target_path):
        target_path = os.path.join(ROOT, target_path)
    start = time.perf_counter()
    target_exe = exe
    if os.path.abspath(target_path) != \
            os.path.abspath(scene_path):
        stem = os.path.splitext(
            os.path.basename(target_path))[0]
        target_exe = os.path.join(
            ROOT, "build", stem + "_silhouette_target")
        if build:
            r = subprocess.run(
                [sys.executable,
                 os.path.join(ROOT, "dcc.py"), "build",
                 target_path, "-o", target_exe],
                capture_output=True, text=True, cwd=ROOT)
            if r.returncode != 0:
                raise ValueError(
                    "silhouette target build failed: "
                    f"{r.stderr.strip()[:400]}")
    params = dict(spec.get("fixed_params", {}))
    params.update(decl.get("target_params", {}))
    args = [target_exe]
    if spec.get("time") is not None:
        args += ["--time", repr(spec["time"])]
    for name, value in params.items():
        args += ["--param", f"{name}={value!r}"]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode not in (0, 1):
        raise ValueError(
            "silhouette target evaluation failed "
            f"(exit {r.returncode}): "
            f"{r.stderr.strip()[:400]}")
    ref_tris = silhouette_tool.triangles_from_output(r.stdout)
    if len(ref_tris) == 0:
        raise ValueError(
            "silhouette target produced no triangles "
            "(splats are not rasterized)")
    surface_decl = decl.get("surface", False)
    surface = bool(surface_decl)
    depth_weight = normal_weight = 1.0
    if isinstance(surface_decl, dict):
        depth_weight = float(surface_decl.get(
            "depth_weight", 1.0))
        normal_weight = float(surface_decl.get(
            "normal_weight", 1.0))
    extent = max(bounds[1][i] - bounds[0][i] for i in range(3))
    ref_masks = {}
    ref_surfaces = {}
    for view in views:
        if surface:
            ref_s = silhouette_tool.rasterize_surface(
                ref_tris, view["azimuth"], view["elevation"],
                bounds, resolution)
            ref_surfaces[view["name"]] = ref_s
            ref_masks[view["name"]] = ref_s["mask"]
        else:
            ref_masks[view["name"]] = \
                silhouette_tool.rasterize(
                    ref_tris, view["azimuth"],
                    view["elevation"], bounds, resolution)
    setup_s = time.perf_counter() - start

    def augment(text):
        cand_tris, cand_groups = \
            silhouette_tool.triangles_and_groups_from_output(
                text)
        if len(cand_tris) == 0:
            raise ValueError(
                "candidate produced no triangles for the "
                "silhouette measurement")
        outputs = {}
        weighted = 0.0
        weight_sum = 0.0
        depth_w = normal_w = surface_w = 0.0
        contrib_w = {}
        for view in views:
            if surface:
                cand_s = silhouette_tool.rasterize_surface(
                    cand_tris, view["azimuth"],
                    view["elevation"], bounds, resolution,
                    groups=cand_groups)
                cand_mask = cand_s["mask"]
            else:
                cand_mask = silhouette_tool.rasterize(
                    cand_tris, view["azimuth"],
                    view["elevation"], bounds, resolution)
            metrics = silhouette_tool.mask_metrics(
                ref_masks[view["name"]], cand_mask)
            outputs[f"silhouette_iou_{view['name']}"] = \
                metrics["iou"]
            weighted += view["weight"] * metrics["iou"]
            weight_sum += view["weight"]
            if surface:
                sm = silhouette_tool.surface_metrics(
                    ref_surfaces[view["name"]], cand_s,
                    extent, depth_weight, normal_weight)
                name = view["name"]
                outputs[f"surface_loss_{name}"] = \
                    sm["surface_loss"]
                # magnitudes are None with no overlap; inject
                # the frame extent / 180 deg as the readable
                # worst case so constraints stay numeric
                outputs[f"depth_mae_{name}"] = (
                    sm["depth_mae"] if sm["depth_mae"]
                    is not None else extent)
                outputs[f"normal_angle_{name}"] = (
                    sm["normal_angle_mean_deg"]
                    if sm["normal_angle_mean_deg"] is not None
                    else 180.0)
                depth_w += view["weight"] * sm["depth_loss"]
                normal_w += view["weight"] * sm["normal_loss"]
                surface_w += view["weight"] \
                    * sm["surface_loss"]
                # per-group contribution (v1.43), aggregated
                # below into surface_contrib_<group>
                for row in silhouette_tool \
                        .surface_group_metrics(
                            ref_surfaces[view["name"]],
                            cand_s, extent,
                            depth_weight, normal_weight):
                    contrib_w[row["group"]] = \
                        contrib_w.get(row["group"], 0.0) \
                        + view["weight"] * row["contribution"]
        iou = weighted / weight_sum
        outputs["silhouette_iou"] = iou
        outputs["silhouette_loss"] = 1.0 - iou
        if surface:
            outputs["depth_loss"] = depth_w / weight_sum
            outputs["normal_loss"] = normal_w / weight_sum
            outputs["surface_loss"] = surface_w / weight_sum
            seen_names = {}
            for group, total in contrib_w.items():
                suffix = "".join(
                    c if c.isalnum() or c == "_" else "_"
                    for c in group)
                if suffix in seen_names:
                    raise ValueError(
                        f"provenance groups {seen_names[suffix]!r} "
                        f"and {group!r} sanitize to the same "
                        f"surface_contrib_{suffix} output; "
                        "rename one group")
                seen_names[suffix] = group
                outputs[f"surface_contrib_{suffix}"] = \
                    total / weight_sum
        return outputs

    info = {
        "target_scene": target_scene,
        "views": [v["name"] for v in views],
        "resolution": resolution,
        "bounds": bounds,
        "reference_triangles": int(len(ref_tris)),
        "setup_s": setup_s,
    }
    if surface:
        info["surface"] = {"depth_weight": depth_weight,
                           "normal_weight": normal_weight}
    return augment, info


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
        planned = grid_size + (
            1 if spec.get("start_from_defaults") else 0)
        planned_is_max = False
        if planned > max_evals:
            return {"status": "error",
                    "error": f"grid of {planned} exceeds "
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

    default_values = None
    if spec.get("start_from_defaults"):
        try:
            default_values = default_candidate_values(
                spec, names, exe)
        except ValueError as e:
            return {"status": "error", "error": str(e)}
    augment = None
    silhouette_info = None
    if "silhouette" in spec:
        try:
            augment, silhouette_info = silhouette_setup(
                spec, scene_path, exe, build=build)
        except ValueError as e:
            return {"status": "error", "error": str(e)}
    evaluator = Evaluator(exe, spec.get("fixed_params", {}),
                          spec.get("time"),
                          batch=spec.get("batch", True),
                          values_only=augment is None,
                          augment=augment)
    candidates = []
    seen = set()
    cand_by_key = {}
    errors = 0

    def consider_many(values_list):
        """Evaluate a candidate list in one batch (v1.34) and
        score each in order; returns aligned candidates (None
        for an errored point). Already-seen points hand back
        their candidate without recounting."""
        nonlocal errors
        fresh = []
        for values in values_list:
            key = tuple(values)
            if key not in seen:
                seen.add(key)
                fresh.append(key)
        if fresh:
            results = evaluator.evaluate_many(
                [tuple(zip(names, key)) for key in fresh])
            for key, result in zip(fresh, results):
                if result["error"] is not None:
                    errors += 1
                    continue
                scored = score(spec, result["outputs"])
                if scored is None:
                    errors += 1
                    continue
                total, objective, rows = scored
                cand = {"params": dict(zip(names, key)),
                        "objective": objective,
                        "total_violation": total,
                        "constraints": rows,
                        "assert_failures":
                            result["assert_failures"]}
                candidates.append(cand)
                cand_by_key[key] = cand
        return [cand_by_key.get(tuple(values))
                for values in values_list]

    def consider(values):
        return consider_many([values])[0]

    if method == "random":
        result = run_random(spec, names, evaluator, candidates,
                            consider, consider_many,
                            default_values=default_values)
        evaluator.close()
        result["timing"] = timing_dict(
            spec, evaluator, compile_s,
            time.perf_counter() - total_start, planned,
            planned_is_max)
        if silhouette_info is not None:
            result["silhouette"] = silhouette_info
        return result
    start = time.perf_counter()
    default_cand = None
    if default_values is not None:
        # v1.43: the baked pose is scored alongside the grid
        # (and refinement then walks from it when it is the
        # incumbent); grid_evaluations counts only the new
        # evaluations the grid phase itself spent
        default_cand = consider(default_values)
    before_grid = len(evaluator.cache)
    chunk = []
    for values in itertools.product(*axes):
        chunk.append(values)
        if len(chunk) >= 512:
            consider_many(chunk)
            chunk = []
    if chunk:
        consider_many(chunk)
    grid_evals = len(evaluator.cache) - before_grid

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
            # neighborhood as one batch (v1.34), truncated so
            # new evaluations stop exactly at max_evaluations
            neighborhood = []
            new_count = 0
            queued = set()
            for values in itertools.product(*refine_axes):
                if values not in evaluator.cache \
                        and values not in queued:
                    if len(evaluator.cache) + new_count \
                            >= max_evals:
                        break
                    new_count += 1
                    queued.add(values)
                neighborhood.append(values)
            consider_many(neighborhood)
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
    evaluator.close()

    if not candidates:
        result = {"status": "error",
                  "error": "no candidate produced the named "
                           "outputs the spec reads (check "
                           "output names)",
                  "evaluations": len(evaluator.cache),
                  "evaluation_errors": errors,
                  "timing": timing_dict(
                      spec, evaluator, compile_s,
                      time.perf_counter() - total_start,
                      planned, planned_is_max)}
        if silhouette_info is not None:
            result["silhouette"] = silhouette_info
        return result
    candidates.sort(key=rank_key)
    best = candidates[0]
    feasible = best["total_violation"] == 0.0
    result = {
        "timing": timing_dict(
            spec, evaluator, compile_s,
            time.perf_counter() - total_start, planned,
            planned_is_max),
        "status": "feasible" if feasible else "infeasible_in_grid",
        "scene": spec["scene"],
        "default_candidate": default_cand,
        "best": best,
        "top": candidates[:5],
        "evaluations": len(evaluator.cache),
        "grid_evaluations": grid_evals,
        "refine_evaluations": len(evaluator.cache)
                              - before_grid - grid_evals,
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
    if silhouette_info is not None:
        result["silhouette"] = silhouette_info
    return result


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
                       "time_budget_s", "batch", "silhouette",
                       "start_from_defaults"),
                "spec")
    if "batch" in spec and not isinstance(spec["batch"], bool):
        raise ValueError("batch must be a boolean")
    if "start_from_defaults" in spec and not isinstance(
            spec["start_from_defaults"], bool):
        raise ValueError(
            "start_from_defaults must be a boolean")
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
    if "silhouette" in spec:
        decl = spec["silhouette"]
        _check_keys(decl, ("target_scene", "target_params",
                           "views", "resolution", "bounds",
                           "surface"),
                    "silhouette")
        surface_decl = decl.get("surface", False)
        if isinstance(surface_decl, dict):
            _check_keys(surface_decl,
                        ("depth_weight", "normal_weight"),
                        "silhouette.surface")
            for key in ("depth_weight", "normal_weight"):
                if key in surface_decl and (
                        not _is_number(surface_decl[key])
                        or surface_decl[key] < 0):
                    raise ValueError(
                        f"silhouette.surface.{key} must be a "
                        f"finite number >= 0")
            if surface_decl.get("depth_weight", 1.0) == 0 \
                    and surface_decl.get(
                        "normal_weight", 1.0) == 0:
                raise ValueError(
                    "silhouette.surface weights must not "
                    "both be 0")
        elif not isinstance(surface_decl, bool):
            raise ValueError(
                "silhouette.surface must be true/false or "
                "{depth_weight, normal_weight}")
        if "target_scene" in decl and (
                not isinstance(decl["target_scene"], str)
                or not decl["target_scene"]):
            raise ValueError(
                "silhouette.target_scene must be a non-empty "
                "string")
        target_params = decl.get("target_params", {})
        if not isinstance(target_params, dict) or not all(
                _is_number(v) for v in target_params.values()):
            raise ValueError(
                "silhouette.target_params must be an object "
                "of finite numbers")
        if "views" not in decl \
                or not isinstance(decl["views"], list):
            raise ValueError(
                "silhouette.views must be a list of view "
                "names or {name, azimuth, elevation, weight}")
        # resolve now so a malformed view is a declaration
        # error, not a mid-search surprise
        silhouette_tool.resolve_views(decl["views"])
        resolution = decl.get("resolution", 96)
        if not isinstance(resolution, int) \
                or isinstance(resolution, bool) \
                or not 8 <= resolution <= 512:
            raise ValueError(
                "silhouette.resolution must be an int in "
                "[8, 512]")
        bounds = decl.get("bounds")
        if not isinstance(bounds, list) or len(bounds) != 2 \
                or any(not isinstance(corner, list)
                       or len(corner) != 3
                       or not all(_is_number(v)
                                  for v in corner)
                       for corner in bounds) \
                or any(bounds[0][i] >= bounds[1][i]
                       for i in range(3)):
            raise ValueError(
                "silhouette.bounds is required and must be "
                "[[minx,miny,minz],[maxx,maxy,maxz]] with "
                "min < max per axis (the shared frame is the "
                "author's declaration, not derived)")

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
  batch            evaluate candidates in one persistent
                   --batch process (optional, default true;
                   false = one process per candidate, the
                   pre-v1.34 path, same results)
  time_budget_s    time budget in seconds (optional);
                   exceeding it, or the planned-cost
                   estimate exceeding it, is a warning in
                   result.timing, not an error
  start_from_defaults
                   also evaluate the scene's current
                   parameter defaults (read via --list-params)
                   as a candidate (optional, default false,
                   v1.43); under random it is forced as the
                   first refinement start, under grid it is
                   scored alongside the grid. Planned bound
                   +1. A default outside the declared range
                   is an error. The result reports its score
                   as default_candidate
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
  silhouette     {target_scene, target_params, views,
                 resolution, bounds, surface?}
                 shape-difference
                 objective (optional, v1.36): the reference
                 shape's orthographic outline masks are
                 rasterized once in the declared bounds
                 frame, each candidate is rasterized too,
                 and silhouette_iou / silhouette_loss /
                 silhouette_iou_<view> are injected as
                 synthetic named outputs for constraints
                 and objective terms. views are names
                 (front side back left top bottom) or
                 {name, azimuth, elevation, weight};
                 resolution defaults to 96; bounds is
                 required. Candidate evaluation then reads
                 the full shape output, not --values-only.
                 surface: true (or {depth_weight,
                 normal_weight}) additionally injects
                 depth_loss / normal_loss / surface_loss
                 and per-view depth_mae_<view> /
                 normal_angle_<view> / surface_loss_<view>
                 from visible-surface depth/normal maps
                 (v1.37, the interior difference), plus
                 surface_contrib_<group> per candidate
                 provenance group (v1.43; path sanitized to
                 [A-Za-z0-9_], contributions sum to
                 surface_loss).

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
