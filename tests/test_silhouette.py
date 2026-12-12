#!/usr/bin/env python3
"""Tests for silhouette comparison (v1.36) and depth/normal
diagnostic comparison (v1.37):
tools/silhouette.py plus its connection to numeric search
(tools/search.py "silhouette" declaration).

Unit checks cover the view convention, scanline rasterization
against analytic rectangle areas/IoU, mask metrics, view
declaration validation, and transparent-element skipping.
End-to-end checks compare the baked teapot candidate against
its reference (IoU > 0.94) and the pre-search guess
(IoU < 0.7) through the CLI, run a reduced silhouette search
(it must land far above the guess), and check batch/process
evaluation agreement on a small grid.

Run: python3 tests/test_silhouette.py
"""
import importlib.util
import json
import math
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name, rel):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sil = load("silhouette_tool", "tools/silhouette.py")
search = load("search_tool", "tools/search.py")

passed = 0


def check(cond, msg):
    global passed
    assert cond, msg
    passed += 1


# --- unit: view convention ---
right, up, toward = sil.view_basis(0, 0)
check(list(right) == [1, 0, 0] and list(up) == [0, 1, 0]
      and list(toward) == [0, 0, 1], "front view basis")
right, up, toward = sil.view_basis(90, 0)
check(abs(right[2] + 1) < 1e-12 and abs(toward[0] - 1) < 1e-12,
      "side view: camera on +X, screen right is -Z")
right, up, toward = sil.view_basis(0, 90)
check(abs(right[0] - 1) < 1e-12 and abs(up[2] + 1) < 1e-12
      and abs(toward[1] - 1) < 1e-12,
      "top view: screen right +X, up -Z")

# --- unit: rasterization against analytic rectangles ---
# unit box scaled to 1.6 x 1.0 x 1.0 at the origin, frame
# 2.0 wide, resolution 40 -> 20 px per unit, front mask is
# exactly 32 x 20 px
box_text = ("instance box 1.6 0 0 0 0 1 0 0 0 0 1 0 "
            "0 0 0 1\n")
box = sil.triangles_from_output(box_text)
check(len(box) == 12, "instance expands to 12 triangles")
bounds = [[-1.0, -0.5, -0.5], [1.0, 0.5, 0.5]]
mask = sil.rasterize(box, 0, 0, bounds, 40)
check(int(mask.sum()) == 32 * 20,
      f"front rectangle area {int(mask.sum())}")
side = sil.rasterize(box, 90, 0, bounds, 40)
check(int(side.sum()) == 20 * 20,
      f"side rectangle area {int(side.sum())}")
# shifted by 0.1 in x (2 px): IoU = 30*20 / 34*20
shifted_text = ("instance box 1.6 0 0 0 0 1 0 0 0 0 1 0 "
                "0.1 0 0 1\n")
shifted = sil.rasterize(
    sil.triangles_from_output(shifted_text), 0, 0, bounds, 40)
m = sil.mask_metrics(mask, shifted)
check(math.isclose(m["iou"], 30.0 / 34.0),
      f"shifted IoU {m['iou']}")
check(math.isclose(m["centroid_delta_px"][0], 2.0),
      "centroid delta reports the shift in px")
check(m["bbox_delta_px"] == [2, 0, 2, 0], "bbox delta")
check(sil.mask_metrics(mask, mask)["iou"] == 1.0,
      "identical masks IoU 1")
empty = sil.rasterize(box[:0], 0, 0, bounds, 40)
check(sil.mask_metrics(empty, empty)["iou"] == 1.0,
      "both empty IoU 1")
check(sil.mask_metrics(mask, empty)["iou"] == 0.0,
      "one empty IoU 0")
check(sil.mask_metrics(mask, empty)["centroid_delta_px"]
      is None, "empty centroid delta is None")

# fully transparent elements do not count toward the outline
glass_text = box_text + "material 0.5 0.5 0.5 0 0.5\n"
check(len(sil.triangles_from_output(glass_text)) == 0,
      "opacity 0 instance skipped")

# --- unit: view declaration validation ---
views = sil.resolve_views(
    ["front", {"name": "hero", "azimuth": 30,
               "elevation": 15, "weight": 2}])
check([v["name"] for v in views] == ["front", "hero"]
      and views[1]["weight"] == 2.0, "named + custom views")
for bad in (["diagonal"], ["front", "front"],
            [{"name": "bad name"}], [{"weight": 0}],
            [{"bogus": 1}], []):
    try:
        sil.resolve_views(bad)
        check(False, f"bad views accepted: {bad}")
    except ValueError:
        check(True, f"bad views rejected: {bad}")

