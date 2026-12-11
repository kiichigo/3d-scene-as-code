#!/usr/bin/env python3
"""Real-USD verification of tools/export_usd.py output (v0.26).

Unlike tests/test_export_usd.py (which parses our USDA text back
with a mini-parser), this opens the exported files with the real
OpenUSD implementation (pxr, from the usd-core pip package) and
checks stage metadata, prim structure, transform matrices,
timeSamples, and Mesh data against the numeric scene output (the
source of truth).

pxr is a verification-only dependency, kept in a dedicated venv
(~/workspace/venvs/usd); the project itself does not depend on it.
Without pxr this test skips (exit 0).

Run: ~/workspace/venvs/usd/bin/python tests/test_usd_pxr.py
     (or any python with usd-core installed)
"""
import math
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOL = 1e-6

try:
    from pxr import Usd, UsdGeom
except ImportError:
    print("SKIP test_usd_pxr: pxr (usd-core) not installed; "
          "see README for the verification venv")
    sys.exit(0)


def close(a, b):
    return math.isclose(a, b, rel_tol=0, abs_tol=TOL)


def numeric_frames(scene, frames=1, dt=None, t0=0.0):
    """Numeric instance/geometry output of a scene, per frame."""
    exe = os.path.join(ROOT, "build", "usd_pxr_test_scene")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                        "build", scene, "-o", exe],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    args = [exe, "--time", str(t0)]
    if frames > 1:
        args += ["--frames", str(frames), "--dt", str(dt)]
    r = subprocess.run(args, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    per_frame, current, geo = [], None, None
    if frames == 1:
        current = {"instances": [], "geometries": []}
        per_frame.append(current)
    for line in r.stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "frame":
            current = {"instances": [], "geometries": []}
            per_frame.append(current)
            geo = None
        elif parts[0] == "geometry":
            name = None if parts[1] == "(none)" else parts[1]
            geo = (name, [], [])
            current["geometries"].append(geo)
        elif parts[0] == "vertex" and geo is not None:
            geo[1].append(tuple(float(x) for x in parts[1:4]))
        elif parts[0] == "face" and geo is not None:
            geo[2].append(tuple(int(x) for x in parts[1:4]))
        elif parts[0] == "instance" and current is not None:
            rest = parts[1:]
            name = None
            try:
                float(rest[0])
            except ValueError:
                name, rest = rest[0], rest[1:]
            current["instances"].append(
                (name, [float(x) for x in rest[:16]]))
    assert len(per_frame) == frames
    return per_frame


def export(scene, td, frames=1, dt=None, t0=0.0, extra=()):
    out = os.path.join(td, "out.usda")
    args = [sys.executable, os.path.join(ROOT, "tools",
                                         "export_usd.py"),
            scene, "-o", out, "--time", str(t0)] + list(extra)
    if frames > 1:
        args += ["--frames", str(frames), "--dt", str(dt)]
    r = subprocess.run(args, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    stage = Usd.Stage.Open(out)
    assert stage, f"pxr could not open {out}"
    return stage


def usd_matrix_to_ours(m):
    """Gf.Matrix4d (row-vector, translation in row 3) -> our
    column-major 16 floats (transpose)."""
    return [m[col][row] for col in range(4) for row in range(4)]


def inst_prims(stage):
    """All instance Xform prims (those with a Cube child)."""
    result = []
    for prim in stage.Traverse():
        if prim.GetTypeName() == "Xform" and \
                prim.GetChild("cube").IsValid():
            result.append(prim)
    return result


def check_stage_metadata(stage, frames=1, dt=None):
    default = stage.GetDefaultPrim()
    assert default.IsValid() and \
        str(default.GetPath()) == "/World", default
    assert default.GetTypeName() == "Xform"
    assert UsdGeom.GetStageMetersPerUnit(stage) == 1.0
    assert UsdGeom.GetStageUpAxis(stage) == UsdGeom.Tokens.y
    if frames > 1:
        assert stage.GetStartTimeCode() == 0
        assert stage.GetEndTimeCode() == frames - 1
        assert close(stage.GetTimeCodesPerSecond(), 1.0 / dt)


def check_instances(stage, numeric, frames=1):
    """Instance prims vs numeric output: count, cube size/color,
    and the multiset of (shape-kind, matrix) per frame. Kind is
    the parent Scope name (sanitized last provenance segment);
    examples here have no sanitize collisions."""
    prims = inst_prims(stage)
    assert len(prims) == len(numeric[0]["instances"]), \
        (len(prims), len(numeric[0]["instances"]))
    for prim in prims:
        cube = UsdGeom.Cube(prim.GetChild("cube"))
        assert cube.GetSizeAttr().Get() == 1.0
        colors = UsdGeom.Gprim(prim.GetChild("cube")) \
            .GetDisplayColorAttr().Get()
        assert colors and len(colors) == 1, colors
        ops = UsdGeom.Xformable(prim).GetOrderedXformOps()
        assert [op.GetOpName() for op in ops] == \
            ["xformOp:transform"], ops
    for f in range(frames):
        got = []
        for prim in prims:
            kind = prim.GetParent().GetName()
            attr = prim.GetAttribute("xformOp:transform")
            value = attr.Get(f) if frames > 1 else attr.Get()
            assert value is not None, (prim.GetPath(), f)
            got.append((kind, tuple(
                round(x, 5) for x in usd_matrix_to_ours(value))))
        expected = []
        for name, m in numeric[f]["instances"]:
            kind = "unnamed" if name is None else \
                name.rsplit("/", 1)[-1]
            expected.append((kind, tuple(round(x, 5) for x in m)))
        assert sorted(got) == sorted(expected), \
            f"frame {f}: instance matrices differ from numeric"
    return prims


def test_static_examples():
    for scene in ("chair", "stairs", "desk_room", "room"):
        path = os.path.join(ROOT, "examples", scene + ".scene")
        with tempfile.TemporaryDirectory() as td:
            stage = export(path, td)
        check_stage_metadata(stage)
        numeric = numeric_frames(path)
        prims = check_instances(stage, numeric)
        print(f"  {scene}: pxr opens, {len(prims)} instance prims, "
              f"matrices match numeric")


def test_provenance_hierarchy():
    # v0.20 provenance paths are the prim hierarchy; digit segments
    # sanitize to _<n> (collect indices in shelf rows).
    path = os.path.join(ROOT, "examples", "room.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
    for prim_path in ("/World/chairs/chair1/leg/inst_0/cube",
                      "/World/chairs/chair2/seat/inst_0",
                      "/World/shelf/row/_2/book/inst_0",
                      "/World/desk/desk_top/inst_0",
                      "/World/floor/inst_0", "/World/rug/inst_0"):
        prim = stage.GetPrimAtPath(prim_path)
        assert prim.IsValid(), prim_path
    assert stage.GetPrimAtPath(
        "/World/chairs").GetTypeName() == "Scope"
    print("  room: provenance Scope hierarchy readable via pxr")


def test_pendulum_time_samples():
    path = os.path.join(ROOT, "examples", "pendulum.scene")
    frames, dt = 8, 0.04
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td, frames=frames, dt=dt)
    check_stage_metadata(stage, frames=frames, dt=dt)
    numeric = numeric_frames(path, frames=frames, dt=dt)
    prims = check_instances(stage, numeric, frames=frames)
    # timeSamples are really authored per timeCode, and the bob
    # actually moves between them
    bob = stage.GetPrimAtPath("/World/bob/inst_0")
    assert bob.IsValid()
    attr = bob.GetAttribute("xformOp:transform")
    assert attr.GetNumTimeSamples() == frames
    m0 = usd_matrix_to_ours(attr.Get(0))
    m4 = usd_matrix_to_ours(attr.Get(4))
    assert not all(close(a, b) for a, b in zip(m0, m4))
    print(f"  pendulum: {len(prims)} prims x {frames} timeSamples, "
          f"values match numeric per frame")


def test_geometry_meshes():
    path = os.path.join(ROOT, "examples", "geometry.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
    check_stage_metadata(stage)
    numeric = numeric_frames(path)
    meshes = [p for p in stage.Traverse()
              if p.GetTypeName() == "Mesh"]
    expected = numeric[0]["geometries"]
    assert len(meshes) == len(expected), \
        (len(meshes), len(expected))
    by_name = {p.GetName(): p for p in meshes}
    for name, verts, faces in expected:
        prim = by_name[name]
        mesh = UsdGeom.Mesh(prim)
        assert mesh.GetSubdivisionSchemeAttr().Get() == \
            UsdGeom.Tokens.none
        points = mesh.GetPointsAttr().Get()
        assert len(points) == len(verts), name
        for got, exp in zip(points, verts):
            assert all(close(g, e) for g, e in zip(got, exp)), name
        counts = mesh.GetFaceVertexCountsAttr().Get()
        indices = mesh.GetFaceVertexIndicesAttr().Get()
        assert list(counts) == [3] * len(faces), name
        assert list(indices) == [i for face in faces for i in face], \
            name
        assert all(0 <= i < len(verts) for i in indices), name
        colors = UsdGeom.Gprim(prim).GetDisplayColorAttr().Get()
        assert colors and len(colors) == 1, name
    print(f"  geometry: {len(meshes)} Mesh prims, points/indices "
          f"match numeric")


def test_animated_geometry_and_empty():
    with tempfile.TemporaryDirectory() as td:
        scene = os.path.join(td, "anim.scene")
        with open(scene, "w") as f:
            f.write("scene(t: f32) {\n"
                    '  geometry "box" mat4_translation('
                    "vec3(t, 0.0, 0.0))\n"
                    "    * geometry_box(vec3(1.0, 1.0, 1.0));\n}\n")
        stage = export(scene, td, frames=3, dt=0.5)
        mesh = UsdGeom.Mesh(stage.GetPrimAtPath("/World/box"))
        points = mesh.GetPointsAttr()
        assert points.GetNumTimeSamples() == 3
        xs = [max(p[0] for p in points.Get(t)) for t in range(3)]
        assert all(close(x, e) for x, e in zip(xs, [0.5, 1.0, 1.5])), xs
        # empty scene still opens as a valid stage
        with open(scene, "w") as f:
            f.write("scene { output 1.0; }\n")
        stage = export(scene, td)
        check_stage_metadata(stage)
        assert inst_prims(stage) == []
    print("  animated geometry points timeSamples + empty stage ok")


def test_world_bbox():
    # xformOps compose: pxr's own world-bound computation over the
    # room stage gives the room's authored extents (floor 5.1x4.2
    # centered near origin, walls up to y=3).
    path = os.path.join(ROOT, "examples", "room.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(),
                              [UsdGeom.Tokens.default_])
    box = cache.ComputeWorldBound(
        stage.GetDefaultPrim()).ComputeAlignedBox()
    lo, hi = box.GetMin(), box.GetMax()
    assert close(lo[0], -2.6) and close(hi[0], 2.5), (lo, hi)
    assert close(hi[1], 3.0), (lo, hi)
    print(f"  room world bbox via pxr: min={tuple(round(v,3) for v in lo)} "
          f"max={tuple(round(v,3) for v in hi)}")


def test_materials():
    """Explicit materials (v0.37) through real pxr: the glass cube
    carries displayColor/displayOpacity and a material binding to a
    UsdPreviewSurface whose diffuseColor/opacity/roughness match
    the authored material; unmaterialed parts have no binding."""
    from pxr import UsdShade
    path = os.path.join(ROOT, "examples", "materials.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
    glass = stage.GetPrimAtPath(
        "/World/walls/back/window/glass/inst_0/cube")
    assert glass.IsValid(), "glass cube prim missing"
    gprim = UsdGeom.Gprim(glass)
    colors = gprim.GetDisplayColorAttr().Get()
    assert colors and all(close(a, b) for a, b in
                          zip(colors[0], (0.55, 0.75, 0.85))), colors
    opacities = gprim.GetDisplayOpacityAttr().Get()
    assert opacities and close(opacities[0], 0.32), opacities
    binding = UsdShade.MaterialBindingAPI(glass) \
        .GetDirectBindingRel().GetTargets()
    assert len(binding) == 1, binding
    material = UsdShade.Material(stage.GetPrimAtPath(binding[0]))
    surface = material.GetSurfaceOutput().GetConnectedSource()[0]
    shader = UsdShade.Shader(surface.GetPrim())
    assert shader.GetShaderId() == "UsdPreviewSurface"
    diffuse = shader.GetInput("diffuseColor").Get()
    assert all(close(a, b) for a, b in
               zip(diffuse, (0.55, 0.75, 0.85))), diffuse
    assert close(shader.GetInput("opacity").Get(), 0.32)
    assert close(shader.GetInput("roughness").Get(), 0.05)
    # an unmaterialed part (chair2 seat) has no binding
    seat = stage.GetPrimAtPath(
        "/World/chairs/chair2/seat/inst_0/cube")
    assert seat.IsValid()
    assert not UsdShade.MaterialBindingAPI(seat) \
        .GetDirectBindingRel().GetTargets()
    # emissive (v0.57): fire core shader carries emissiveColor
    # as authored, HDR values included
    path = os.path.join(ROOT, "examples", "emissive.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
    core = stage.GetPrimAtPath(
        "/World/lanterns/left/fire_core/inst_0/cube")
    assert core.IsValid(), "fire core cube prim missing"
    binding = UsdShade.MaterialBindingAPI(core) \
        .GetDirectBindingRel().GetTargets()
    assert len(binding) == 1, binding
    material = UsdShade.Material(stage.GetPrimAtPath(binding[0]))
    surface = material.GetSurfaceOutput().GetConnectedSource()[0]
    shader = UsdShade.Shader(surface.GetPrim())
    emissive = shader.GetInput("emissiveColor").Get()
    assert emissive and all(close(a, b) for a, b in
                            zip(emissive, (2.4, 1.35, 0.45))), \
        emissive
    print("  materials: pxr displayColor/opacity + PreviewSurface "
          "binding match authored material, emissiveColor ok")


def test_geometry_materials():
    """Geometry materials (v0.38) through real pxr: the ceramic
    vase Mesh binds directly; the merged spiral Mesh has uniform
    per-face displayColor and GeomSubsets bound to the authored
    materials; the glass/pedestal Mesh subsets only the glass."""
    from pxr import UsdShade
    path = os.path.join(ROOT, "examples",
                        "geometry_materials.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
    vase = stage.GetPrimAtPath("/World/vase")
    assert vase.IsValid(), "vase mesh missing"
    binding = UsdShade.MaterialBindingAPI(vase) \
        .GetDirectBindingRel().GetTargets()
    assert len(binding) == 1, binding
    material = UsdShade.Material(stage.GetPrimAtPath(binding[0]))
    surface = material.GetSurfaceOutput().GetConnectedSource()[0]
    shader = UsdShade.Shader(surface.GetPrim())
    diffuse = shader.GetInput("diffuseColor").Get()
    assert all(close(a, b) for a, b in
               zip(diffuse, (0.10, 0.35, 0.55))), diffuse
    assert close(shader.GetInput("roughness").Get(), 0.08)
    pv = UsdGeom.PrimvarsAPI(vase).GetPrimvar("displayColor")
    assert pv.GetInterpolation() == "constant", pv.GetInterpolation()
    # merged spiral: uniform displayColor, two subsets
    spiral = stage.GetPrimAtPath("/World/handrail")
    assert spiral.IsValid(), "spiral mesh missing"
    pv = UsdGeom.PrimvarsAPI(spiral).GetPrimvar("displayColor")
    assert pv.GetInterpolation() == "uniform", pv.GetInterpolation()
    mesh = UsdGeom.Mesh(spiral)
    assert len(pv.Get()) == len(mesh.GetFaceVertexCountsAttr().Get())
    subsets = UsdGeom.Subset.GetAllGeomSubsets(mesh)
    assert len(subsets) == 2, subsets
    bound = set()
    for subset in subsets:
        targets = UsdShade.MaterialBindingAPI(subset.GetPrim()) \
            .GetDirectBindingRel().GetTargets()
        assert len(targets) == 1, targets
        bound.add(str(targets[0]))
        assert len(subset.GetIndicesAttr().Get()) > 0
    assert len(bound) == 2, bound
    # glass sphere + plain pedestal: one subset (glass only),
    # uniform displayOpacity present
    display = stage.GetPrimAtPath("/World/sphere")
    subsets = UsdGeom.Subset.GetAllGeomSubsets(UsdGeom.Mesh(display))
    assert len(subsets) == 1, subsets
    pv = UsdGeom.PrimvarsAPI(display).GetPrimvar("displayOpacity")
    assert pv.GetInterpolation() == "uniform"
    print("  geometry materials: pxr direct binding, uniform "
          "displayColor/opacity, GeomSubsets ok")


def test_collision():
    """Collision (v0.53) through real pxr UsdPhysics: instance
    Cubes carry PhysicsCollisionAPI (and not the Mesh-only API)
    with collisionEnabled; geometry Meshes carry both APIs and
    the approximation token; excluded parts carry neither; the
    default export carries no physics schemas at all."""
    from pxr import UsdPhysics
    path = os.path.join(ROOT, "examples", "materials.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td, extra=("--collision",
                                        "--collision-exclude",
                                        "glass"))
    cubes = [p for p in stage.Traverse()
             if p.GetTypeName() == "Cube"]
    assert len(cubes) == 55, len(cubes)
    enabled = 0
    for cube in cubes:
        api = UsdPhysics.CollisionAPI(cube)
        if cube.GetParent().GetParent().GetName() == "glass":
            assert not cube.HasAPI(UsdPhysics.CollisionAPI), \
                cube.GetPath()
            continue
        assert cube.HasAPI(UsdPhysics.CollisionAPI), \
            cube.GetPath()
        assert not cube.HasAPI(UsdPhysics.MeshCollisionAPI), \
            cube.GetPath()
        assert api.GetCollisionEnabledAttr().Get() is True, \
            cube.GetPath()
        enabled += 1
    assert enabled == 54, enabled
    # geometry Meshes: both APIs + approximation, exclude by name
    path = os.path.join(ROOT, "examples", "geometry.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td,
                       extra=("--collision-exclude", "vase",
                              "--collision-approx",
                              "convexHull"))
    meshes = [p for p in stage.Traverse()
              if p.GetTypeName() == "Mesh"]
    assert meshes
    for mesh in meshes:
        if mesh.GetName() == "vase":
            assert not mesh.HasAPI(UsdPhysics.CollisionAPI)
            continue
        assert mesh.HasAPI(UsdPhysics.CollisionAPI), \
            mesh.GetPath()
        assert mesh.HasAPI(UsdPhysics.MeshCollisionAPI), \
            mesh.GetPath()
        assert UsdPhysics.CollisionAPI(mesh) \
            .GetCollisionEnabledAttr().Get() is True
        approx = UsdPhysics.MeshCollisionAPI(mesh) \
            .GetApproximationAttr().Get()
        assert approx == UsdPhysics.Tokens.convexHull, approx
    # default export: no physics schemas anywhere
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
    for prim in stage.Traverse():
        assert not prim.HasAPI(UsdPhysics.CollisionAPI), \
            prim.GetPath()
    print("  collision: pxr UsdPhysics APIs, enabled, "
          "approximation, excludes, opt-in default ok")


def test_uv_primvar():
    """UVs (v0.72) through real pxr: geometry with UVs carries
    primvars:st with vertex interpolation, v flipped from the
    glTF top-left convention; geometry without UVs has no st."""
    path = os.path.join(ROOT, "examples", "texture_bake.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
    meshes = {p.GetName(): p for p in stage.Traverse()
              if p.GetTypeName() == "Mesh"}
    assert set(meshes) == {"floor", "vase", "panel"}, \
        meshes.keys()  # panel added v0.86
    for name, mesh in meshes.items():
        pv = UsdGeom.PrimvarsAPI(mesh).GetPrimvar("st")
        assert pv, name
        assert pv.GetInterpolation() == \
            UsdGeom.Tokens.vertex, (name, pv.GetInterpolation())
        st = pv.Get()
        points = UsdGeom.Mesh(mesh).GetPointsAttr().Get()
        assert len(st) == len(points), (name, len(st),
                                        len(points))
        us = [c[0] for c in st]
        vs = [c[1] for c in st]
        assert min(us) >= -1e-6 and max(us) <= 1 + 1e-6, name
        assert min(vs) >= -1e-6 and max(vs) <= 1 + 1e-6, name
    # no UVs -> no st primvar
    path = os.path.join(ROOT, "examples", "geometry.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
    for prim in stage.Traverse():
        if prim.GetTypeName() == "Mesh":
            assert not UsdGeom.PrimvarsAPI(prim) \
                .GetPrimvar("st"), prim.GetPath()
    print("  uv: pxr primvars:st vertex interpolation, "
          "[0,1] range, absent without UVs ok")


def test_geometry_paths():
    # v0.75: path GeomSubsets readable via pxr, exact path in
    # the custom llvm_dcc:path attribute, family llvm_dcc_path.
    path = os.path.join(ROOT, "examples", "geometry_paths.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
    found = {}
    for prim in stage.Traverse():
        if prim.GetTypeName() != "GeomSubset":
            continue
        subset = UsdGeom.Subset(prim)
        if subset.GetFamilyNameAttr().Get() != "llvm_dcc_path":
            continue
        exact = prim.GetAttribute("llvm_dcc:path").Get()
        found[exact] = len(subset.GetIndicesAttr().Get())
    assert set(found) == {"room/armchair", "room/table",
                          "room/lamp"}, found
    assert all(n > 0 for n in found.values()), found
    assert sum(found.values()) == 11832, found
    print("  geometry paths: pxr GeomSubset family/attr ok")


def test_baked_texture_usd():
    """Baked texture material (v0.91) through real pxr: the
    panel bake as USDA + PNGs -- mesh st primvar and normals,
    material binding, and the UsdPreviewSurface network
    (UsdUVTexture diffuse/roughness/emissive, repeat wrap,
    sRGB/raw sourceColorSpace, emissive scale) read back,
    asset paths resolving next to the USDA. The globe bake
    keeps seam-split st u past 1 under repeat wrap."""
    from pxr import UsdShade

    def bake(scene, geo_name, size, td, stem):
        out = os.path.join(td, stem + ".usda")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "bake_texture.py"),
             scene, "--geometry", geo_name,
             "--size", str(size), "-o", out],
            capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        stage = Usd.Stage.Open(out)
        assert stage, out
        return stage

    def surface_of(stage, mesh_name):
        prim = stage.GetPrimAtPath("/World/" + mesh_name)
        assert prim.IsValid(), mesh_name
        targets = UsdShade.MaterialBindingAPI(prim) \
            .GetDirectBindingRel().GetTargets()
        assert len(targets) == 1, targets
        material = UsdShade.Material(
            stage.GetPrimAtPath(targets[0]))
        src = material.GetSurfaceOutput().GetConnectedSource()
        shader = UsdShade.Shader(src[0].GetPrim())
        assert shader.GetShaderId() == "UsdPreviewSurface"
        return prim, shader

    def texture_of(shader, input_name):
        src = shader.GetInput(input_name).GetConnectedSource()
        assert src, input_name
        tex = UsdShade.Shader(src[0].GetPrim())
        assert tex.GetShaderId() == "UsdUVTexture", input_name
        return tex, src[1]

    path = os.path.join(ROOT, "examples", "texture_bake.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = bake(path, "panel", 256, td, "panel")
        check_stage_metadata(stage)
        prim, surface = surface_of(stage, "panel")
        mesh = UsdGeom.Mesh(prim)
        assert len(mesh.GetFaceVertexCountsAttr().Get()) == 1152
        assert mesh.GetDoubleSidedAttr().Get() is True
        pv = UsdGeom.PrimvarsAPI(prim).GetPrimvar("st")
        assert pv.GetInterpolation() == UsdGeom.Tokens.vertex
        assert len(pv.Get()) == len(mesh.GetPointsAttr().Get())
        normals = mesh.GetNormalsAttr().Get()
        assert normals and len(normals) == \
            len(mesh.GetPointsAttr().Get())
        assert mesh.GetNormalsInterpolation() == \
            UsdGeom.Tokens.vertex
        diffuse, out_name = texture_of(surface, "diffuseColor")
        assert out_name == "rgb", out_name
        asset = diffuse.GetInput("file").Get().path
        assert asset == "panel.png", asset
        assert os.path.exists(os.path.join(td, asset)), asset
        assert diffuse.GetInput("wrapS").Get() == "repeat"
        assert diffuse.GetInput("wrapT").Get() == "repeat"
        assert diffuse.GetInput("sourceColorSpace").Get() \
            == "sRGB"
        reader_src = diffuse.GetInput("st") \
            .GetConnectedSource()
        reader = UsdShade.Shader(reader_src[0].GetPrim())
        assert reader.GetShaderId() == \
            "UsdPrimvarReader_float2"
        assert reader.GetInput("varname").Get() == "st"
        rough, out_name = texture_of(surface, "roughness")
        assert out_name == "g", out_name
        assert rough.GetInput("file").Get().path == \
            "panel_roughness.png"
        assert rough.GetInput("sourceColorSpace").Get() == "raw"
        assert os.path.exists(
            os.path.join(td, "panel_roughness.png"))
        emissive, out_name = texture_of(surface, "emissiveColor")
        assert out_name == "rgb", out_name
        assert emissive.GetInput("file").Get().path == \
            "panel_emissive.png"
        assert emissive.GetInput("sourceColorSpace").Get() \
            == "sRGB"
        scale = emissive.GetInput("scale").Get()
        assert scale and all(
            close(a, b) for a, b in
            zip(scale, (2.4, 2.4, 2.4, 1.0))), scale
        assert close(surface.GetInput("metallic").Get(), 0.0)
        assert close(surface.GetInput("opacity").Get(), 1.0)
    path = os.path.join(ROOT, "examples",
                        "uv_projections.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = bake(path, "globe", 512, td, "globe")
        prim, surface = surface_of(stage, "globe")
        pv = UsdGeom.PrimvarsAPI(prim).GetPrimvar("st")
        us = [c[0] for c in pv.Get()]
        # seam-split vertices read u past 1 (v0.89); repeat
        # wrap is what makes that sample correctly
        assert max(us) > 1.0, max(us)
        diffuse, _ = texture_of(surface, "diffuseColor")
        assert diffuse.GetInput("file").Get().path == \
            "globe.png"
        assert diffuse.GetInput("wrapS").Get() == "repeat"
        # no emissive authored on the globe surface
        assert not surface.GetInput("emissiveColor")
    print("  baked texture: pxr USDA+PNG network, "
          "wrap/colorSpace/scale, seam st ok")


def test_instanced():
    # v0.98: instanceable element prims referencing shared
    # prototypes, read back through real pxr composition:
    # IsInstance, prototype child mesh, world bound of an
    # element matching its numeric transform.
    path = os.path.join(ROOT, "examples",
                        "instanced_chairs.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
        proto_scope = stage.GetPrimAtPath("/World/Prototypes")
        assert proto_scope.IsValid()
        proto_names = sorted(c.GetName()
                             for c in proto_scope.GetChildren())
        assert proto_names == ["back_post", "back_slat", "leg",
                               "seat", "stretcher"], proto_names
        instances = [p for p in stage.Traverse()
                     if p.IsInstance()]
        assert len(instances) == 312, len(instances)
        assert all(p.IsInstanceable() for p in instances)
        # every instance's prototype holds exactly one Mesh
        for p in instances[:8]:
            proto = p.GetPrototype()
            kids = proto.GetChildren()
            assert len(kids) == 1
            assert kids[0].GetTypeName() == "Mesh"
        # world bound of the whole hall matches the numeric
        # summary bounds (floor extent, chair height)
        cache = UsdGeom.BBoxCache(
            Usd.TimeCode.Default(),
            [UsdGeom.Tokens.default_])
        bound = cache.ComputeWorldBound(
            stage.GetPrimAtPath("/World")).GetRange()
        lo, hi = bound.GetMin(), bound.GetMax()
        assert abs(lo[0] - -2.8) < 1e-4, lo
        assert abs(hi[0] - 2.8) < 1e-4, hi
        assert abs(hi[1] - 0.932) < 1e-3, hi
    print("  instanced: pxr 312 instances -> 5 prototypes, "
          "world bound ok")


def test_book_paint():
    # v1.02 partial paint through real pxr: 72 book instances
    # referencing 7 cover-colour variants; each variant mesh
    # has three material subsets (pages, cover, band in
    # prototype face order) of which only the cover binding
    # varies across variants -- pages and band bind the same
    # shared materials everywhere.
    path = os.path.join(ROOT, "examples", "book_paint.scene")
    with tempfile.TemporaryDirectory() as td:
        stage = export(path, td)
        scope = stage.GetPrimAtPath("/World/Prototypes")
        variants = list(scope.GetChildren())
        assert len(variants) == 7, len(variants)
        instances = [p for p in stage.Traverse()
                     if p.IsInstance()]
        assert len(instances) == 72, len(instances)
        bindings = []
        for variant in variants:
            mesh = variant.GetChildren()[0]
            subs = [s for s in mesh.GetChildren()
                    if s.GetName().startswith("subset_")]
            assert len(subs) == 3, subs
            bindings.append(tuple(
                str(s.GetRelationship("material:binding")
                    .GetTargets()[0]) for s in subs))
        # pages (0) and band (2) constant, cover (1) distinct
        assert len({b[0] for b in bindings}) == 1, bindings
        assert len({b[2] for b in bindings}) == 1, bindings
        assert len({b[1] for b in bindings}) == 7, bindings
    print("  book paint: pxr 72 instances -> 7 variants, "
          "only cover subset binding varies ok")


def main():
    print(f"pxr version: {Usd.GetVersion()}")
    tests = [test_static_examples, test_provenance_hierarchy,
             test_materials, test_geometry_materials,
             test_pendulum_time_samples, test_geometry_meshes,
             test_animated_geometry_and_empty, test_world_bbox,
             test_collision, test_uv_primvar, test_geometry_paths,
             test_baked_texture_usd, test_instanced,
             test_book_paint]
    passed = failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
            passed += 1
        except Exception as e:
            print(f"FAIL {test.__name__}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
