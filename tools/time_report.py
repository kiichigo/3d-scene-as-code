"""Shared time reporting for the authoring tools (v1.31).

Why: the primary author is an LLM. It does not get impatient
waiting, which also means it can repeat an abnormally slow
operation many times without noticing. So every major tool
reports how long it took, in a machine-readable form, on
stderr (stdout stays byte-compatible: scene numeric output,
result JSON, and "wrote ..." lines are unchanged).

Format: one line

    time-report {"tool": "render", "total_s": 1.234,
                 "phases_s": {"scene_eval": 0.31, "render": 0.9},
                 "budget_s": 60.0, "warnings": [...]}

`budget_s` comes from a --time-budget flag or the
DCC_TIME_BUDGET_S environment variable (flag wins). Warnings
are objects with a `kind`:

  budget_exceeded   total_s > budget_s (ratio included)
  estimate_exceeded a planned-cost estimate (search) exceeds
                    the budget -- the "would have" form, so the
                    next run can shrink before spending
  long_operation    no budget declared and total_s passed
                    LONG_OPERATION_S; a notice, not an error

Warnings never change the exit code: the work already
happened, and failing it after the fact would only invite a
retry that spends the time again. They exist so the author
notices before repeating.
"""
import json
import os
import sys
import time

LONG_OPERATION_S = 60.0
BUDGET_ENV = "DCC_TIME_BUDGET_S"


def format_s(seconds):
    """Human form for the occasional speed boast: 12ms, 1.23s,
    2m05s, 1h03m."""
    if seconds < 1.0:
        return f"{seconds * 1000:.0f}ms"
    if seconds < 60.0:
        return f"{seconds:.2f}s"
    minutes, sec = divmod(seconds, 60.0)
    if minutes < 60:
        return f"{int(minutes)}m{sec:04.1f}s"
    hours, minutes = divmod(minutes, 60.0)
    return f"{int(hours)}h{int(minutes):02d}m"


def env_budget():
    raw = os.environ.get(BUDGET_ENV)
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def extract_budget(argv):
    """Pull --time-budget <seconds> out of a manually parsed
    argv. Returns (budget_s_or_None, argv_without_flag).
    Raises ValueError on a malformed value."""
    argv = list(argv)
    budget = None
    while "--time-budget" in argv:
        i = argv.index("--time-budget")
        if i + 1 >= len(argv):
            raise ValueError("--time-budget needs a value in seconds")
        try:
            budget = float(argv[i + 1])
        except ValueError:
            raise ValueError(
                f"--time-budget expects seconds, got {argv[i + 1]!r}")
        if budget <= 0:
            raise ValueError("--time-budget must be positive")
        del argv[i:i + 2]
    if budget is None:
        budget = env_budget()
    return budget, argv


def warnings_for(total_s, budget_s=None, estimate_s=None):
    warnings = []
    if budget_s is not None:
        if estimate_s is not None and estimate_s > budget_s:
            warnings.append({
                "kind": "estimate_exceeded",
                "estimate_s": estimate_s,
                "budget_s": budget_s,
                "ratio": estimate_s / budget_s,
            })
        if total_s > budget_s:
            warnings.append({
                "kind": "budget_exceeded",
                "total_s": total_s,
                "budget_s": budget_s,
                "ratio": total_s / budget_s,
            })
    elif total_s > LONG_OPERATION_S:
        warnings.append({
            "kind": "long_operation",
            "total_s": total_s,
            "threshold_s": LONG_OPERATION_S,
        })
    return warnings


def report_dict(tool, phases_s, budget_s=None, extra=None,
                estimate_s=None):
    total = sum(phases_s.values())
    report = {
        "tool": tool,
        "total_s": total,
        "total": format_s(total),
        "phases_s": dict(phases_s),
    }
    if budget_s is not None:
        report["budget_s"] = budget_s
    if estimate_s is not None:
        report["estimate_s"] = estimate_s
    report["warnings"] = warnings_for(total, budget_s, estimate_s)
    if extra:
        report.update(extra)
    return report


def emit(tool, phases_s, budget_s=None, extra=None,
         estimate_s=None, stream=None):
    report = report_dict(tool, phases_s, budget_s, extra,
                         estimate_s)
    print("time-report " + json.dumps(report, ensure_ascii=False),
          file=stream or sys.stderr)
    return report


class Timer:
    """Phase timer: `with timer.phase("render"): ...` or
    timer.mark("compile") to close the current phase."""

    def __init__(self):
        self.phases = {}
        self._start = time.perf_counter()
        self._last = self._start

    def mark(self, name):
        now = time.perf_counter()
        self.phases[name] = self.phases.get(name, 0.0) \
            + (now - self._last)
        self._last = now

    def elapsed(self):
        return time.perf_counter() - self._start