# --- e2e: CLI comparison, baked vs pre-search guess ---
def cli_compare(extra):
    r = subprocess.run(
        [sys.executable,
         os.path.join(ROOT, "tools", "silhouette.py"),
         "examples/search_silhouette_target.scene",
         "examples/search_silhouette.scene",
         "--bounds", "-1.15,0,-0.8,1.15,1.35,0.8"] + extra,
        capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout)


baked = cli_compare([])
check(baked["iou"] > 0.94, f"baked IoU {baked['iou']}")
check(set(baked["views"]) == {"front", "side", "top"},
      "per-view metrics present")
check(all(v["iou"] > 0.9 for v in baked["views"].values()),
      "every view above 0.9 at the baked pose")
guess = cli_compare(
    ["--param", "body_r=0.48", "--param", "body_h=0.95",
     "--param", "neck_r=0.34", "--param", "spout_len=0.35",
     "--param", "spout_angle=0.35",
     "--param", "handle_out=0.22"])
check(guess["iou"] < 0.7, f"pre-search guess IoU {guess['iou']}")

# --- unit: search declaration validation (silhouette) ---
with open(os.path.join(ROOT, "examples",
                       "search_silhouette.json")) as f:
    trial = json.load(f)


def spec_error(mutate):
    bad = json.loads(json.dumps(trial))
    mutate(bad)
    try:
        search.validate_spec(bad)
    except ValueError:
        return True
    return False


check(not spec_error(lambda b: None),
      "silhouette trial spec is valid")
check(spec_error(lambda b: b["silhouette"].pop("bounds")),
      "silhouette without bounds rejected (frame is declared)")
check(spec_error(lambda b: b["silhouette"].update(
        views=["diagonal"])), "unknown view rejected")
check(spec_error(lambda b: b["silhouette"].update(
        resolution=4)), "tiny resolution rejected")
check(spec_error(lambda b: b["silhouette"].update(bogus=1)),
      "unknown silhouette key rejected")
check(spec_error(lambda b: b["silhouette"].update(
        bounds=[[1, 0, 0], [0, 1, 1]])),
      "inverted bounds rejected")

# --- e2e: reduced silhouette search ---
reduced = json.loads(json.dumps(trial))
reduced["strategy"] = {"method": "random", "seed": 1,
                       "samples": 40, "starts": 2,
                       "refine_evaluations": 36}
result = search.run_search(
    reduced,
    os.path.join(ROOT, "examples", "search_silhouette.scene"))
check(result["status"] == "feasible",
      f"reduced silhouette search {result['status']}")
check(result["best"]["objective"] < 0.12,
      f"reduced loss {result['best']['objective']} "
      "(guess was 0.371)")
check(result["silhouette"]["views"]
      == ["front", "side", "top"], "silhouette info reported")
check(result["evaluations"]
      <= result["strategy"]["planned_max_evaluations"],
      "evaluations within the declared bound")
check(result["best"]["constraints"][0]["actual"] > 0.88,
      "constraint reads the injected silhouette_iou")

# --- e2e: batch and process paths agree (small grid) ---
grid_spec = {
    "scene": "examples/search_silhouette.scene",
    "params": {
        "body_r": {"min": 0.55, "max": 0.7, "step": 0.075},
        "spout_len": {"min": 0.5, "max": 0.8, "step": 0.15},
    },
    "constraints": [{"output": "silhouette_iou", "op": ">=",
                     "value": 0.5}],
    "objective": {"terms": [{"output": "silhouette_loss"}]},
    "silhouette": trial["silhouette"],
}
batch_result = search.run_search(
    grid_spec,
    os.path.join(ROOT, "examples", "search_silhouette.scene"))
process_spec = json.loads(json.dumps(grid_spec))
process_spec["batch"] = False
process_result = search.run_search(
    process_spec,
    os.path.join(ROOT, "examples", "search_silhouette.scene"))
check(batch_result["best"]["params"]
      == process_result["best"]["params"]
      and batch_result["best"]["objective"]
      == process_result["best"]["objective"],
      "batch and process silhouette searches agree exactly")

# --- unit: depth/normal surface comparison (v1.37) ---
# same box shifted toward the camera: outline identical
# (IoU 1), depth MAE exactly the shift, normals identical
near_text = ("instance box 1.6 0 0 0 0 1 0 0 0 0 1 0 "
             "0 0 0.2 1\n")
near = sil.triangles_from_output(near_text)
surf = sil.compare(box, near, sil.resolve_views(["front"]),
                   bounds, 40, surface=True)
