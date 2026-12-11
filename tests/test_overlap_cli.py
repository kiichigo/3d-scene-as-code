#!/usr/bin/env python3
"""Tests for the --check-overlap CLI diagnostic (v0.17).

Runs dcc.py on the room examples: the clean room reports no
overlapping group pairs once floor/wall/rug are ignored and eps
filters intentional furniture joints; the clash room names the
desk/chair shape groups involved. Also checks the ignore list and
eps actually change the report, and that the language-side assert
in the clash scene still fails (nonzero exit).

Run: python3 tests/test_overlap_cli.py
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(scene, extra=()):
    r = subprocess.run(
        [sys.executable, os.path.join(ROOT, "dcc.py"), "run",
         os.path.join(ROOT, "examples", scene),
         "--check-overlap"] + list(extra),
        capture_output=True, text=True, cwd=ROOT)
    return r


def main():
    checks = 0
    ignore_eps = ["--overlap-ignore", "floor,wall,rug",
                  "--overlap-eps", "0.03"]

    # clean room: no findings, exit 0
    r = run("room.scene", ignore_eps)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "overlap-check result 0 overlapping group pair(s)" in r.stdout
    assert "\noverlap " not in r.stdout
    checks += 1

    # without ignore/eps, intentional joints and rug contact appear
    r = run("room.scene")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "overlap seat leg" in r.stdout
    assert "overlap rug leg" in r.stdout
    checks += 1

    # clash room: assert fails (nonzero exit) and the report names
    # the desk/chair groups with magnitudes
    r = run("room_clash.scene", ignore_eps)
    assert r.returncode != 0, r.stdout + r.stderr
    assert 'assert FAIL "desk vs chairs: no interference"' in r.stdout
    assert "overlap desk_top back_post pairs 2" in r.stdout
    assert "overlap desk_drawer back_post pairs 1" in r.stdout
    checks += 1

    print(f"test_overlap_cli: {checks} checks passed")


if __name__ == "__main__":
    main()
