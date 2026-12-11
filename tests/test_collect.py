#!/usr/bin/env python3
"""Correctness tests for collect accumulation (v0.33).

collect used to merge per iteration (quadratic copy volume and
arena memory; flat collect of 16000 parts was OOM-killed). It now
appends into a collect-internal accumulator with geometric growth.
These tests pin the semantics that must not change: element order,
counts, bounds, geometry face rebasing, and byte-identical output
versus the same set built with explicit + merges. Performance
itself is measured by tools/bench.py, not asserted here (timing
asserts would be flaky).

Run: python3 tests/test_collect.py
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run_scene(src, td, name):
    path = os.path.join(td, name)
    with open(path, "w") as f:
        f.write(src)
    r = subprocess.run(
        [sys.executable, os.path.join(ROOT, "dcc.py"), "run", path],
        capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "assert FAIL" not in r.stdout, r.stdout
    return r.stdout


def main():
    checks = 0
    with tempfile.TemporaryDirectory() as td:
        # collect output is byte-identical to explicit merges,
        # including order (provenance paths included)
        collect_src = """
scene {
  let parts = collect i in range(5.0) {
    instances_prefix(
      instances_one("box",
        mat4_translation(vec3(i, 0.0, 0.0))
          * mat4_scale(vec3(0.5, 0.5, 0.5))),
      "cell")
  };
  instance parts;
}
"""
        merge_src = """
compound cell(i: f32) -> (parts: instances) {
  return instances_prefix(
    instances_one("box",
      mat4_translation(vec3(i, 0.0, 0.0))
        * mat4_scale(vec3(0.5, 0.5, 0.5))),
    "cell");
}
scene {
  instance cell(0.0).parts + cell(1.0).parts + cell(2.0).parts
    + cell(3.0).parts + cell(4.0).parts;
}
"""
        a = run_scene(collect_src, td, "collect.scene")
        b = run_scene(merge_src, td, "merge.scene")
        assert a == b, f"collect vs merge differ:\n{a}\n---\n{b}"
        checks += 1

        # large flat collect: count, order (bounds), shape counts
        out = run_scene("""
scene {
  let parts = collect i in range(20000.0) {
    instances_one("box",
      mat4_translation(vec3(i, 0.0, 0.0))
        * mat4_scale(vec3(0.5, 0.5, 0.5)))
  };
  assert "count" instances_count(parts) == 20000.0;
  assert "shape count" instances_count_shape(parts, "box") == 20000.0;
  assert "bounds max x"
    abs(instances_bounds_max(parts).x - 19999.25) < 0.01;
  assert "bounds min x"
    abs(instances_bounds_min(parts).x + 0.25) < 0.01;
  output instances_count(parts);
}
""", td, "large.scene")
        assert "output f32 20000" in out, out
        checks += 1

        # nested collect with multi-part bodies (rows of chairs
        # would need lib; here 3-part bodies)
        out = run_scene("""
compound trio(x: f32, z: f32) -> (parts: instances) {
  let a = instances_one("a", mat4_translation(vec3(x, 0.0, z)));
  let b = instances_one("b", mat4_translation(vec3(x, 1.0, z)));
  let c = instances_one("c", mat4_translation(vec3(x, 2.0, z)));
  return a + b + c;
}
scene {
  let grid = collect row in range(30.0) {
    collect col in range(30.0) { trio(col, row).parts }
  };
  assert "count" instances_count(grid) == 2700.0;
  assert "a count" instances_count_shape(grid, "a") == 900.0;
  output instances_count(grid);
}
""", td, "nested.scene")
        assert "output f32 2700" in out, out
        checks += 1

        # geometry collect: face indices rebased, weld still closes
        out = run_scene("""
scene {
  let bands = collect i in range(8.0) {
    geometry_lathe_band(0.5, 0.5, i * 0.25, (i + 1.0) * 0.25, 16.0)
  };
  let capped = bands
    + mat4_rotation_x(pi) * geometry_disc(0.5, 16.0)
    + mat4_translation(vec3(0.0, 2.0, 0.0))
      * geometry_disc(0.5, 16.0);
  let solid = geometry_weld(capped, 0.0001);
  assert "closed" geometry_closed(solid);
  assert "volume" abs(geometry_volume(solid)
    - pi * 0.25 * 2.0) < 0.05;
  output geometry_face_count(solid);
}
""", td, "geometry.scene")
        checks += 1

        # splats collect
        out = run_scene("""
scene {
  let s = collect i in range(5000.0) {
    splats_one(vec3(i * 0.01, 0.0, 0.0), vec3(0.05, 0.05, 0.05),
               mat4_identity(), 0.5, vec3(1.0, 0.0, 0.0))
  };
  assert "count" splats_count(s) == 5000.0;
  output splats_count(s);
}
""", td, "splats.scene")
        assert "output f32 5000" in out, out
        checks += 1

        # array collect (scalar body): order and indexing intact
        out = run_scene("""
scene {
  let xs = collect i in range(10000.0) { i * 2.0 };
  assert "len" array_len(xs) == 10000.0;
  assert "first" xs[0.0] == 0.0;
  assert "last" xs[9999.0] == 19998.0;
  output xs[5000.0];
}
""", td, "array.scene")
        assert "output f32 10000" in out, out
        checks += 1

        # empty collect still yields the empty set
        out = run_scene("""
scene {
  let parts = collect i in range(0.0) {
    instances_one("box", mat4_identity())
  };
  assert "empty" instances_count(parts) == 0.0;
  output instances_count(parts);
}
""", td, "empty.scene")
        assert "output f32 0" in out, out
        checks += 1

    print(f"test_collect: {checks} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