check(surf["iou"] == 1.0, "z-shift is invisible to outline")
fv = surf["views"]["front"]
check(math.isclose(fv["depth_mae"], 0.2, abs_tol=1e-9),
      f"depth MAE is the z shift {fv['depth_mae']}")
check(math.isclose(fv["depth_mean_signed"], 0.2,
                   abs_tol=1e-9),
      "signed depth says candidate is closer")
check(fv["normal_angle_mean_deg"] == 0.0
      and fv["normal_loss"] == 0.0, "same normals, no loss")
check(math.isclose(surf["surface_loss"], 0.2 / 2.0),
      "surface_loss = MAE/extent + normal_loss")
same = sil.compare(box, box, sil.resolve_views(["front"]),
                   bounds, 40, surface=True)
check(same["surface_loss"] == 0.0
      and same["views"]["front"]["depth_max_abs"] == 0.0,
      "identical shapes: zero surface loss")
# surface mask agrees with the silhouette mask pixel for pixel
check((surf["surfaces"]["front"][0]["mask"] == mask).all(),
      "surface mask == silhouette mask")
# tilted plane vs flat plane: normal angle is the tilt
tilt = math.radians(30.0)
flat_tri = sil.np.array([[[-0.8, -0.4, 0.0], [0.8, -0.4, 0.0],
                          [0.0, 0.4, 0.0]]])
tilt_tri = sil.np.array([[[-0.8, -0.4, -0.8 * math.tan(tilt)],
                          [0.8, -0.4, 0.8 * math.tan(tilt)],
                          [0.0, 0.4, 0.0]]])
tv = sil.compare(flat_tri, tilt_tri,
                 sil.resolve_views(["front"]), bounds, 40,
                 surface=True)["views"]["front"]
check(abs(tv["normal_angle_mean_deg"] - 30.0) < 0.5,
      f"normal angle is the tilt {tv['normal_angle_mean_deg']}")
check(tv["depth_mae"] > 0.1, "tilt also moves depth")
# no overlap: losses are the documented worst case
far_text = ("instance box 1.6 0 0 0 0 1 0 0 0 0 1 0 "
            "5 0 0 1\n")
far = sil.compare(box, sil.triangles_from_output(far_text),
                  sil.resolve_views(["front"]), bounds, 40,
                  surface=True)
check(far["views"]["front"]["depth_mae"] is None
      and far["surface_loss"] == 2.0,
      "no overlap: depth_mae None, surface_loss = weights")

# --- e2e: CLI --surface on the relief plaque ---
def cli_surface(extra):
    r = subprocess.run(
        [sys.executable,
         os.path.join(ROOT, "tools", "silhouette.py"),
         "examples/search_surface_target.scene",
         "examples/search_surface.scene",
         "--bounds", "-1.1,-0.8,-0.35,1.1,0.8,0.35",
         "--views", "front", "--surface"] + extra,
        capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout)


baked_s = cli_surface([])
check(baked_s["iou"] == 1.0,
      "front outline blind to the bump (IoU exactly 1)")
check(baked_s["surface_loss"] < 0.001,
      f"baked surface loss {baked_s['surface_loss']}")
guess_s = cli_surface(
    ["--param", "bump_x=-0.3", "--param", "bump_y=-0.25",
     "--param", "bump_r=0.3", "--param", "bump_h=0.1"])
check(guess_s["iou"] == 1.0
      and guess_s["surface_loss"] > 0.05,
      "guess: same IoU, large surface loss "
      f"{guess_s['surface_loss']}")
check(guess_s["views"]["front"]["normal_angle_mean_deg"] > 5.0,
      "guess normal angle is measurable")

# --- unit: search declaration validation (surface) ---
with open(os.path.join(ROOT, "examples",
                       "search_surface.json")) as f:
    surface_trial = json.load(f)


def surface_spec_error(mutate):
    bad = json.loads(json.dumps(surface_trial))
    mutate(bad)
    try:
        search.validate_spec(bad)
    except ValueError:
        return True
    return False


check(not surface_spec_error(lambda b: None),
      "surface trial spec is valid")
check(surface_spec_error(lambda b: b["silhouette"].update(
        surface="yes")), "surface must be bool or object")
check(surface_spec_error(lambda b: b["silhouette"].update(
        surface={"depth_weight": -1})),
      "negative depth weight rejected")
check(surface_spec_error(lambda b: b["silhouette"].update(
        surface={"depth_weight": 0, "normal_weight": 0})),
      "both weights zero rejected")
