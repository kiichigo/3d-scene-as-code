#!/usr/bin/env python3
"""Tests for the --check-overlap CLI diagnostic (v0.17, path
grouping v0.36).

Runs dcc.py on the room examples: the clean room reports no
overlapping group pairs once floor/wall/rug are ignored and eps
filters intentional furniture joints; the clash room names the
desk/chair shape groups involved. Also checks the ignore list and
eps actually change the report, and that the language-side assert
in the clash scene still fails (nonzero exit).

Path grouping (--overlap-by-path <depth>, v0.36): groups are
provenance-path prefixes, so internal joints (same group both
sides) separate from cross-part collisions. The cafe experiment
reports internal-only findings at the default eps (shape-name
grouping needed --overlap-eps 0.03 to claim no interference);
the clash room names the colliding part pair exactly.

Geometry targets and vacuous checks (v0.96): emitted geometry is
scanned too -- one element per connected component within a
provenance-path group -- so the experiment-9 kids room, which
outputs only baked geometry, reports internal joints and cross
0 instead of the old vacuous groups 0 / cross 0. A check that
compares nothing (splats only, everything ignored, a single
element) reports no-targets and exits 2 rather than passing.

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


def run_path(scene, extra=()):
    # --overlap-by-path implies --check-overlap; scene is a path
    # relative to the project root
    r = subprocess.run(
        [sys.executable, os.path.join(ROOT, "dcc.py"), "run",
         os.path.join(ROOT, scene)] + list(extra),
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

    # path grouping on the cafe (v0.36): at the default eps, all
    # findings are internal joints (chairs/stools/shelf), zero
    # cross-part collisions -- no eps fudge needed
    r = run_path("experiments/exp_d_cafe.scene",
                 ["--overlap-by-path", "3",
                  "--overlap-ignore", "floor,wall"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "grouping path-depth 3" in r.stdout
    assert "(internal 10, cross 0)" in r.stdout
    assert "overlap cafe/chairs/chair1 cafe/chairs/chair1" in r.stdout
    checks += 1

    # path grouping on the clash room: the one cross finding names
    # the colliding parts exactly (desk vs chairs/chair1)
    r = run_path("examples/room_clash.scene",
                 ["--overlap-by-path", "2",
                  "--overlap-ignore", "floor,wall,rug"])
    assert r.returncode != 0, r.stdout + r.stderr
    assert "overlap desk chairs/chair1 pairs 5" in r.stdout
    assert "(internal 4, cross 1)" in r.stdout
    checks += 1

    # wall example: internal joints only, no cross collisions;
    # ignoring by group key also works
    r = run_path("examples/wall.scene",
                 ["--overlap-by-path", "2",
                  "--overlap-ignore", "floor"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "(internal 2, cross 0)" in r.stdout
    r = run_path("examples/wall.scene",
                 ["--overlap-by-path", "2",
                  "--overlap-ignore", "floor,desk,chairs/chair1"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "(internal 0, cross 0)" in r.stdout
    checks += 1

    # invalid depth is a clean error, not a traceback
    r = run_path("examples/wall.scene", ["--overlap-by-path", "0"])
    assert r.returncode == 2, r.stdout + r.stderr
    assert "positive integer depth" in r.stderr
    assert "Traceback" not in r.stderr
    checks += 1

    # geometry-only scene (v0.96): the kids room outputs one baked
    # geometry and no instances; path groups split into connected
    # components recover element granularity, so cross-part
    # interference is 0 with only internal joints reported --
    # where v0.95 reported groups 0 / cross 0 having checked
    # nothing
    r = run_path("experiments/exp_j_kids_room.scene",
                 ["--overlap-by-path", "2",
                  "--overlap-ignore", "floor,wall,glass,rug"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "overlap-check groups 8 elements 138" in r.stdout
    assert "(internal 7, cross 0)" in r.stdout
    checks += 1

    # geometry paths example: merged furniture geometry, internal
    # joints only at path depth 2
    r = run_path("examples/geometry_paths.scene",
                 ["--overlap-by-path", "2"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "(internal 3, cross 0)" in r.stdout
    checks += 1

    # vacuous check (v0.96): splats are not scanned, so a
    # splats-only scene has no targets -- reported as no-targets
    # with a nonzero exit, not a clean 0
    r = run("splats.scene")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "overlap-check result no-targets" in r.stdout
    assert "splats-unchecked" in r.stdout
    assert "vacuous pass" in r.stderr
    checks += 1

    # vacuous by ignore list / single element: nothing compared
    # is a failed check even though the scene itself passes
    r = run("hello.scene", ["--overlap-ignore", "root,child"])
    assert r.returncode == 2, r.stdout + r.stderr
    assert "result no-targets" in r.stdout
    assert "0 element(s) after ignore" in r.stdout
    r = run("hello.scene", ["--overlap-ignore", "child"])
    assert r.returncode == 2, r.stdout + r.stderr
    assert "1 element(s) after ignore" in r.stdout
    checks += 1

    print(f"test_overlap_cli: {checks} checks passed")


if __name__ == "__main__":
    main()