check(surface_spec_error(lambda b: b["silhouette"].update(
        surface={"bogus": 1})),
      "unknown surface key rejected")
check(not surface_spec_error(lambda b: b["silhouette"].update(
        surface={"normal_weight": 2.0})),
      "weighted surface spec is valid")

# --- e2e: reduced surface search recovers the bump ---
reduced_s = json.loads(json.dumps(surface_trial))
reduced_s["strategy"] = {"method": "random", "seed": 1,
                         "samples": 60, "starts": 2,
                         "refine_evaluations": 64}
result_s = search.run_search(
    reduced_s,
    os.path.join(ROOT, "examples", "search_surface.scene"))
check(result_s["status"] == "feasible",
      f"reduced surface search {result_s['status']}")
check(result_s["best"]["objective"] < 0.01,
      f"reduced surface loss {result_s['best']['objective']} "
      "(guess was 0.0766)")
check(abs(result_s["best"]["params"]["bump_x"] - 0.3) < 0.1
      and abs(result_s["best"]["params"]["bump_h"] - 0.3)
      < 0.1,
      "reduced search lands near the reference bump")
check(result_s["best"]["constraints"][0]["actual"] == 1.0,
      "silhouette constraint reads IoU 1 throughout")
check(result_s["silhouette"]["surface"]
      == {"depth_weight": 1.0, "normal_weight": 1.0},
      "surface info reported in result")

# --- unit: surface-error breakdown by group (v1.43) ---
# two boxes side by side; the candidate's part/b sits 0.2
# closer to the camera, part/a is identical, so the whole
# surface error must attribute to part/b
ref_text = ("instance part/a 0.8 0 0 0 0 1 0 0 0 0 1 0 "
            "-0.5 0 0 1\n"
            "instance part/b 0.8 0 0 0 0 1 0 0 0 0 1 0 "
            "0.5 0 0 1\n")
cand_text = ("instance part/a 0.8 0 0 0 0 1 0 0 0 0 1 0 "
             "-0.5 0 0 1\n"
             "instance part/b 0.8 0 0 0 0 1 0 0 0 0 1 0 "
             "0.5 0 0.2 1\n")
ref_tris = sil.triangles_from_output(ref_text)
cand_tris, cand_groups = \
    sil.triangles_and_groups_from_output(cand_text)
check(cand_groups == ["part/a"] * 12 + ["part/b"] * 12,
      "instance groups ride along per triangle")
group_bounds = [[-1.0, -0.5, -0.5], [1.0, 0.5, 0.5]]
group_result = sil.compare(
    ref_tris, cand_tris, sil.resolve_views(["front"]),
    group_bounds, 40, surface=True,
    candidate_groups=cand_groups)
front = group_result["views"]["front"]
breakdown = front["surface_by_group"]
check([r["group"] for r in breakdown] == ["part/b", "part/a"],
      f"breakdown sorted worst-first ({breakdown})")
check(abs(sum(r["contribution"] for r in breakdown)
          - front["surface_loss"]) < 1e-12,
      "contributions sum to the view surface_loss")
check(breakdown[0]["contribution"] > 0.99
      * front["surface_loss"]
      and abs(breakdown[0]["depth_mae"] - 0.2) < 1e-9
      and breakdown[1]["contribution"] < 1e-12,
      "the shifted part carries the whole error")
check(group_result["surface_by_group"][0]["group"] == "part/b",
      "aggregated breakdown names the same part first")

# geometry face paths become groups (v1.43)
geo_text = ("geometry mesh 3 1\n"
            "geometry_path part/face\n"
            "vertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\n"
            "face 0 1 2 -1 0\n")
_geo_tris, geo_groups = \
    sil.triangles_and_groups_from_output(geo_text)
check(geo_groups == ["part/face"],
      "geometry face path is the triangle group")

# search injection: surface_contrib_<group> sums to
# surface_loss (v1.43)
augment, _info = search.silhouette_setup(
    surface_trial,
    os.path.join(ROOT, "examples", "search_surface.scene"),
    os.path.join(ROOT, "build", "search_surface_search"))
cand_out = sil.run_scene_output(
    os.path.join(ROOT, "examples", "search_surface.scene"),
    {})
injected = augment(cand_out)
contribs = {k: v for k, v in injected.items()
            if k.startswith("surface_contrib_")}
check(bool(contribs), "surface_contrib outputs injected")
check(abs(sum(contribs.values())
          - injected["surface_loss"]) < 1e-9,
      "injected contributions sum to surface_loss")

print(f"silhouette tests: {passed} passed")
