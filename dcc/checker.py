"""Type checker. Annotates every expression node with .ty.

Types are 'f32' | 'i32' | 'bool' | 'vec3' | 'mat4' | 'frame' | 'quat'
| 'instances' | 'splats' | 'geometry' | 'field' | 'shape' | 'path'
| 'prototypes'
| ('struct', compound_name) | ('array', elem) with elem in
'f32' | 'i32' | 'vec3' | 'mat4' | 'quat' (v1.16).
'shape' (v0.51) is a shape name as a value and 'path' (v0.52) a
provenance path as a value: a string literal in expression
position, validated against the path grammar, that can be bound
with let, passed through compound ports, selected by if,
compared with == / !=, and given to the shape-name builtins
(instances_one / filter / without / rename / count_shape) or
the path builtins (instances_prefix / filter_path /
without_path / count_path) in place of the literal. They are
deliberately not a string type: literals are the only way to
build one and there are no string operations; note keys /
assert labels stay literal-only compile-time symbols. Shape
and path are separate types so wiring one into the other's
port is a compile error, not a silent no-match. A literal with
'/' is a path; a one-segment literal is a shape unless the
context expects a path (path port argument/return, path
builtin argument -- the same contextual typing as integer
literals, v0.34). This exists so paint-by-shape / paint-by-path
helpers can take the name as a parameter instead of the
without+filter idiom being rewritten per shape or per path
(experiment 5: ~185 lines for six compounds, and the shelf-row
painting that stayed hand-written).
'frame' (v0.60) is a rigid connection frame -- an origin plus
orthonormal axes in the part convention (+Z front, +Y up, metres)
-- as a type distinct from the general 'mat4' transform, which
may carry scale and shear. The distinction is the minimal form
of coordinate-space typing: a scaled part transform wired into
a connection port (or a connection frame fed to a general
transform slot) is a compile error instead of a silent wrong
placement. Frames are built only by the frame_* constructors
(identity / translation / rotation / look_at / facing / align),
composed with frame * frame, applied with frame * parts (and
frame * vec3 for a point), and converted explicitly:
frame_of(mat4) orthonormalizes (front axis wins, scale/shear
discarded -- the one auditable place a general transform is
claimed to be a frame) and mat4_of(frame) extracts the matrix.
Which space a frame lives in (local vs world) is still not in
the type; see DESIGN.md for why nominal spaces and unit types
were not adopted and what would change that.
'quat' (v1.04) is a unit quaternion (x, y, z, w) -- a rotation
the author holds as a value, unit by construction like frame
is rigid by construction: there is no raw component
constructor, so every quat value comes from quat_identity /
quat_axis_angle / quat_exp / quat_slerp / quat_of_mat4 /
quat_of_frame or a product of those, and stays unit (products
renormalize). This is the piece keyframe interpolation kept
inside the runtime since v0.28: with quat values, slerp and
log/exp rotation blends (the log-quaternion spline the v0.28
decision deferred) are scene code, composable through ports
and fold state. q and -q are the same rotation; extraction
(quat_of_mat4 / quat_of_frame) canonicalizes to w >= 0,
quat_log takes the shortest arc (angle in [0, pi]), and
there is no == on quat (compare the angle between two
rotations: length(quat_log(quat_inverse(a) * b))). Since
v1.16 quat is also an array element type: quat[] holds key
poses and keyframe_quat / _smooth / _catmull interpolate
them (slerp per segment, smoothstep-eased slerp, and the
spherical-Bezier Catmull-Rom analog keyframe_mat4_catmull
uses for its rotation part) -- experiment 12's hand-written
segment slerp was the first concrete demand.
'prototypes' (v0.94) is an immutable shape-name -> geometry
binding table, built with prototypes_empty / prototypes_bind
and applied at the conversion site:
instances_to_geometry(parts, table) bakes each bound shape's
prototype geometry (modelled in unit-box space) under the
element transform instead of the unit box; unbound shapes stay
boxes. The binding is a value, never a global registry, so a
shape name's meaning stays local to where the table is applied
and variants are just other tables. Rebinding a shape replaces
the earlier entry (the chain reads in order, last wins).
'i32' (v0.34) is the integer type for counts, step numbers and
indices -- the values that used to be f32 with round() bridging.
Integer-form literals (`4`) are contextually typed: i32 where an
i32 is expected (i32 port argument/return, i32 operand, array
index, range count, if branch, array element), f32 everywhere
else, so existing code writing `4` for an f32 is unchanged;
`4.0` is always f32. There is no implicit i32<->f32 conversion:
i32(x) / f32(x) convert explicitly. range(i32) binds an i32 loop
variable, range(f32) keeps the f32 variable existing code uses.
The struct type is the multi-output result of a compound call; its fields
are the compound's output ports. 'instances' is an immutable list of
(shape name, mat4) pairs passed by value -- compounds return part sets
instead of emitting instances as a side effect. 'splats' (v0.10) is the
same idea for 3D Gaussians: an immutable list of (position, covariance,
opacity, color), generated procedurally instead of fitted to photos.
'geometry' (v0.12) is an immutable indexed triangle mesh (vertex
positions + face indices; normals are derived, not stored), built
from high-level generation operations -- primitives, lathe bands,
sweeps, extrusions -- composed as values, never from raw vertex
lists written out in expressions. 'field' (v0.13) is a signed
distance field as an immutable expression tree (primitives, CSG,
smooth blends, domain repetition, transforms): the author writes
the shape as a field expression and field_to_geometry extracts a
mesh, so topology management never appears in the authoring text.
'array' (v0.27) is an immutable list of f32 / vec3 / mat4 values
(quat elements since v1.16) --
the missing piece for profile point lists, arbitrary-length IK
chains, curve sweeps and history (scan) values. Literals are
[1.0, 2.0], indexing is a[i] with an f32 index rounded to the
nearest integer (out of range is a runtime error, never a clamp),
array_len(a) is the length, + concatenates, and collect over a
scalar/vector/matrix body builds an array (collect over a set body
still merges the set). Empty arrays are array_empty_f32() etc.:
the [] literal has no element type to infer, mirroring
instances_empty(). Element types are the numeric value types only;
arrays of instances/geometry/field wait until a scene needs them.
"""
import difflib
import re

from .lexer import CompileError
from . import ast_nodes as A

# builtin name -> list of (param_types, return_type) overloads
BUILTINS = {
    "vec3": [(["f32", "f32", "f32"], "vec3"), (["f32"], "vec3")],
    "dot": [(["vec3", "vec3"], "f32")],
    "cross": [(["vec3", "vec3"], "vec3")],
    "length": [(["vec3"], "f32")],
    "normalize": [(["vec3"], "vec3")],
    "mat4_identity": [([], "mat4")],
    "mat4_translation": [(["vec3"], "mat4")],
    "mat4_scale": [(["vec3"], "mat4")],
    "mat4_rotation_x": [(["f32"], "mat4")],
    "mat4_rotation_y": [(["f32"], "mat4")],
    "mat4_rotation_z": [(["f32"], "mat4")],
    # mat4_basis(x_axis, y_axis, z_axis, origin): axes become the matrix
    # columns verbatim (no normalization/orthogonalization -- explicit).
    "mat4_basis": [(["vec3", "vec3", "vec3", "vec3"], "mat4")],
    # Orientation construction (v0.16). The part convention is front
    # = +Z (chair backrest at -Z), so mat4_look_at(eye, target, up)
    # puts the origin at eye with local +Z pointing eye -> target and
    # local +Y as close to up as possible; mat4_facing(dir, up) is
    # the same orientation with origin at 0 and +Z along dir.
    # Degenerate inputs (zero direction, up parallel to direction)
    # fall back deterministically, never NaN. mat4_align(target,
    # local) returns M with M * local == target: the transform that
    # mates a local connection frame onto a target frame.
    "mat4_look_at": [(["vec3", "vec3", "vec3"], "mat4")],
    "mat4_facing": [(["vec3", "vec3"], "mat4")],
    "mat4_align": [(["mat4", "mat4"], "mat4")],
    "transform_point": [(["mat4", "vec3"], "vec3"),
                        (["frame", "vec3"], "vec3")],
    "transform_dir": [(["mat4", "vec3"], "vec3"),
                      (["frame", "vec3"], "vec3")],
    "translation_of": [(["mat4"], "vec3"), (["frame"], "vec3")],
    # Connection frames (v0.60): rigid transforms as their own
    # type. The constructors mirror the mat4 ones that produce
    # rigid results; there is deliberately no frame_scale or
    # frame_basis (axes verbatim could be non-orthonormal -- go
    # through frame_of, which orthonormalizes, instead).
    "frame_identity": [([], "frame")],
    "frame_translation": [(["vec3"], "frame")],
    "frame_rotation_x": [(["f32"], "frame")],
    "frame_rotation_y": [(["f32"], "frame")],
    "frame_rotation_z": [(["f32"], "frame")],
    "frame_look_at": [(["vec3", "vec3", "vec3"], "frame")],
    "frame_facing": [(["vec3", "vec3"], "frame")],
    # frame_align(target, local): the rigid placement M with
    # M * local == target (mat4_align for frames).
    "frame_align": [(["frame", "frame"], "frame")],
    "frame_origin": [(["frame"], "vec3")],
    "frame_axis_x": [(["frame"], "vec3")],
    "frame_axis_y": [(["frame"], "vec3")],
    "frame_axis_z": [(["frame"], "vec3")],
    # Explicit conversions; no implicit frame <-> mat4 mixing.
    # quat converts through the same two names (v1.04):
    # frame_of(quat) is the rotation frame at the origin,
    # mat4_of(quat) the rotation matrix.
    "frame_of": [(["mat4"], "frame"), (["quat"], "frame")],
    "mat4_of": [(["frame"], "mat4"), (["quat"], "mat4")],
    # Unit quaternions (v1.04): rotations as author-held values,
    # unit by construction (no raw component constructor).
    # quat_axis_angle normalizes the axis (zero axis -> identity,
    # deterministic, never NaN). quat_of_mat4 extracts the
    # rotation part of the TRS decomposition keyframe_mat4 uses
    # (scale discarded, mirror folded into x scale, shear
    # dropped) and canonicalizes the sign to w >= 0, as does
    # quat_of_frame. quat_inverse is the conjugate (unit).
    # quat_slerp is the shortest-arc slerp of the keyframe
    # runtime; u is not clamped (extrapolation is the author's
    # choice, like lerp). quat_log(q) is the rotation vector
    # (axis * angle, shortest arc, angle in [0, pi]) and
    # quat_exp its inverse; relative rotation in a's body frame
    # is quat_log(quat_inverse(a) * b), the log-quaternion
    # blend primitive. Composition is the * operator:
    # quat * quat (rhs applied first, like mat4) and
    # quat * vec3 (rotate a direction).
    "quat_identity": [([], "quat")],
    "quat_axis_angle": [(["vec3", "f32"], "quat")],
    "quat_of_mat4": [(["mat4"], "quat")],
    "quat_of_frame": [(["frame"], "quat")],
    "quat_inverse": [(["quat"], "quat")],
    "quat_normalize": [(["quat"], "quat")],
    "quat_slerp": [(["quat", "quat", "f32"], "quat")],
    "quat_log": [(["quat"], "vec3")],
    "quat_exp": [(["vec3"], "quat")],
    "sin": [(["f32"], "f32")],
    "cos": [(["f32"], "f32")],
    "tan": [(["f32"], "f32")],
    "asin": [(["f32"], "f32")],
    "acos": [(["f32"], "f32")],
    "atan2": [(["f32", "f32"], "f32")],
    "pow": [(["f32", "f32"], "f32")],
    "sqrt": [(["f32"], "f32")],
    "abs": [(["f32"], "f32"), (["i32"], "i32")],
    "min": [(["f32", "f32"], "f32"), (["i32", "i32"], "i32")],
    "max": [(["f32", "f32"], "f32"), (["i32", "i32"], "i32")],
    "clamp": [(["f32", "f32", "f32"], "f32"),
              (["i32", "i32", "i32"], "i32")],
    "lerp": [(["f32", "f32", "f32"], "f32")],
    # Deterministic hash / value noise (v0.62): the variation
    # source for procedural (position-based) materials, evaluated
    # at generation time. hash01(p, seed) hashes the integer
    # lattice cell containing p (floor per component) and the seed
    # (rounded), in [0, 1), piecewise constant per unit cell --
    # scale p for finer cells, or pass element indices as
    # coordinates for per-element tints. noise_f32(p, seed) is
    # value noise: smoothstep-trilinear interpolation of the hash
    # at the cell corners, in [0, 1], continuous; the author
    # scales p to set the feature size. No state, no randomness:
    # same (p, seed) is the same value every run. Non-finite
    # inputs yield 0.
    "hash01": [(["vec3", "f32"], "f32")],
    "noise_f32": [(["vec3", "f32"], "f32")],
    "mod": [(["f32", "f32"], "f32"), (["i32", "i32"], "i32")],
    # Explicit numeric conversion (v0.34); no implicit conversion.
    # i32(x) truncates toward zero and is a runtime error for
    # NaN/inf/out-of-range; f32(x) is exact up to 2^24.
    "i32": [(["f32"], "i32")],
    "f32": [(["i32"], "f32")],
    "floor": [(["f32"], "f32")],
    "ceil": [(["f32"], "f32")],
    "round": [(["f32"], "f32")],
    "mat4_transpose": [(["mat4"], "mat4")],
    "mat4_inverse": [(["mat4"], "mat4")],
    "instances_empty": [([], "instances")],
    "instances_merge": [(["instances", "instances"], "instances")],
    "instances_transform": [(["mat4", "instances"], "instances")],
    "instances_count": [(["instances"], "f32")],
    # Material attributes (v0.37): explicit linear-RGB color /
    # opacity / roughness per element, replacing shape-name
    # coloring in the views. instances_material sets the whole
    # material on every element (the 5-argument form adds an
    # emissive linear-RGB vec3, v0.57; without it emissive is
    # zero); instances_color / instances_emissive are partial
    # setters preserving the rest (defaulted when unset: color
    # black for the emissive form, opacity 1, roughness 0.6).
    # Color/opacity/roughness clamp to [0, 1], emissive
    # components to [0, 100] (> 1 is intensity). The single-part
    # form instances_one_material is a SPECIAL_BUILTIN below
    # (shape name literal).
    "instances_material": [(["instances", "vec3", "f32", "f32"],
                            "instances"),
                           (["instances", "vec3", "f32", "f32",
                             "vec3"], "instances")],
    "instances_color": [(["instances", "vec3"], "instances")],
    "instances_emissive": [(["instances", "vec3"], "instances")],
    # Material coverage queries (v0.49): how many elements carry
    # an explicit material vs fall back to shape-name coloring.
    # Counts (not a bool) so a coverage assert failure shows how
    # many elements are missing material; compose with
    # instances_filter_path for a per-group check.
    "instances_material_count": [(["instances"], "f32")],
    "instances_unmaterialed_count": [(["instances"], "f32")],
    # Provenance coverage queries (v1.03): how many elements carry
    # an author-assigned provenance path vs none, the instances
    # mirror of geometry_pathed_face_count /
    # geometry_unpathed_face_count (v0.75) and the same coverage
    # shape as the material pair above. Experiment 9 wanted
    # "every element is identified" as an in-scene assert and
    # had to substitute instances_count_path(parts, "room") ==
    # instances_count(parts), which only works when one root
    # prefix covers the whole set. Sum is instances_count; the
    # empty set is 0 / 0.
    "instances_pathed_count": [(["instances"], "f32")],
    "instances_unpathed_count": [(["instances"], "f32")],
    # Material value queries (v0.76): aggregates over explicit
    # material values, so "the lamp glows" / "the glass is
    # transparent" are in-scene asserts (experiment 7 could
    # check coverage but not emissive presence or strength).
    # emissive_count: elements with any emissive component > 0.
    # transparent_count: elements with opacity < 1 (unmaterialed
    # elements are opaque shape-name coloring, so they never
    # count). max_emissive: largest emissive component anywhere
    # (0 when nothing glows, empty included). min_opacity:
    # smallest opacity (unmaterialed counts as 1; empty set 1,
    # the identity, so "nothing transparent" reads min == 1).
    # Aggregates only -- no per-element material readback;
    # compose with filter/filter_path for a per-group check.
    "instances_emissive_count": [(["instances"], "f32")],
    "instances_transparent_count": [(["instances"], "f32")],
    "instances_max_emissive": [(["instances"], "f32")],
    "instances_min_opacity": [(["instances"], "f32")],
    # Bake a part set into a mesh (v0.59): each element's unit box
    # becomes 8 vertices / 12 faces under its transform, explicit
    # materials become per-face slots (deduplicated), unmaterialed
    # elements get slot -1. Shape names and provenance paths are
    # identity survives as face-group provenance (v0.75: the
    # element's full name becomes its faces' path), so this is the
    # one-way bridge that lets box parts merge with mesh parts
    # and be verified / exported as a single geometry. The
    # reverse direction does not exist.
    # The two-argument form (v0.94) takes a prototypes table:
    # bound shapes bake their prototype geometry under the
    # element transform, unbound shapes stay unit boxes.
    "instances_to_geometry": [(["instances"], "geometry"),
                              (["instances", "prototypes"],
                               "geometry")],
    "prototypes_empty": [([], "prototypes")],
    "prototypes_count": [(["prototypes"], "f32")],
    # Queries over a part set (v0.7): axis-aligned bounds of the
    # transformed unit boxes. Empty set: min = +inf, max = -inf.
    "instances_bounds_min": [(["instances"], "vec3")],
    "instances_bounds_max": [(["instances"], "vec3")],
    # Interference queries (v0.17): pairwise part-level AABB overlap
    # between two sets. instances_overlap is true iff some pair of
    # parts penetrates on all three axes (touching is not overlap).
    # instances_penetration is the deepest pair's minimum-axis
    # depth: > 0 interfering, 0 touching, < 0 separated.
    # instances_overlap_depth is that pair's per-axis depths.
    # Empty set on either side: penetration/depths are -inf.
    # AABBs are conservative for rotated parts (false positives
    # possible, false negatives not).
    "instances_overlap": [(["instances", "instances"], "bool")],
    "instances_penetration": [(["instances", "instances"], "f32")],
    "instances_overlap_depth": [(["instances", "instances"], "vec3")],
    # Gaussians (v0.10). splats_one(position, scale, rotation, opacity,
    # color): scale is the per-axis standard deviation (linear, not
    # log), rotation is a mat4 whose upper 3x3 orients/scales the
    # covariance (Sigma = L diag(scale^2) L^T; translation ignored),
    # opacity is 0..1 (not logit), color is linear RGB 0..1 (not SH).
    # The PLY exporter converts to the 3DGS storage conventions.
    "splats_empty": [([], "splats")],
    "splats_one": [(["vec3", "vec3", "mat4", "f32", "vec3"], "splats")],
    "splats_merge": [(["splats", "splats"], "splats")],
    "splats_transform": [(["mat4", "splats"], "splats")],
    "splats_count": [(["splats"], "f32")],
    # Bounds cover position +- 3 sigma per axis (sqrt of the covariance
    # diagonal). Empty set: min = +inf, max = -inf, as for instances.
    "splats_bounds_min": [(["splats"], "vec3")],
    "splats_bounds_max": [(["splats"], "vec3")],
    # Meshes (v0.12). Generation operations, not raw vertices: the
    # author composes primitives / lathe bands / sweeps / extrusions
    # as values (collect over profile bands for a lathe, etc.).
    # Segment counts are f32 like every count; the runtime rounds
    # and clamps them. Primitives are centered at the origin (box,
    # sphere, torus) or span y in [-h/2, h/2] (cylinder, extrusion),
    # matching the unit-box convention of instances.
    "geometry_empty": [([], "geometry")],
    "geometry_merge": [(["geometry", "geometry"], "geometry")],
    "geometry_transform": [(["mat4", "geometry"], "geometry")],
    "geometry_vertex_count": [(["geometry"], "f32")],
    "geometry_face_count": [(["geometry"], "f32")],
    "geometry_bounds_min": [(["geometry"], "vec3")],
    "geometry_bounds_max": [(["geometry"], "vec3")],
    # Signed volume (divergence theorem; positive for outward
    # winding) and watertightness (every edge shared by exactly
    # two faces): verification queries, like bounds for instances.
    "geometry_volume": [(["geometry"], "f32")],
    # Material attributes (v0.38): per-face material slots over a
    # material table, mirroring instances_material / _color /
    # _emissive (emissive v0.57). geometry_material sets all
    # faces (whole material replaced); geometry_color /
    # geometry_emissive set one part only (the rest preserved,
    # defaulted as on the instances side).
    # Merging differently materialed meshes keeps both materials.
    "geometry_material": [(["geometry", "vec3", "f32", "f32"],
                           "geometry"),
                          (["geometry", "vec3", "f32", "f32",
                            "vec3"], "geometry")],
    "geometry_color": [(["geometry", "vec3"], "geometry")],
    "geometry_emissive": [(["geometry", "vec3"], "geometry")],
    # Material coverage queries (v0.49), the face-level mirror of
    # instances_material_count / instances_unmaterialed_count:
    # faces with a material slot vs slot -1 (name coloring).
    "geometry_material_face_count": [(["geometry"], "f32")],
    "geometry_unmaterialed_face_count": [(["geometry"], "f32")],
    # Material value queries (v0.76), the face-level mirror of
    # the instances aggregates above: faces whose material slot
    # glows (any emissive component > 0) / is transparent
    # (opacity < 1; slot -1 faces are opaque name coloring),
    # the largest emissive component over all faces (0 when
    # none), and the smallest opacity (slot -1 counts as 1;
    # empty mesh 1).
    "geometry_emissive_face_count": [(["geometry"], "f32")],
    "geometry_transparent_face_count": [(["geometry"], "f32")],
    "geometry_max_emissive": [(["geometry"], "f32")],
    "geometry_min_opacity": [(["geometry"], "f32")],
    # Provenance paths on geometry (v0.75): face groups carry
    # author-assigned paths (geometry_prefix & friends are
    # SPECIAL_BUILTINS below, like the instances forms). The
    # coverage pair mirrors the material pair; the penetration
    # pair is the AABB-proxy interference query over path
    # groups (pathless faces = one group), against another
    # geometry or against instance parts. > 0 interfering,
    # 0 touching, < 0 separated, empty side -inf.
    "geometry_pathed_face_count": [(["geometry"], "f32")],
    "geometry_unpathed_face_count": [(["geometry"], "f32")],
    "geometry_penetration": [(["geometry", "geometry"], "f32")],
    "geometry_instances_penetration": [(["geometry", "instances"],
                                        "f32")],
    # Exact mesh distance / intersection (v0.97): surface-to-
    # surface minimum distance (>= 0, 0 = touching or
    # intersecting, empty side +inf) and the exact
    # triangle-triangle intersection test that distinguishes
    # contact from interference. Paths/materials ignored --
    # select with geometry_filter_path first. BVH-accelerated
    # in the runtime; containment without surface contact is
    # not intersection (distance = gap to the wall).
    "geometry_distance": [(["geometry", "geometry"], "f32")],
    "geometry_intersects": [(["geometry", "geometry"], "bool")],
    # Raycast placement queries (v1.24): nearest surface hit
    # along a ray, so a part can be seated on a surface whose
    # height the author would otherwise guess (experiment 13's
    # floating flowers). dir is normalized internally and
    # distance is in world units; the hit point is
    # origin + normalize(dir) * distance. Two-sided, geometric
    # (as-wound / box-outward) normal, ties keep the smallest
    # face / element index. Miss (including zero/non-finite
    # dir): distance +inf, normal zero, path "" (empty).
    # Geometry hits report the face's provenance path (""
    # when pathless); instances hits report the element's full
    # name (path + "/" + shape, or the bare shape). Instances
    # are unit boxes -- cast against a prototype bake for the
    # bound shape. Each query recomputes the hit (the
    # bounds_min/max pattern); lib/raycast composes them.
    "geometry_raycast_distance":
        [(["geometry", "vec3", "vec3"], "f32")],
    "geometry_raycast_normal":
        [(["geometry", "vec3", "vec3"], "vec3")],
    "geometry_raycast_path":
        [(["geometry", "vec3", "vec3"], "path")],
    "instances_raycast_distance":
        [(["instances", "vec3", "vec3"], "f32")],
    "instances_raycast_normal":
        [(["instances", "vec3", "vec3"], "vec3")],
    "instances_raycast_path":
        [(["instances", "vec3", "vec3"], "path")],
    "geometry_weld": [(["geometry", "f32"], "geometry")],
    # UV attribute (v0.72): explicit assignment only --
    # generation operations never assign UVs, so existing
    # output is unchanged. planar: uv = (x, z) * scale
    # (top-down); cylindrical: u = atan2(z, x) / 2pi in
    # [0, 1), v = -y * v_scale (glTF image convention, v
    # downward); spherical (v0.87): u as cylindrical,
    # v = acos(y/r)/pi in [0, 1] about the origin, no scale
    # argument; box (v0.87): per-face dominant-axis
    # projection * scale, vertices split per projection.
    # uv_transform scales/offsets existing UVs (runtime error
    # when absent). See SPEC "UVとテクスチャベイク".
    "geometry_has_uv": [(["geometry"], "bool")],
    "geometry_uv_planar": [(["geometry", "f32"], "geometry")],
    "geometry_uv_cylindrical": [(["geometry", "f32"],
                                 "geometry")],
    "geometry_uv_spherical": [(["geometry"], "geometry")],
    "geometry_uv_box": [(["geometry", "f32"], "geometry")],
    "geometry_uv_transform": [(["geometry", "f32", "f32",
                                "f32", "f32"], "geometry")],
    #   geometry, scale_u, scale_v, offset_u, offset_v
    #   merge vertices closer than eps (quantized), drop degenerate
    #   faces. Collect-built lathes need this before geometry_closed:
    #   merge concatenates, it does not weld seams.
    "geometry_closed": [(["geometry"], "bool")],
    # Open-mesh diagnostics (v1.10): localize where a mesh is
    # open instead of geometry_closed's bare boolean (experiment
    # 11: an extraction box clipped a protruding part and the
    # boolean did not name the part or the axis). Same index-
    # edge terms as geometry_closed. Components are face-
    # connected through shared edges; open bounds are the AABB
    # of endpoints of edges shared by != 2 faces (empty =
    # +inf/-inf); the axis mask reports which faces of a given
    # box the open edges touch (1=min.x 2=max.x 4=min.y
    # 8=max.y 16=min.z 32=max.z, within 0.1% of the axis
    # extent). Which named part is open is composition with
    # geometry_filter_path, as with the other queries.
    "geometry_component_count": [(["geometry"], "f32")],
    "geometry_open_component_count": [(["geometry"], "f32")],
    "geometry_open_edge_count": [(["geometry"], "f32")],
    "geometry_nonmanifold_edge_count": [(["geometry"], "f32")],
    "geometry_open_bounds_min": [(["geometry"], "vec3")],
    "geometry_open_bounds_max": [(["geometry"], "vec3")],
    "geometry_open_axis_mask": [(["geometry", "vec3", "vec3"],
                                 "f32")],
    "geometry_box": [(["vec3"], "geometry")],          # size
    "geometry_rounded_box": [(["vec3", "f32", "f32"], "geometry")],
    #   size, corner radius (clamped to [0, min(size)/2]),
    #   segments per quarter arc (v0.69). Watertight; radius 0
    #   degenerates to the sharp box.
    "geometry_sphere": [(["f32", "f32", "f32"], "geometry")],
    #   radius, segments (around), rings (pole to pole)
    "geometry_cylinder": [(["f32", "f32", "f32"], "geometry")],
    #   radius, height, segments; capped, axis Y
    "geometry_lathe_band": [(["f32"] * 5, "geometry")],
    #   r_bottom, r_top, y_bottom, y_top, segments; open band around
    #   the Y axis -- stack bands with collect to lathe a profile
    "geometry_disc": [(["f32", "f32"], "geometry")],
    #   radius, segments; fan in the XZ plane facing +Y (a cap;
    #   flip with a rotation for a bottom cap)
    "geometry_torus": [(["f32", "f32", "f32", "f32"], "geometry")],
    #   path radius, tube radius, segments, tube segments; axis Y
    "geometry_helix_tube": [(["f32"] * 6, "geometry")],
    #   path radius, tube radius, height, turns, segments, sides;
    #   capped tube swept along a helix around Y, base at y = 0
    "geometry_extrude_polygon": [(["f32", "f32", "f32"], "geometry")],
    #   sides, radius, height; regular-polygon prism, capped
    "geometry_extrude_star": [(["f32"] * 4, "geometry")],
    # Skinning (v0.31): linear blend skinning as a value.
    # geometry_skin(g, weights, bones): weights is a flat f32[]
    # of length vertex_count * bone_count (row-major per vertex,
    # dense -- every vertex x every bone), used exactly as given
    # (NOT normalized, NOT clamped). bones is mat4[] of transforms
    # relative to the bind pose (identity = bind pose); the
    # runtime computes no bind inverses. Faces copy unchanged.
    # geometry_skin_weights(g, anchors, radius) generates that
    # weight array from one anchor point per bone: smooth
    # distance falloff, rows normalized to sum 1 (the helper's
    # stated contract), vertices beyond every radius bind fully
    # to their nearest anchor.
    "geometry_skin": [(["geometry", ("array", "f32"),
                         ("array", "mat4")], "geometry")],
    "geometry_skin_weights": [(["geometry", ("array", "vec3"),
                                 "f32"], ("array", "f32"))],
    #   points, outer radius, inner radius, height; capped
    # Arrays (v0.27). array_len(a) is polymorphic over the element
    # type, so it lives in SPECIAL_BUILTINS below; the empty-array
    # constructors mirror instances_empty() / geometry_empty().
    "array_empty_f32": [([], ("array", "f32"))],
    "array_empty_i32": [([], ("array", "i32"))],
    "array_empty_vec3": [([], ("array", "vec3"))],
    "array_empty_mat4": [([], ("array", "mat4"))],
    "array_empty_quat": [([], ("array", "quat"))],
    # Grid self-collision (v0.54): Jacobi separation corrections
    # for a row-major vec3 grid (cloth particles) -- non-neighbor
    # pairs (|dc| <= 1 and |dr| <= 1 excluded) closer than
    # min_dist push each other apart by half the overlap, averaged
    # over contact count; spatial-hash near-pair search in the
    # runtime. min_dist <= 0 gives all-zero corrections. The
    # companion query returns the smallest non-neighbor pair
    # distance searched only up to cap (cap itself when no pair
    # is closer). Length mismatch is a runtime error.
    "vec3_array_separate": [([("array", "vec3"), "i32", "i32",
                              "f32"], ("array", "vec3"))],
    #   positions, cols, rows, min_dist -> corrections vec3[]
    # Point-triangle companion (v0.92): keep every particle
    # min_dist away from non-neighbor grid triangles, so a
    # layer cannot sink between the other layer's particles.
    "vec3_array_separate_surface": [([("array", "vec3"), "i32",
                                      "i32", "f32"],
                                     ("array", "vec3"))],
    #   positions, cols, rows, min_dist -> corrections vec3[]
    "vec3_array_min_separation": [([("array", "vec3"), "i32",
                                    "i32", "f32"], "f32")],
    #   positions, cols, rows, cap -> capped minimum distance
    # Self-friction (v0.81): velocity-level tangential damping
    # between contacting non-neighbor pairs of a vec3 grid.
    # Returns corrections to add to prev (positions untouched);
    # coeff in [0, 1] is the fraction of relative tangential
    # step displacement removed per contact (Jacobi-averaged).
    # coeff <= 0 or contact_dist <= 0 gives all-zero corrections.
    "vec3_array_self_friction": [([("array", "vec3"),
                                   ("array", "vec3"), "i32", "i32",
                                   "f32", "f32"],
                                  ("array", "vec3"))],
    #   positions, prev, cols, rows, contact_dist, coeff
    #   -> prev corrections vec3[]
    # Keyframe curves (v0.28): interpolate a values array over a
    # non-decreasing times array at time t. Plain = linear per
    # segment; _smooth = smoothstep-eased segment parameter (zero
    # velocity at keys); _catmull = Catmull-Rom tangent
    # interpolation (v0.40, continuous velocity through keys,
    # may overshoot key values). Out-of-range t clamps to the end
    # values; loop/extrapolation is the author's explicit mod/wrap
    # of t. mat4 keys decompose to translation/rotation/scale and
    # slerp the rotation (the same runtime slerp quat_slerp
    # exposes since v1.04). Invalid key data (empty, length mismatch,
    # decreasing times) is a runtime error.
    "keyframe_f32": [([("array", "f32"), ("array", "f32"), "f32"],
                      "f32")],
    "keyframe_f32_smooth": [([("array", "f32"), ("array", "f32"),
                              "f32"], "f32")],
    "keyframe_f32_catmull": [([("array", "f32"), ("array", "f32"),
                               "f32"], "f32")],
    "keyframe_vec3": [([("array", "f32"), ("array", "vec3"), "f32"],
                       "vec3")],
    "keyframe_vec3_smooth": [([("array", "f32"), ("array", "vec3"),
                               "f32"], "vec3")],
    "keyframe_vec3_catmull": [([("array", "f32"), ("array", "vec3"),
                                "f32"], "vec3")],
    "keyframe_mat4": [([("array", "f32"), ("array", "mat4"), "f32"],
                       "mat4")],
    "keyframe_mat4_smooth": [([("array", "f32"), ("array", "mat4"),
                               "f32"], "mat4")],
    "keyframe_mat4_catmull": [([("array", "f32"), ("array", "mat4"),
                                "f32"], "mat4")],
    # quat keys (v1.16): plain = shortest-arc slerp per segment
    # (constant angular velocity), _smooth = smoothstep-eased
    # slerp (zero angular velocity at keys), _catmull = the
    # spherical-Bezier analog with log-map angular-velocity
    # tangents (continuous angular velocity through keys, the
    # same construction as keyframe_mat4_catmull's rotation).
    "keyframe_quat": [([("array", "f32"), ("array", "quat"), "f32"],
                       "quat")],
    "keyframe_quat_smooth": [([("array", "f32"), ("array", "quat"),
                               "f32"], "quat")],
    "keyframe_quat_catmull": [([("array", "f32"), ("array", "quat"),
                                "f32"], "quat")],
    # Geometry from point lists (v0.27): the operations that needed
    # an array type. Profile points are vec3 with the profile plane
    # in .x/.z (extrude) or radius/height in .x/.y (lathe).
    "geometry_extrude_profile": [([("array", "vec3"), "f32"],
                                  "geometry")],
    #   arbitrary simple polygon (concave ok, ear-clipped caps;
    #   .x/.z are the profile plane, .y ignored), extruded along Y
    #   spanning y in [-height/2, height/2], capped, closed
    "geometry_lathe_profile": [([("array", "vec3"), "f32"],
                                "geometry")],
    #   profile points (.x = radius >= 0, .y = height, .z ignored)
    #   revolved around Y; caps to the axis when an end radius is
    #   > 0, pole vertices when it is 0; closed
    "geometry_lathe_shell": [([("array", "vec3"), "f32", "f32"],
                              "geometry")],
    #   open lathe shell (v0.85): same profile convention, but
    #   ends are NOT capped (lampshade / bowl / umbrella).
    #   thickness <= 0: single open surface (not closed unless
    #   both ends are poles). thickness > 0: profile offset
    #   inward along its plane normal, reversed inner surface
    #   plus rim strips; closed solid of that wall thickness.
    #   Faces carry provenance paths "outer" / "inner" / "rim"
    "geometry_sweep_tube": [([("array", "vec3"), "f32", "f32"],
                             "geometry")],
    #   capped tube swept along a polyline path (parallel-transport
    #   frames), tube radius, sides
    # Grid mesh from a position list (v0.44): row-major vec3[rows*cols]
    # triangulated as (i, i+cols, i+1) / (i+1, i+cols, i+cols+1).
    # The one generation op whose vertices the author computes --
    # cloth / heightfield surfaces whose positions come from a fold.
    # Open surface (not closed); length mismatch is a runtime error.
    "geometry_grid": [([("array", "vec3"), "i32", "i32"], "geometry")],
    #   positions, cols, rows
    # Signed distance fields (v0.13). Primitives are centered at the
    # origin like the geometry ones (box size is the full extent;
    # cylinder/torus axis Y). CSG and smooth blends compose fields
    # as values; + is union and collect unions, so the empty field
    # (+inf everywhere) is the identity. There is no field_bounds:
    # a field may be infinite (plane, repeat), so extraction bounds
    # are explicit arguments to field_to_geometry.
    "field_empty": [([], "field")],
    "field_merge": [(["field", "field"], "field")],  # = union
    "field_transform": [(["mat4", "field"], "field")],
    "field_sphere": [(["f32"], "field")],              # radius
    "field_box": [(["vec3"], "field")],                # full size
    "field_torus": [(["f32", "f32"], "field")],
    #   path radius, tube radius; axis Y
    "field_capsule": [(["vec3", "vec3", "f32"], "field")],
    #   segment endpoints a, b and radius (a == b is a sphere)
    "field_cylinder": [(["f32", "f32"], "field")],
    #   radius, height; capped, axis Y, y in [-h/2, h/2]
    "field_plane": [(["vec3", "f32"], "field")],
    #   normal, offset: inside where dot(normal, p) < offset
    "field_mandelbulb": [(["f32", "f32"], "field")],
    #   escape-time distance estimate (v1.07): power clamped to
    #   [2, 16], iterations rounded/clamped to [1, 64]; unit
    #   scale, solid inside [-2, 2]^3, long axis toward +Y.
    #   Not an exact SDF (see SPEC)
    "field_union": [(["field", "field"], "field")],
    "field_intersect": [(["field", "field"], "field")],
    "field_subtract": [(["field", "field"], "field")],
    "field_smooth_union": [(["field", "field", "f32"], "field")],
    #   metaball blend; k is the blend radius (k <= 0 is hard union)
    "field_smooth_subtract": [(["field", "field", "f32"], "field")],
    "field_smooth_intersect": [(["field", "field", "f32"], "field")],
    #   smooth intersection (v1.05): smax blend, edge rounds
    #   inward by up to k/4 (k <= 0 is hard intersect)
    "field_offset": [(["field", "f32"], "field")],
    #   grow (r > 0) / shrink by r; rounds convex edges
    "field_repeat": [(["field", "vec3"], "field")],
    #   domain repetition; period component <= 0 = no repeat there
    "field_twist": [(["field", "f32"], "field")],
    #   domain warp (v1.06): twist about Y, cross-section at
    #   height y rotated by rate * y radians
    "field_bend": [(["field", "f32"], "field")],
    #   bend the X axis toward +Y (rate > 0) / -Y (rate < 0),
    #   arc-length preserving on the axis; rate 0 = identity
    "field_mirror": [(["field", "vec3"], "field")],
    #   mirror fold across the plane through the origin with
    #   the given normal; kept half is dot(p, n) >= 0, build
    #   the half shape there
    "field_eval": [(["field", "vec3"], "f32")],
    #   signed distance at a point (negative inside); for asserts
    "field_gradient": [(["field", "vec3"], "vec3")],
    #   analytic gradient at a point (v1.05), not normalized:
    #   length 1 where the field is an exact SDF; normalize()
    #   for the surface normal
    "field_to_geometry": [(["field", "vec3", "vec3", "f32"], "geometry")],
    #   field, min corner, max corner, cells along the longest axis
    #   (rounded, clamped to [1, 192]); marching-tetrahedra extraction
    "field_to_geometry_adaptive": [(["field", "vec3", "vec3", "f32",
                                     "f32"], "geometry")],
    #   field, min, max, cells (finest divisions along the longest
    #   axis, rounded, clamped to [1, 1024]), tolerance (v1.08):
    #   octree refinement toward the surface; tolerance > 0 lets
    #   flat regions stop coarser (tangent-plane prediction of the
    #   corner values within tolerance), tolerance <= 0 refines
    #   the whole surface band to the finest level
    # Extraction face-count estimation (v1.10): predict the
    # face count of the matching extraction from a coarse
    # count-only probe (cells capped at 32 along the longest
    # axis, adaptive tolerance scaled by the squared resolution
    # ratio so the probe stops refining in the same places),
    # scaled by the surface-area law. Exact at cells <= 32.
    # An estimate, not a bound: sub-probe-cell features can be
    # missed and fractal surfaces outgrow the area law. Iterate
    # cells/tolerance against the estimate, extract once, keep
    # the exact geometry_face_count assert as the budget check.
    "field_to_geometry_face_estimate":
        [(["field", "vec3", "vec3", "f32"], "f32")],
    "field_to_geometry_adaptive_face_estimate":
        [(["field", "vec3", "vec3", "f32", "f32"], "f32")],
    "field_to_splats": [(["field", "vec3", "vec3", "f32", "f32",
                          "f32", "vec3"], "splats")],
    #   field, min, max, cells (as field_to_geometry), size (tangent
    #   sigma; <= 0 = cell spacing), opacity, color. One tangent-disc
    #   splat per surface-crossing grid cell (v0.30)
}

# These take a shape name (a string literal or, since v0.51, a
# shape value) or a provenance path (a string literal or, since
# v0.52, a path value), so they are not in BUILTINS above:
#   instances_one("shape", mat4)          -> instances
#   instances_one_material("shape", mat4, color, opacity, roughness
#                          [, emissive]) -> instances (v0.37, v0.57)
#   instances_filter(parts, "shape")      -> instances (subset)
#   instances_without(parts, "shape")     -> instances (complement)
#   instances_rename(parts, "from", "to") -> instances (renamed)
#   instances_count_shape(parts, "shape") -> f32
#   instances_prefix(parts, "room/chair1")        -> instances
#   instances_prefix(parts, "chair", index)       -> instances
#       (index segment appended: "chair/<index>/...")
#   instances_prefix_numbered(parts, "chairs/chair", n) -> instances
#       (number fused into the last segment: "chairs/chair<n>/...",
#        v0.55; opt-in readable naming, default form unchanged)
#   instances_filter_path(parts, "room/chair1")   -> instances
#   instances_without_path(parts, "room/chair1")  -> instances
#   instances_count_path(parts, "room/chair1")    -> f32
#   geometry_prefix(mesh, "room/armchair")        -> geometry
#   geometry_prefix(mesh, "chair", index)         -> geometry
#   geometry_prefix_numbered(mesh, "chairs/chair", n) -> geometry
#   geometry_filter_path(mesh, "room/armchair")   -> geometry
#   geometry_without_path(mesh, "room/armchair")  -> geometry
#   geometry_count_path(mesh, "room/armchair")    -> f32
#       (face-group provenance paths, v0.75; same naming and
#        segment-boundary selection semantics as instances)
#   prototypes_bind(table, "shape", geometry) -> prototypes
#   prototypes_bind_paint(table, "shape", geometry, "cover")
#       -> prototypes
#   prototypes_has(table, "shape") -> bool
#       (prototype binding table, v0.94; rebinding a shape
#        replaces the earlier entry, last wins; the _paint form
#        (v1.02) scopes the element material to the prototype
#        faces under the given internal path)
SPECIAL_BUILTINS = {"array_len", "instances_one",
                    "instances_one_material", "instances_filter",
                    "instances_without", "instances_rename",
                    "instances_count_shape", "instances_prefix",
                    "instances_prefix_numbered",
                    "instances_filter_path", "instances_without_path",
                    "instances_count_path",
                    "geometry_prefix", "geometry_prefix_numbered",
                    "geometry_filter_path", "geometry_without_path",
                    "geometry_count_path",
                    "prototypes_bind", "prototypes_bind_paint",
                    "prototypes_has"}
ALL_BUILTIN_NAMES = set(BUILTINS) | SPECIAL_BUILTINS

# Shape names appear in machine-readable output lines, so they must not
# contain whitespace or other separators.
SHAPE_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*\Z")
# A provenance path is shape-name-like segments joined by '/'
# (v0.20). Segments may start with a digit so collect indices are
# addressable literally ("chair/2"). No empty segment, no leading
# or trailing '/'.
PATH_NAME_RE = re.compile(
    r"[A-Za-z0-9_][A-Za-z0-9_.\-]*"
    r"(?:/[A-Za-z0-9_][A-Za-z0-9_.\-]*)*\Z")
# A note key (v0.39) appears bare in machine-readable output, like a
# shape name: one segment, no spaces, no '/'.
NOTE_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]*\Z")

CONSTANTS = {"pi": "f32", "tau": "f32"}


def is_struct(ty):
    return isinstance(ty, tuple) and ty[0] == "struct"


def is_array(ty):
    return isinstance(ty, tuple) and ty[0] == "array"


def type_name(ty):
    if is_struct(ty):
        return f"outputs of compound '{ty[1]}'"
    if is_array(ty):
        return f"{ty[1]}[]"
    return ty


def _mix_hint(ty, expected):
    """Hint for the classic miswirings between look-alike types."""
    if {ty, expected} == {"shape", "path"}:
        return ("; a shape name and a provenance path are "
                "different types and do not mix (a one-segment "
                "literal is a shape unless the context expects "
                "a path)")
    if {ty, expected} == {"frame", "mat4"}:
        return ("; a frame is a rigid connection frame and a "
                "mat4 is a general transform (scale/shear "
                "allowed) -- they do not mix implicitly; convert "
                "explicitly with frame_of(...) / mat4_of(...), "
                "or build the frame with a frame_* constructor")
    if "quat" in (ty, expected) and {ty, expected} <= {
            "quat", "mat4", "frame"}:
        return ("; a quat is a rotation only (no translation "
                "or scale) -- convert explicitly with "
                "mat4_of(q) / frame_of(q), or extract one with "
                "quat_of_mat4(...) / quat_of_frame(...)")
    return ""


def _suggest(name, candidates):
    m = difflib.get_close_matches(name, list(candidates), n=1, cutoff=0.6)
    return f" (did you mean '{m[0]}'?)" if m else ""


class Checker:
    def __init__(self, program):
        self.program = program
        self._note_keys = set()  # (target, key) pairs, v0.39
        self.compounds = {}
        for c in program.compounds:
            if c.name in ALL_BUILTIN_NAMES:
                raise CompileError(
                    f"compound name '{c.name}' collides with a builtin", c.line, c.col)
            if c.name in self.compounds:
                raise CompileError(
                    f"duplicate compound '{c.name}'", c.line, c.col)
            self.compounds[c.name] = c
            for ports, what in ((c.inputs, "input"), (c.outputs, "output")):
                seen = set()
                for p in ports:
                    if p.name in seen:
                        raise CompileError(
                            f"duplicate {what} port '{p.name}' in compound "
                            f"'{c.name}'", p.line, p.col)
                    seen.add(p.name)
            if not c.outputs:
                raise CompileError(
                    f"compound '{c.name}' must declare at least one output port",
                    c.line, c.col)

    def check(self):
        self._check_call_cycles()
        for c in self.program.compounds:
            try:
                self._check_compound(c)
            except CompileError as e:
                if e.file is None and c.source_file:
                    e.file = c.source_file
                    e.args = (f"{e.file}:{e.line}:{e.col}: {e.msg}",)
                raise
        # Scene parameters (v0.64) -- the evaluation time and any
        # typed host inputs -- are ordinary typed inputs in scope
        # for the whole scene block. Like compound inputs they
        # belong to the block's local names, so a same-type
        # sequential rebinding of one is allowed (v1.03) while
        # shadowing from a nested block stays an error.
        env = {p.name: p.ty for p in self.program.scene_params}
        try:
            self._check_scene(self.program.scene, env,
                              set(env))
        except CompileError as e:
            if e.file is None and self.program.scene_file:
                e.file = self.program.scene_file
                e.args = (f"{e.file}:{e.line}:{e.col}: {e.msg}",)
            raise
        return self.program

    # ---- compound call graph must be acyclic (whole-graph inlining) ----
    def _check_call_cycles(self):
        graph = {name: set() for name in self.compounds}
        for c in self.program.compounds:
            for stmt in c.body:
                if isinstance(stmt, (A.Let, A.Require)):
                    exprs = [stmt.expr]
                else:
                    exprs = stmt.exprs
                for e in exprs:
                    for callee in self._calls_in(e):
                        if callee in graph:
                            graph[c.name].add(callee)
        WHITE, GRAY, BLACK = 0, 1, 2
        color = {n: WHITE for n in graph}

        def visit(n, path):
            color[n] = GRAY
            for m in graph[n]:
                if color[m] == GRAY:
                    cycle = " -> ".join(path + [n, m])
                    c = self.compounds[n]
                    raise CompileError(
                        f"compound call cycle: {cycle} "
                        "(compounds must form a DAG)", c.line, c.col)
                if color[m] == WHITE:
                    visit(m, path + [n])
            color[n] = BLACK

        for n in graph:
            if color[n] == WHITE:
                visit(n, [])

    def _calls_in(self, expr):
        if isinstance(expr, A.Call):
            yield expr.name
            for a in expr.args:
                yield from self._calls_in(a)
        elif isinstance(expr, A.Binary):
            yield from self._calls_in(expr.lhs)
            yield from self._calls_in(expr.rhs)
        elif isinstance(expr, A.Unary):
            yield from self._calls_in(expr.expr)
        elif isinstance(expr, A.Field):
            yield from self._calls_in(expr.obj)
        elif isinstance(expr, A.If):
            yield from self._calls_in(expr.cond)
            yield from self._calls_in(expr.then)
            yield from self._calls_in(expr.els)
        elif isinstance(expr, A.Collect):
            yield from self._calls_in(expr.count)
            yield from self._calls_in(expr.body)
        elif isinstance(expr, A.Fold):
            yield from self._calls_in(expr.count)
            yield from self._calls_in(expr.initial)
            yield from self._calls_in(expr.body)
        elif isinstance(expr, A.Block):
            for s in expr.stmts:
                yield from self._calls_in(s.expr)
            yield from self._calls_in(expr.expr)
        elif isinstance(expr, A.ArrayLit):
            for e in expr.elems:
                yield from self._calls_in(e)
        elif isinstance(expr, A.Index):
            yield from self._calls_in(expr.obj)
            yield from self._calls_in(expr.index)

    # ---- bodies ----
    def _check_compound(self, c):
        env = {p.name: p.ty for p in c.inputs}
        locals_ = set(env)
        returns = [s for s in c.body if isinstance(s, A.Return)]
        if len(returns) != 1 or not c.body or not isinstance(c.body[-1], A.Return):
            raise CompileError(
                f"compound '{c.name}' must end with exactly one return statement",
                c.line, c.col)
        for stmt in c.body:
            if isinstance(stmt, A.Let):
                self._check_let(stmt, env, locals_)
            elif isinstance(stmt, A.Require):
                ty = self._check_expr(stmt.expr, env)
                if ty != "bool":
                    raise CompileError(
                        f"require in compound '{c.name}' expects a "
                        f"bool precondition, got {type_name(ty)}",
                        stmt.expr.line, stmt.expr.col)
            else:  # Return
                stmt.exprs = self._resolve_named_return(stmt, c)
                for expr, port in zip(stmt.exprs, c.outputs):
                    ty = self._check_expr(expr, env, expected=port.ty)
                    if ty != port.ty:
                        hint = _mix_hint(ty, port.ty)
                        raise CompileError(
                            f"return value for output port '{port.name}' of "
                            f"compound '{c.name}': expected {type_name(port.ty)}, "
                            f"got {type_name(ty)}{hint}",
                            expr.line, expr.col)

    def _resolve_named_return(self, stmt, c):
        """Bind positional + named return values to c's output ports
        (v0.25, mirror of _resolve_named_args). Positional values
        fill ports in declaration order (the parser has already
        forbidden positional after named); named values bind by port
        name in any order. Returns the value expressions reordered
        into port order. Every port must be given exactly once --
        there are no default values."""
        if all(entry is None for entry in stmt.names):
            if len(stmt.exprs) != len(c.outputs):
                raise CompileError(
                    f"compound '{c.name}' returns {len(stmt.exprs)} value(s) "
                    f"but declares {len(c.outputs)} output port(s) "
                    f"({', '.join(p.name for p in c.outputs)})",
                    stmt.line, stmt.col)
            return stmt.exprs
        bound = {}  # port name -> value expr
        positional = 0
        for expr, entry in zip(stmt.exprs, stmt.names):
            if entry is None:
                if positional >= len(c.outputs):
                    raise CompileError(
                        f"compound '{c.name}' declares "
                        f"{len(c.outputs)} output port(s) "
                        f"({', '.join(p.name for p in c.outputs)}), "
                        f"but the return gives more values",
                        stmt.line, stmt.col)
                bound[c.outputs[positional].name] = expr
                positional += 1
                continue
            name, line, col = entry
            if name not in {p.name for p in c.outputs}:
                ports = (", ".join(p.name for p in c.outputs)
                         or "none")
                raise CompileError(
                    f"compound '{c.name}' has no output port "
                    f"'{name}'"
                    + _suggest(name, [p.name for p in c.outputs])
                    + f"; output ports are {ports}", line, col)
            if name in bound:
                how = ("already given by a positional value"
                       if c.outputs.index(
                           next(p for p in c.outputs
                                if p.name == name)) < positional
                       else "given twice")
                raise CompileError(
                    f"output port '{name}' of compound '{c.name}' "
                    f"is {how} in the return", line, col)
            bound[name] = expr
        missing = [p.name for p in c.outputs if p.name not in bound]
        if missing:
            raise CompileError(
                f"return of compound '{c.name}' is missing "
                f"value(s) for output port(s): "
                f"{', '.join(missing)} (all output ports must be "
                "given; there are no default values)",
                stmt.line, stmt.col)
        return [bound[p.name] for p in c.outputs]

    def _check_let(self, stmt, env, locals_):
        """Bind one name (or destructured port names) in a block.

        Shadowing stays prohibited (v0.1): a nested block may not
        reuse an outer name, and collect/for/fold variables may
        not reuse any visible name. What v1.03 adds is the
        sequential rebinding of a name defined in this same
        block (input ports and scene parameters count as defined
        here), provided the type does not change:

            let table = prototypes_empty();
            let table = prototypes_bind(table, "leg", turned);
            let parts = paint_shape(parts, "leg", c, 1.0, 0.5).parts;

        Experiments 9/10 wrote these accumulator chains as
        13-deep nesting or numbered names (painted, painted2,
        painted3) because rebinding was an error; the linear
        form keeps one transformation per line, so inserting or
        deleting a step is a local edit and the diff shows
        exactly the step that changed. The right-hand side is
        checked against the previous binding, so it may read the
        old value. A type change is still an error -- a name
        stands for one kind of value for the whole block -- and
        codegen needs no change: each let already produces a
        fresh SSA value and overwrites the environment entry.
        """
        seen = set()
        for name in stmt.names:
            if name in seen:
                raise CompileError(
                    f"name '{name}' is given twice in one let",
                    stmt.line, stmt.col)
            seen.add(name)
            if name in env and name not in locals_:
                raise CompileError(
                    f"'{name}' is already defined in an outer scope "
                    "(shadowing is not allowed); use a new name",
                    stmt.line, stmt.col)
        expected = None
        if not stmt.destructure and stmt.names[0] in locals_:
            # Rebinding: type literals on the right-hand side
            # against the type the name already stands for, so
            # `let i = 2;` after an i32 binding stays i32.
            expected = env[stmt.names[0]]
        if stmt.annotation is not None:
            # Type annotation (v1.33): `let cols: i32 = 9;`
            # Experiment 13's friction was that an unannotated
            # let has no expected type, so `let cols = 9;`
            # bound f32 and the count could not be named for
            # later i32 use (% cycles, range). The annotation
            # supplies the expected type exactly as a port
            # does; it must agree with a rebinding's existing
            # type, and the right-hand side must actually have
            # the annotated type (no implicit conversion --
            # `let n: i32 = 1.5;` is an error, write i32(1.5)).
            if expected is not None and expected != stmt.annotation:
                raise CompileError(
                    f"annotation on rebinding '{stmt.names[0]}' says "
                    f"{type_name(stmt.annotation)} but the name already "
                    f"stands for {type_name(expected)}; a sequential "
                    "rebinding must keep the same type",
                    stmt.line, stmt.col)
            expected = stmt.annotation
        ty = self._check_expr(stmt.expr, env, expected=expected)
        if stmt.annotation is not None and ty != stmt.annotation:
            hint = _mix_hint(ty, stmt.annotation)
            raise CompileError(
                f"let '{stmt.names[0]}' is annotated "
                f"{type_name(stmt.annotation)} but the value is "
                f"{type_name(ty)}{hint}",
                stmt.expr.line, stmt.expr.col)
        if not stmt.destructure:
            name = stmt.names[0]
            self._bind_name(stmt, env, locals_, name, ty)
            return
        if not is_struct(ty):
            raise CompileError(
                f"cannot destructure {type_name(ty)} into "
                f"{len(stmt.names)} names; destructuring works on compound "
                "call results", stmt.line, stmt.col)
        comp = self.compounds[ty[1]]
        if len(stmt.names) != len(comp.outputs):
            raise CompileError(
                f"compound '{comp.name}' has {len(comp.outputs)} output "
                f"port(s) ({', '.join(p.name for p in comp.outputs)}), "
                f"but {len(stmt.names)} names were given",
                stmt.line, stmt.col)
        for name, port in zip(stmt.names, comp.outputs):
            self._bind_name(stmt, env, locals_, name, port.ty)

    def _bind_name(self, stmt, env, locals_, name, ty):
        if name in locals_ and env[name] != ty:
            raise CompileError(
                f"rebinding '{name}' changes its type from "
                f"{type_name(env[name])} to {type_name(ty)}; a "
                "sequential rebinding must keep the same type -- "
                "use a new name for a different value",
                stmt.line, stmt.col)
        env[name] = ty
        locals_.add(name)

    def _check_note(self, stmt):
        """note "key" "text"; / note "target" "key" "text"; (v0.39).

        Semantic annotation: intent that cannot be asserted (which
        wall has the windows, which chair is for guests), kept
        machine-readable instead of living only in comments. Key
        and target are compile-time symbols like shape names / paths
        (they appear bare in output); text is a free literal. One
        note per (target, key): a second note on the same pair is
        ambiguous intent, so it is an error rather than last-wins.
        Notes never affect evaluation."""
        if stmt.target is not None and \
                not PATH_NAME_RE.match(stmt.target):
            raise CompileError(
                f"invalid note target {stmt.target!r}: a provenance "
                "path of segments (letters, digits, '_', '.', '-') "
                "joined by '/' (no spaces; it appears in "
                "machine-readable output)", stmt.line, stmt.col)
        if not NOTE_KEY_RE.match(stmt.key):
            raise CompileError(
                f"invalid note key {stmt.key!r}: use letters, "
                "digits, '_', '.', '-' starting with a letter or "
                "'_' (no spaces, no '/'; the key appears in "
                "machine-readable output)", stmt.line, stmt.col)
        if not stmt.text:
            raise CompileError(
                "note text must not be empty: a note records intent, "
                "e.g. note \"window_side\" \"the -Z wall has the "
                "windows\";", stmt.line, stmt.col)
        pair = (stmt.target, stmt.key)
        if pair in self._note_keys:
            where = (f" on '{stmt.target}'" if stmt.target else "")
            raise CompileError(
                f"duplicate note '{stmt.key}'{where}: one note per "
                "(target, key), so the recorded intent stays "
                "unambiguous; merge the texts or use another key",
                stmt.line, stmt.col)
        self._note_keys.add(pair)

    def _check_scene(self, stmts, env, locals_):
        for stmt in stmts:
            if isinstance(stmt, A.Let):
                self._check_let(stmt, env, locals_)
            elif isinstance(stmt, A.Instance):
                ty = self._check_expr(stmt.expr, env)
                if stmt.kind == "instanced":
                    # instanced <parts> with <table>; (v0.98): the
                    # part set and its prototypes table are emitted
                    # together so an exit can share one prototype
                    # geometry per shape kind. Same locality as
                    # instances_to_geometry(parts, table): the
                    # binding means something only at this site.
                    if ty != "instances":
                        hint = ""
                        if ty == "mat4":
                            hint = ("; a single transform has no "
                                    "shape kind to bind -- use "
                                    "'instance <expr>;' for it")
                        elif ty == "geometry":
                            hint = ("; the table binds shape kinds "
                                    "of an instances value -- bake "
                                    "with instances_to_geometry(parts, "
                                    "table) and emit that with "
                                    "'geometry <expr>;'")
                        raise CompileError(
                            f"instanced statement expects an "
                            f"instances value, got "
                            f"{type_name(ty)}{hint}",
                            stmt.expr.line, stmt.expr.col)
                    table_ty = self._check_expr(stmt.table, env)
                    if table_ty != "prototypes":
                        raise CompileError(
                            f"instanced statement expects a "
                            f"prototypes table after 'with', got "
                            f"{type_name(table_ty)}; build one with "
                            f"prototypes_empty() and "
                            f"prototypes_bind(...)",
                            stmt.table.line, stmt.table.col)
                elif stmt.kind == "geometry":
                    if ty != "geometry":
                        hint = ""
                        if is_struct(ty):
                            ports = ", ".join(
                                f"'.{p.name}'"
                                for p in self.compounds[ty[1]].outputs)
                            hint = f"; select an output port ({ports})"
                        elif ty in ("mat4", "instances"):
                            hint = "; use 'instance <expr>;' for those"
                        elif ty == "splats":
                            hint = "; use 'splats <expr>;' for those"
                        elif ty == "field":
                            hint = ("; extract a mesh first with "
                                    "field_to_geometry(<expr>, min, max, "
                                    "cells)")
                        raise CompileError(
                            f"geometry statement expects a geometry "
                            f"value, got {type_name(ty)}{hint}",
                            stmt.expr.line, stmt.expr.col)
                    if stmt.name is not None and \
                            not SHAPE_NAME_RE.match(stmt.name):
                        raise CompileError(
                            f"invalid geometry name {stmt.name!r}: use "
                            "letters, digits, '_', '.', '-' (no spaces; "
                            "the name appears in machine-readable "
                            "output)", stmt.line, stmt.col)
                elif stmt.kind == "splats":
                    if ty != "splats":
                        hint = ""
                        if is_struct(ty):
                            ports = ", ".join(
                                f"'.{p.name}'"
                                for p in self.compounds[ty[1]].outputs)
                            hint = f"; select an output port ({ports})"
                        elif ty in ("mat4", "instances"):
                            hint = "; use 'instance <expr>;' for those"
                        elif ty == "geometry":
                            hint = "; use 'geometry <expr>;' for those"
                        elif ty == "field":
                            hint = ("; sample the surface first with "
                                    "field_to_splats(<expr>, min, max, "
                                    "cells, size, opacity, color)")
                        raise CompileError(
                            f"splats statement expects a splats value, "
                            f"got {type_name(ty)}{hint}",
                            stmt.expr.line, stmt.expr.col)
                elif ty == "splats":
                    raise CompileError(
                        "instance statement does not emit a splats "
                        "value; use 'splats <expr>;'",
                        stmt.expr.line, stmt.expr.col)
                elif ty == "geometry":
                    raise CompileError(
                        "instance statement does not emit a geometry "
                        "value; use 'geometry <expr>;'",
                        stmt.expr.line, stmt.expr.col)
                elif ty == "field":
                    raise CompileError(
                        "instance statement does not emit a field "
                        "value; extract a mesh with "
                        "field_to_geometry(<expr>, min, max, cells) "
                        "and emit that with 'geometry <expr>;'",
                        stmt.expr.line, stmt.expr.col)
                elif ty == "instances":
                    if stmt.name is not None:
                        raise CompileError(
                            "instance statement with an instances value "
                            "cannot take a name; shape names are carried "
                            "by the value itself",
                            stmt.line, stmt.col)
                elif ty != "mat4":
                    hint = ""
                    if ty == "frame":
                        hint = ("; a frame is not a part transform "
                                "-- emit frame * parts, or convert "
                                "with mat4_of(...) if a single "
                                "scaled part is really meant")
                    if is_array(ty):
                        hint = ("; index it (<expr>[i]) or collect "
                                "over its elements first")
                    if is_struct(ty):
                        ports = ", ".join(
                            f"'.{p.name}'" for p in self.compounds[ty[1]].outputs)
                        hint = f"; select an output port ({ports})"
                    raise CompileError(
                        f"instance expects a mat4 transform or an "
                        f"instances value, got {type_name(ty)}{hint}",
                        stmt.expr.line, stmt.expr.col)
            elif isinstance(stmt, A.Output):
                ty = self._check_expr(stmt.expr, env)
                if is_struct(ty):
                    raise CompileError(
                        f"output expects a single value, got {type_name(ty)}; "
                        "select one output port with '.name'",
                        stmt.expr.line, stmt.expr.col)
                if ty == "instances":
                    raise CompileError(
                        "output does not accept an instances value; use "
                        "'instance <expr>;' to emit it or "
                        "instances_count(<expr>) for its size",
                        stmt.expr.line, stmt.expr.col)
                if ty == "splats":
                    raise CompileError(
                        "output does not accept a splats value; use "
                        "'splats <expr>;' to emit it or "
                        "splats_count(<expr>) for its size",
                        stmt.expr.line, stmt.expr.col)
                if ty == "geometry":
                    raise CompileError(
                        "output does not accept a geometry value; use "
                        "'geometry <expr>;' to emit it or "
                        "geometry_face_count(<expr>) for its size",
                        stmt.expr.line, stmt.expr.col)
                if ty == "field":
                    raise CompileError(
                        "output does not accept a field value; use "
                        "field_eval(<expr>, point) for a distance or "
                        "field_to_geometry(<expr>, min, max, cells) "
                        "to extract a mesh",
                        stmt.expr.line, stmt.expr.col)
                if ty == "prototypes":
                    raise CompileError(
                        "output does not accept a prototypes value; "
                        "apply it with instances_to_geometry(parts, "
                        "table), emit it with 'instanced parts with "
                        "table;', or use prototypes_count(<expr>) "
                        "for its size",
                        stmt.expr.line, stmt.expr.col)
                if is_array(ty):
                    raise CompileError(
                        f"output does not accept an array value "
                        f"({type_name(ty)}); use array_len(<expr>) "
                        "for its length or <expr>[i] for an element",
                        stmt.expr.line, stmt.expr.col)
            elif isinstance(stmt, A.Assert):
                ty = self._check_expr(stmt.expr, env)
                if ty != "bool":
                    raise CompileError(
                        f"assert expects a bool, got {type_name(ty)}",
                        stmt.expr.line, stmt.expr.col)
            elif isinstance(stmt, A.Note):
                self._check_note(stmt)
            elif isinstance(stmt, A.For):
                ty = self._check_expr(stmt.count, env, expected="i32")
                if ty not in ("f32", "i32"):
                    raise CompileError(
                        f"range() count must be f32 or i32, got "
                        f"{type_name(ty)}",
                        stmt.count.line, stmt.count.col)
                stmt.var_ty = ty
                if stmt.var in env:
                    raise CompileError(
                        f"loop variable '{stmt.var}' shadows an existing name",
                        stmt.line, stmt.col)
                inner = dict(env)
                inner[stmt.var] = ty
                # The loop body is a nested block: its own lets
                # may rebind each other sequentially, but outer
                # names (and the loop variable) may not be
                # shadowed or rebound here.
                self._check_scene(stmt.body, inner, set())

    # ---- expressions ----
    def _check_expr(self, expr, env, expected=None):
        # `expected` is the type the surrounding context wants, used
        # only to type literals: integer-form literals (v0.34: `4`
        # is i32 where an i32 is expected, f32 elsewhere) and
        # one-segment string literals (v0.52: a path where a path
        # is expected, a shape elsewhere). It never converts a
        # non-literal value.
        ty = self._check_expr_inner(expr, env, expected)
        expr.ty = ty
        return ty

    @staticmethod
    def _is_int_lit(expr):
        return isinstance(expr, A.Num) and expr.int_value is not None

    def _check_expr_inner(self, expr, env, expected=None):
        if isinstance(expr, A.Num):
            if expected in ("i32", "-i32") and expr.int_value is not None:
                limit = 2**31 if expected == "-i32" else 2**31 - 1
                if expr.int_value > limit:
                    raise CompileError(
                        f"integer literal {expr.int_value} is out of "
                        f"i32 range", expr.line, expr.col)
                return "i32"
            return "f32"
        if isinstance(expr, A.Bool):
            return "bool"
        if isinstance(expr, A.Str):
            # A string literal in expression position is a shape
            # literal (v0.51, one segment) or a path literal
            # (v0.52, segments joined by '/'). The context decides
            # the ambiguous one-segment case: a shape unless a
            # path is expected (path port / path builtin), the
            # same contextual typing as integer literals (v0.34).
            # A literal with '/' is a path, and is an error where
            # a shape is expected -- the two types do not mix.
            if expected == "path" or (expected != "shape"
                                      and "/" in expr.value):
                if not PATH_NAME_RE.match(expr.value):
                    raise CompileError(
                        f"invalid provenance path {expr.value!r}: "
                        "segments of letters, digits, '_', '.', "
                        "'-' joined by '/' (no spaces, no empty "
                        "segment, no leading or trailing '/'; the "
                        "path appears in machine-readable output; "
                        "there is no string type -- a string "
                        "literal in an expression is a shape name "
                        "or a provenance path, and assert labels "
                        "and note key/target/text are statement "
                        "literals, not values)",
                        expr.line, expr.col)
                return "path"
            if not SHAPE_NAME_RE.match(expr.value):
                hint = ("; that is a provenance path (type "
                        "'path'), not a shape name -- shape names "
                        "are one segment, and the two types do "
                        "not mix"
                        if "/" in expr.value else
                        "; there is no string type -- a string "
                        "literal in an expression is a shape name "
                        "or a provenance path (assert labels and "
                        "note key/target/text are statement "
                        "literals, not values)")
                raise CompileError(
                    f"invalid shape name {expr.value!r}: use "
                    "letters, digits, '_', '.', '-' (no spaces, "
                    "no '/'; the name appears in machine-readable "
                    f"output){hint}",
                    expr.line, expr.col)
            return "shape"
        if isinstance(expr, A.Var):
            if expr.name in CONSTANTS and expr.name not in env:
                return CONSTANTS[expr.name]
            if expr.name not in env:
                raise CompileError(
                    f"unknown name '{expr.name}'"
                    + _suggest(expr.name, env.keys()),
                    expr.line, expr.col)
            return env[expr.name]
        if isinstance(expr, A.Call):
            return self._check_call(expr, env)
        if isinstance(expr, A.Field):
            obj_ty = self._check_expr(expr.obj, env)
            if is_struct(obj_ty):
                comp = self.compounds[obj_ty[1]]
                for idx, p in enumerate(comp.outputs):
                    if p.name == expr.name:
                        expr.port_index = idx
                        return p.ty
                raise CompileError(
                    f"compound '{comp.name}' has no output port '{expr.name}'"
                    + _suggest(expr.name, [p.name for p in comp.outputs]),
                    expr.line, expr.col)
            if obj_ty == "vec3" and expr.name in ("x", "y", "z"):
                return "f32"
            if obj_ty == "quat" and expr.name in ("x", "y", "z", "w"):
                return "f32"
            hint = ""
            if is_array(obj_ty):
                hint = ("; index an array with a[i] and take its "
                        "length with array_len(a)")
            raise CompileError(
                f"{type_name(obj_ty)} has no field '{expr.name}'{hint}",
                expr.line, expr.col)
        if isinstance(expr, A.Unary):
            # -2147483648: the literal alone is out of i32 range,
            # negated it is the minimum; "-i32" expected marks that.
            inner_expected = "-i32" if (expr.op == "-"
                                        and expected == "i32") else expected
            ty = self._check_expr(expr.expr, env, expected=inner_expected)
            if expr.op == "-" and ty in ("f32", "i32", "vec3"):
                return ty
            if expr.op == "!" and ty == "bool":
                return "bool"
            hint = ("; -q is the same rotation as q (double "
                    "cover), so negation is not offered -- use "
                    "quat_inverse(q) for the opposite rotation"
                    if expr.op == "-" and ty == "quat" else "")
            raise CompileError(
                f"unary '{expr.op}' does not apply to {type_name(ty)}"
                f"{hint}",
                expr.line, expr.col)
        if isinstance(expr, A.Binary):
            return self._check_binary(expr, env, expected)
        if isinstance(expr, A.If):
            cond_ty = self._check_expr(expr.cond, env)
            if cond_ty != "bool":
                raise CompileError(
                    f"if condition must be bool, got {type_name(cond_ty)}",
                    expr.cond.line, expr.cond.col)
            then_ty = self._check_expr(expr.then, env, expected=expected)
            else_expected = expected or (then_ty if then_ty == "i32"
                                         else None)
            else_ty = self._check_expr(expr.els, env,
                                       expected=else_expected)
            if else_ty == "i32" and then_ty == "f32" \
                    and self._is_int_lit(expr.then):
                then_ty = self._check_expr(expr.then, env, expected="i32")
            # A one-segment literal adapts to a path branch (v0.52),
            # like an integer literal adapts to an i32 branch.
            if {then_ty, else_ty} == {"shape", "path"}:
                if then_ty == "shape" and isinstance(expr.then, A.Str):
                    then_ty = self._check_expr(expr.then, env,
                                               expected="path")
                elif else_ty == "shape" \
                        and isinstance(expr.els, A.Str):
                    else_ty = self._check_expr(expr.els, env,
                                               expected="path")
            if then_ty != else_ty:
                raise CompileError(
                    f"if branches must have the same type: then branch is "
                    f"{type_name(then_ty)}, else branch is {type_name(else_ty)}",
                    expr.line, expr.col)
            return then_ty
        if isinstance(expr, A.Collect):
            count_ty = self._check_expr(expr.count, env, expected="i32")
            if count_ty not in ("f32", "i32"):
                raise CompileError(
                    f"collect range() count must be f32 or i32, got "
                    f"{type_name(count_ty)}",
                    expr.count.line, expr.count.col)
            expr.var_ty = count_ty
            if expr.var in env:
                raise CompileError(
                    f"collect variable '{expr.var}' shadows an existing name",
                    expr.line, expr.col)
            inner = dict(env)
            inner[expr.var] = count_ty
            body_ty = self._check_expr(expr.body, inner)
            if body_ty in ("instances", "splats", "geometry",
                           "field"):
                return body_ty  # merge the set each iteration
            if body_ty in ("f32", "i32", "vec3", "mat4", "quat"):
                # append each iteration's value (v0.27): collect is
                # also how arrays are built procedurally
                return ("array", body_ty)
            raise CompileError(
                f"collect body must produce an instances, splats, "
                f"geometry or field value (merged), or an f32, i32, "
                f"vec3, mat4 or quat value (collected into an "
                f"array), got "
                f"{type_name(body_ty)}"
                + (f" ({body_ty} values are passed and compared, "
                   f"not collected; there is no {body_ty}[] yet "
                   "-- select with if inside the body instead)"
                   if body_ty in ("shape", "path") else ""),
                expr.body.line, expr.body.col)
        if isinstance(expr, A.Fold):
            return self._check_fold(expr, env)
        if isinstance(expr, A.ArrayLit):
            if not expr.elems:
                raise CompileError(
                    "empty array literal [] has no element type to "
                    "infer; write array_empty_f32(), "
                    "array_empty_i32(), array_empty_vec3(), "
                    "array_empty_mat4() or array_empty_quat() "
                    "(like instances_empty())",
                    expr.line, expr.col)
            elem_expected = expected[1] if is_array(expected) else None
            elem_tys = [self._check_expr(e, env, expected=elem_expected)
                        for e in expr.elems]
            if "i32" in elem_tys:
                # integer literals adapt to i32 elements
                elem_tys = [
                    self._check_expr(e, env, expected="i32")
                    if ty == "f32" and self._is_int_lit(e) else ty
                    for e, ty in zip(expr.elems, elem_tys)]
            elem_ty = elem_tys[0]
            if elem_ty not in ("f32", "i32", "vec3", "mat4", "quat"):
                raise CompileError(
                    f"array elements must be f32, i32, vec3, mat4 "
                    f"or quat, "
                    f"got {type_name(elem_ty)} (arrays of "
                    f"{type_name(elem_ty)} are not supported yet)",
                    expr.elems[0].line, expr.elems[0].col)
            for e, ty in zip(expr.elems[1:], elem_tys[1:]):
                if ty != elem_ty:
                    raise CompileError(
                        f"array literal elements must all have the "
                        f"same type: first element is {elem_ty}, "
                        f"this one is {type_name(ty)}",
                        e.line, e.col)
            return ("array", elem_ty)
        if isinstance(expr, A.Index):
            obj_ty = self._check_expr(expr.obj, env)
            index_ty = self._check_expr(expr.index, env, expected="i32")
            if not is_array(obj_ty):
                raise CompileError(
                    f"indexing a[i] needs an array value, got "
                    f"{type_name(obj_ty)}",
                    expr.obj.line, expr.obj.col)
            if index_ty not in ("f32", "i32"):
                raise CompileError(
                    f"array index must be f32 or i32, got "
                    f"{type_name(index_ty)}",
                    expr.index.line, expr.index.col)
            return obj_ty[1]
        if isinstance(expr, A.Block):
            inner = dict(env)
            block_locals = set()
            for stmt in expr.stmts:
                self._check_let(stmt, inner, block_locals)
            return self._check_expr(expr.expr, inner, expected=expected)
        raise AssertionError(f"unknown node {expr!r}")

    # ---- fold: pure state transition S(i+1) = body(S(i), i) (v0.11) ----
    def _struct_signature(self, ty):
        """[(port name, port type)] for a compound-output struct type."""
        comp = self.compounds[ty[1]]
        return [(p.name, p.ty) for p in comp.outputs]

    def _same_state_type(self, a, b):
        # State bundles are structural: the initial state and the step
        # compound are usually different compounds, but if their output
        # ports agree in name/type/order the values are interchangeable.
        if a == b:
            return True
        if is_struct(a) and is_struct(b):
            return self._struct_signature(a) == self._struct_signature(b)
        return False

    def _is_cacheable_type(self, ty):
        """Checkpoint states / captured parameters must serialize to
        plain bytes: numbers, bools, vectors, matrices, arrays of
        those (v0.45: count + packed elements; the length may differ
        from the initial state's, e.g. a growing scan), and structs
        of those. instances/splats/geometry/field are runtime values
        with identity (shape names, paths, tree structure) and
        cannot; neither can shape / path (v0.51/v0.52 -- a name,
        not bytes; a fold that switches names per step runs
        uncached).
        The same predicate decides which folds get per-step
        arena generation resets in codegen."""
        if ty in ("f32", "i32", "bool", "vec3", "mat4", "quat"):
            return True
        if is_array(ty):
            return ty[1] in ("f32", "i32", "vec3", "mat4", "quat")
        if is_struct(ty):
            return all(self._is_cacheable_type(t)
                       for _, t in self._struct_signature(ty))
        return False

    def _free_vars(self, expr, bound, env, out):
        """Names from env that expr reads, in first-appearance order.
        These are the fold body's captured parameters; with the initial
        state they form the checkpoint cache key."""
        if isinstance(expr, A.Var):
            if (expr.name in env and expr.name not in bound
                    and expr.name not in out):
                out.append(expr.name)
        elif isinstance(expr, A.Call):
            for a in expr.args:
                self._free_vars(a, bound, env, out)
        elif isinstance(expr, A.Binary):
            self._free_vars(expr.lhs, bound, env, out)
            self._free_vars(expr.rhs, bound, env, out)
        elif isinstance(expr, A.Unary):
            self._free_vars(expr.expr, bound, env, out)
        elif isinstance(expr, A.Field):
            self._free_vars(expr.obj, bound, env, out)
        elif isinstance(expr, A.If):
            self._free_vars(expr.cond, bound, env, out)
            self._free_vars(expr.then, bound, env, out)
            self._free_vars(expr.els, bound, env, out)
        elif isinstance(expr, A.Collect):
            self._free_vars(expr.count, bound, env, out)
            self._free_vars(expr.body, bound | {expr.var}, env, out)
        elif isinstance(expr, A.Fold):
            self._free_vars(expr.count, bound, env, out)
            self._free_vars(expr.initial, bound, env, out)
            self._free_vars(expr.body,
                            bound | {expr.var, expr.state_var}, env, out)
        elif isinstance(expr, A.Block):
            inner = set(bound)
            for stmt in expr.stmts:
                self._free_vars(stmt.expr, inner, env, out)
                inner.update(stmt.names)
            self._free_vars(expr.expr, inner, env, out)
        elif isinstance(expr, A.ArrayLit):
            for e in expr.elems:
                self._free_vars(e, bound, env, out)
        elif isinstance(expr, A.Index):
            self._free_vars(expr.obj, bound, env, out)
            self._free_vars(expr.index, bound, env, out)

    def _check_fold(self, expr, env):
        count_ty = self._check_expr(expr.count, env, expected="i32")
        if count_ty not in ("f32", "i32"):
            raise CompileError(
                f"fold range() count must be f32 or i32, got "
                f"{type_name(count_ty)}",
                expr.count.line, expr.count.col)
        expr.var_ty = count_ty
        for name, what in ((expr.var, "fold variable"),
                           (expr.state_var, "fold state variable")):
            if name in env:
                raise CompileError(
                    f"{what} '{name}' shadows an existing name",
                    expr.line, expr.col)
        if expr.var == expr.state_var:
            raise CompileError(
                f"fold step variable and state variable must differ, "
                f"both are '{expr.var}'", expr.line, expr.col)
        if expr.checkpoint is not None:
            cp = expr.checkpoint
            if cp < 1 or cp != int(cp):
                raise CompileError(
                    f"fold checkpoint interval must be a positive whole "
                    f"number of steps, got {cp:g}",
                    expr.line, expr.col)
            expr.checkpoint = int(cp)
        initial_ty = self._check_expr(expr.initial, env)
        inner = dict(env)
        inner[expr.var] = count_ty
        inner[expr.state_var] = initial_ty
        body_ty = self._check_expr(
            expr.body, inner,
            expected=initial_ty if initial_ty in ("f32", "i32") else None)
        if not self._same_state_type(initial_ty, body_ty):
            raise CompileError(
                f"fold body must return the next state with the same "
                f"type as the initial state: initial is "
                f"{type_name(initial_ty)}, body returns "
                f"{type_name(body_ty)}"
                + (" (state bundles must agree in output port "
                   "names/types/order)"
                   if is_struct(initial_ty)
                   or is_struct(body_ty) else ""),
                expr.body.line, expr.body.col)
        if expr.checkpoint is not None:
            if not self._is_cacheable_type(initial_ty):
                raise CompileError(
                    f"fold checkpoint state must be numeric or arrays "
                    f"of numbers (f32/i32/bool/vec3/mat4/quat, f32[]/i32[]/"
                    f"vec3[]/mat4[]/quat[], or a state bundle of "
                    f"those), "
                    f"got {type_name(initial_ty)}; "
                    f"instances/splats/geometry/field/shape/path/"
                    f"prototypes cannot be checkpoint-cached",
                    expr.initial.line, expr.initial.col)
            captured = []
            self._free_vars(expr.body, {expr.var, expr.state_var},
                            env, captured)
            for name in captured:
                if not self._is_cacheable_type(env[name]):
                    raise CompileError(
                        f"fold checkpoint captures '{name}' of type "
                        f"{type_name(env[name])}, which cannot enter "
                        f"the checkpoint cache key; captured parameters "
                        f"must be numeric or arrays of numbers "
                        f"(f32/i32/bool/vec3/mat4/quat, f32[]/i32[]/vec3[]/"
                        f"mat4[]/quat[], or a bundle of those)",
                        expr.line, expr.col)
            expr.captured = [(name, env[name]) for name in captured]
        return initial_ty

    def _check_shape_arg(self, func, arg, env):
        """A shape-name argument: a string literal or a shape value
        (v0.51 -- a let-bound literal, a shape port, an if-selected
        literal). The literal form is validated by the Str case in
        _check_expr; anything else must have type 'shape'. A path
        value here is a miswiring, reported as such (v0.52)."""
        ty = self._check_expr(arg, env, expected="shape")
        if ty != "shape":
            hint = ("; a provenance path is not a shape name -- "
                    "the two types do not mix (select by path "
                    "with instances_filter_path / "
                    "geometry_filter_path and friends)"
                    if ty == "path" else "")
            raise CompileError(
                f"{func} expects a shape name (a string literal "
                f"or a shape value), e.g. {func}(..., \"leg\") or "
                f"a shape port, got {type_name(ty)}{hint}",
                arg.line, arg.col)

    def _check_path_arg(self, func, arg, env):
        """A provenance-path argument: a string literal or a path
        value (v0.52 -- a let-bound literal, a path port, an
        if-selected literal), mirroring _check_shape_arg. The
        literal is checked with expected='path', so a one-segment
        literal ("shelf") is a path here; a shape value is a
        miswiring, reported as such."""
        ty = self._check_expr(arg, env, expected="path")
        if ty != "path":
            hint = ("; a shape name is not a provenance path -- "
                    "the two types do not mix (a one-segment "
                    "literal is a shape unless the context "
                    "expects a path, so write the literal here "
                    "or bind a multi-segment path; select by "
                    "shape with instances_filter / "
                    "instances_without / instances_count_shape)"
                    if ty == "shape" else "")
            raise CompileError(
                f"{func} expects a provenance path (a string "
                f"literal or a path value), e.g. {func}(..., "
                f"\"room/chair1\") or a path port, got "
                f"{type_name(ty)}{hint}",
                arg.line, arg.col)

    def _reject_named_args(self, expr):
        """Builtins have no input ports, so named arguments (v0.18)
        cannot apply to them; only compound calls take `port: value`."""
        for entry in expr.arg_names:
            if entry is not None:
                raise CompileError(
                    f"builtin '{expr.name}' has no input ports; named "
                    f"arguments ('{entry[0]}: ...') are only for "
                    "compound calls -- use positional arguments",
                    entry[1], entry[2])

    def _resolve_named_args(self, expr, comp):
        """Bind positional + named arguments to comp's input ports.
        Positional arguments fill ports in declaration order (the
        parser has already forbidden positional after named); named
        arguments bind by port name in any order. Returns the
        argument expressions reordered into port order. Every port
        must be given exactly once -- there are no default values."""
        bound = {}  # port name -> arg expr
        positional = 0
        for arg, entry in zip(expr.args, expr.arg_names):
            if entry is None:
                if positional >= len(comp.inputs):
                    raise CompileError(
                        f"compound '{expr.name}' takes "
                        f"{len(comp.inputs)} argument(s) "
                        f"({', '.join(p.name for p in comp.inputs)}), "
                        f"got more", expr.line, expr.col)
                bound[comp.inputs[positional].name] = arg
                positional += 1
                continue
            name, line, col = entry
            if name not in {p.name for p in comp.inputs}:
                ports = (", ".join(p.name for p in comp.inputs)
                         or "none")
                raise CompileError(
                    f"compound '{expr.name}' has no input port "
                    f"'{name}'"
                    + _suggest(name, [p.name for p in comp.inputs])
                    + f"; input ports are {ports}", line, col)
            if name in bound:
                how = ("already given by a positional argument"
                       if comp.inputs.index(
                           next(p for p in comp.inputs
                                if p.name == name)) < positional
                       else "given twice")
                raise CompileError(
                    f"input port '{name}' of compound '{expr.name}' "
                    f"is {how}", line, col)
            bound[name] = arg
        missing = [p.name for p in comp.inputs if p.name not in bound]
        if missing:
            raise CompileError(
                f"call to compound '{expr.name}' is missing "
                f"argument(s) for input port(s): "
                f"{', '.join(missing)} (all input ports must be "
                "given; there are no default values)",
                expr.line, expr.col)
        return [bound[p.name] for p in comp.inputs]

    def _check_call(self, expr, env):
        if expr.name in SPECIAL_BUILTINS:
            self._reject_named_args(expr)
        if expr.name == "array_len":
            if len(expr.args) != 1:
                raise CompileError(
                    "array_len takes 1 argument (the array), "
                    f"got {len(expr.args)}", expr.line, expr.col)
            arg_ty = self._check_expr(expr.args[0], env)
            if not is_array(arg_ty):
                raise CompileError(
                    f"array_len expects an array value (f32[], "
                    f"i32[], vec3[], mat4[] or quat[]), got "
                    f"{type_name(arg_ty)}",
                    expr.args[0].line, expr.args[0].col)
            return "f32"
        if expr.name in ("instances_one", "instances_one_material"):
            if expr.name == "instances_one":
                if len(expr.args) != 2:
                    raise CompileError(
                        "instances_one takes 2 arguments "
                        "(\"shape_name\", transform), "
                        f"got {len(expr.args)}",
                        expr.line, expr.col)
            elif len(expr.args) not in (5, 6):
                raise CompileError(
                    "instances_one_material takes 5 or 6 arguments "
                    "(\"shape_name\", transform, color, opacity, "
                    "roughness[, emissive]), "
                    f"got {len(expr.args)}",
                    expr.line, expr.col)
            shape_arg, mat_arg = expr.args[0], expr.args[1]
            self._check_shape_arg(expr.name, shape_arg, env)
            mat_ty = self._check_expr(mat_arg, env)
            if mat_ty != "mat4":
                raise CompileError(
                    f"{expr.name} expects a mat4 transform as its "
                    f"second argument, got {type_name(mat_ty)}",
                    mat_arg.line, mat_arg.col)
            if expr.name == "instances_one_material":
                checks = [(expr.args[2], "vec3",
                           "a vec3 linear-RGB color"),
                          (expr.args[3], "f32", "an f32 opacity"),
                          (expr.args[4], "f32", "an f32 roughness")]
                if len(expr.args) == 6:
                    checks.append(
                        (expr.args[5], "vec3",
                         "a vec3 linear-RGB emissive color"))
                for arg, ty, what in checks:
                    got = self._check_expr(arg, env)
                    if got != ty:
                        raise CompileError(
                            f"{expr.name} expects {what}, "
                            f"got {type_name(got)}",
                            arg.line, arg.col)
            return "instances"
        if expr.name == "instances_rename":
            if len(expr.args) != 3:
                raise CompileError(
                    "instances_rename takes 3 arguments "
                    "(parts, \"from_name\", \"to_name\"), "
                    f"got {len(expr.args)}", expr.line, expr.col)
            parts_arg, from_arg, to_arg = expr.args
            parts_ty = self._check_expr(parts_arg, env)
            if parts_ty != "instances":
                hint = ""
                if is_struct(parts_ty):
                    ports = ", ".join(
                        f"'.{p.name}'"
                        for p in self.compounds[parts_ty[1]].outputs)
                    hint = f"; select an output port ({ports})"
                raise CompileError(
                    "instances_rename expects an instances value as "
                    f"its first argument, got {type_name(parts_ty)}{hint}",
                    parts_arg.line, parts_arg.col)
            self._check_shape_arg(expr.name, from_arg, env)
            self._check_shape_arg(expr.name, to_arg, env)
            return "instances"
        if expr.name in ("instances_prefix",
                         "instances_prefix_numbered",
                         "geometry_prefix",
                         "geometry_prefix_numbered"):
            numbered = expr.name.endswith("_numbered")
            if numbered and len(expr.args) != 3:
                raise CompileError(
                    "instances_prefix_numbered takes 3 arguments "
                    "(parts, \"path_stem\", number), "
                    f"got {len(expr.args)}", expr.line, expr.col)
            if not numbered and len(expr.args) not in (2, 3):
                raise CompileError(
                    "instances_prefix takes 2 or 3 arguments "
                    "(parts, \"path\") or (parts, \"path\", index), "
                    f"got {len(expr.args)}", expr.line, expr.col)
            parts_arg, path_arg = expr.args[0], expr.args[1]
            parts_ty = self._check_expr(parts_arg, env)
            want = ("geometry" if expr.name.startswith("geometry")
                    else "instances")
            if parts_ty != want:
                raise CompileError(
                    f"{expr.name} expects "
                    f"{'an' if want == 'instances' else 'a'} {want} value as "
                    f"its first argument, got {type_name(parts_ty)}",
                    parts_arg.line, parts_arg.col)
            self._check_path_arg(expr.name, path_arg, env)
            if len(expr.args) == 3:
                index_ty = self._check_expr(expr.args[2], env,
                                            expected="i32")
                if index_ty not in ("f32", "i32"):
                    raise CompileError(
                        f"{expr.name} expects an f32 or i32 "
                        f"{'number' if numbered else 'index'} "
                        f"as its third argument, got {type_name(index_ty)}",
                        expr.args[2].line, expr.args[2].col)
            return want
        if expr.name in ("instances_filter_path",
                         "instances_without_path",
                         "instances_count_path",
                         "geometry_filter_path",
                         "geometry_without_path",
                         "geometry_count_path"):
            if len(expr.args) != 2:
                raise CompileError(
                    f"{expr.name} takes 2 arguments "
                    f"(parts, \"path\"), got {len(expr.args)}",
                    expr.line, expr.col)
            parts_arg, path_arg = expr.args
            parts_ty = self._check_expr(parts_arg, env)
            want = ("geometry" if expr.name.startswith("geometry")
                    else "instances")
            if parts_ty != want:
                hint = ""
                if is_struct(parts_ty):
                    ports = ", ".join(
                        f"'.{p.name}'"
                        for p in self.compounds[parts_ty[1]].outputs)
                    hint = f"; select an output port ({ports})"
                raise CompileError(
                    f"{expr.name} expects "
                    f"{'an' if want == 'instances' else 'a'} {want} value as its "
                    f"first argument, got {type_name(parts_ty)}{hint}",
                    parts_arg.line, parts_arg.col)
            self._check_path_arg(expr.name, path_arg, env)
            return "f32" if expr.name.endswith("_count_path") \
                else want
        if expr.name in ("instances_filter", "instances_without",
                         "instances_count_shape"):
            if len(expr.args) != 2:
                raise CompileError(
                    f"{expr.name} takes 2 arguments "
                    f"(parts, \"shape_name\"), "
                    f"got {len(expr.args)}", expr.line, expr.col)
            parts_arg, shape_arg = expr.args
            parts_ty = self._check_expr(parts_arg, env)
            if parts_ty != "instances":
                hint = ""
                if is_struct(parts_ty):
                    ports = ", ".join(
                        f"'.{p.name}'"
                        for p in self.compounds[parts_ty[1]].outputs)
                    hint = f"; select an output port ({ports})"
                raise CompileError(
                    f"{expr.name} expects an instances value as its "
                    f"first argument, got {type_name(parts_ty)}{hint}",
                    parts_arg.line, parts_arg.col)
            self._check_shape_arg(expr.name, shape_arg, env)
            return "f32" if expr.name == "instances_count_shape" \
                else "instances"
        if expr.name in ("prototypes_bind",
                         "prototypes_bind_paint",
                         "prototypes_has"):
            want = {"prototypes_bind": 3,
                    "prototypes_bind_paint": 4,
                    "prototypes_has": 2}[expr.name]
            if len(expr.args) != want:
                raise CompileError(
                    f"{expr.name} takes {want} arguments "
                    + ("(table, \"shape_name\", geometry)"
                       if want == 3 else
                       "(table, \"shape_name\", geometry, "
                       "\"paint_path\")"
                       if want == 4 else "(table, \"shape_name\")")
                    + f", got {len(expr.args)}",
                    expr.line, expr.col)
            table_ty = self._check_expr(expr.args[0], env)
            if table_ty != "prototypes":
                raise CompileError(
                    f"{expr.name} expects a prototypes value as "
                    f"its first argument, got "
                    f"{type_name(table_ty)}; build one with "
                    f"prototypes_empty() and prototypes_bind(...)",
                    expr.args[0].line, expr.args[0].col)
            self._check_shape_arg(expr.name, expr.args[1], env)
            if want >= 3:
                geom_ty = self._check_expr(expr.args[2], env)
                if geom_ty != "geometry":
                    raise CompileError(
                        f"{expr.name} expects a geometry "
                        f"prototype (modelled in unit-box space, "
                        f"-0.5..0.5) as its third argument, got "
                        f"{type_name(geom_ty)}",
                        expr.args[2].line, expr.args[2].col)
                if want == 4:
                    # The paint region is a prototype-internal
                    # provenance path (v1.02): faces under it
                    # take the element material, the rest keep
                    # the prototype's own materials.
                    self._check_path_arg(expr.name, expr.args[3],
                                         env)
                return "prototypes"
            return "bool"
        if expr.name in self.compounds:
            comp = self.compounds[expr.name]
            if any(e is not None for e in expr.arg_names):
                expr.args = self._resolve_named_args(expr, comp)
                expr.arg_names = [None] * len(expr.args)
            if len(expr.args) != len(comp.inputs):
                raise CompileError(
                    f"compound '{expr.name}' takes {len(comp.inputs)} "
                    f"argument(s) ({', '.join(p.name for p in comp.inputs)}), "
                    f"got {len(expr.args)}", expr.line, expr.col)
            for arg, port in zip(expr.args, comp.inputs):
                ty = self._check_expr(arg, env, expected=port.ty)
                if ty != port.ty:
                    hint = ""
                    if {ty, port.ty} == {"i32", "f32"}:
                        hint = ("; convert explicitly with "
                                + ("f32(...)" if port.ty == "f32"
                                   else "i32(...)"))
                    else:
                        hint = _mix_hint(ty, port.ty)
                    raise CompileError(
                        f"argument for input port '{port.name}' of compound "
                        f"'{expr.name}': expected {type_name(port.ty)}, "
                        f"got {type_name(ty)}{hint}", arg.line, arg.col)
            return ("struct", expr.name)
        arg_tys = [self._check_expr(a, env) for a in expr.args]
        if expr.name in BUILTINS:
            self._reject_named_args(expr)
            for params, ret in BUILTINS[expr.name]:
                if len(arg_tys) != len(params):
                    continue
                # integer literals adapt to an i32 parameter
                if all(ty == param or (param == "i32"
                                       and self._is_int_lit(a))
                       for a, ty, param in zip(expr.args, arg_tys,
                                               params)):
                    for a, ty, param in zip(expr.args, arg_tys, params):
                        if param == "i32" and ty != "i32":
                            self._check_expr(a, env, expected="i32")
                    return ret
            sigs = " or ".join(
                f"{expr.name}({', '.join(type_name(t) for t in p)})"
                for p, _ in BUILTINS[expr.name])
            got = ", ".join(type_name(t) for t in arg_tys) or "no arguments"
            raise CompileError(
                f"no matching builtin: expected {sigs}, got "
                f"{expr.name}({got})", expr.line, expr.col)
        raise CompileError(
            f"unknown function or compound '{expr.name}'"
            + _suggest(expr.name, list(ALL_BUILTIN_NAMES)
                       + list(self.compounds)),
            expr.line, expr.col)

    def _check_binary(self, expr, env, expected=None):
        op = expr.op
        # An i32 result expected from context (i32 port etc.) types
        # integer literals on both sides; otherwise a literal adapts
        # to an i32 other operand. Non-literals never convert.
        operand_expected = "i32" if (op == "%" or (expected == "i32"
                                     and op in ("+", "-", "*", "/"))) \
            else None
        lt = self._check_expr(expr.lhs, env, expected=operand_expected)
        rt = self._check_expr(
            expr.rhs, env,
            expected=operand_expected or (lt if lt == "i32" else None))
        if rt == "i32" and lt == "f32" and self._is_int_lit(expr.lhs):
            lt = self._check_expr(expr.lhs, env, expected="i32")
        # A one-segment literal adapts to a path operand (v0.52),
        # like an integer literal adapts to an i32 operand.
        if op in ("==", "!=") and {lt, rt} == {"shape", "path"}:
            if lt == "shape" and isinstance(expr.lhs, A.Str):
                lt = self._check_expr(expr.lhs, env, expected="path")
            elif rt == "shape" and isinstance(expr.rhs, A.Str):
                rt = self._check_expr(expr.rhs, env, expected="path")
        result = None
        if op in ("&&", "||"):
            if lt == rt == "bool":
                result = "bool"
        elif op in ("==", "!="):
            if lt == rt and lt in ("f32", "i32", "bool", "shape",
                                   "path"):
                result = "bool"
        elif op in ("<", "<=", ">", ">="):
            if lt == rt and lt in ("f32", "i32"):
                result = "bool"
        elif op in ("+", "-"):
            if lt == rt and lt in ("f32", "i32", "vec3"):
                result = lt
            elif op == "+" and lt == rt == "instances":
                result = "instances"  # merge (concatenation)
            elif op == "+" and lt == rt == "splats":
                result = "splats"  # merge (concatenation)
            elif op == "+" and lt == rt == "geometry":
                result = "geometry"  # merge (concatenation)
            elif op == "+" and lt == rt == "field":
                result = "field"  # union (min of distances)
            elif op == "+" and is_array(lt) and lt == rt:
                result = lt  # concatenation
        elif op == "*":
            if lt == rt and lt in ("f32", "i32"):
                result = lt
            elif {lt, rt} == {"vec3", "f32"}:
                result = "vec3"
            elif lt == rt == "mat4":
                result = "mat4"
            elif lt == "mat4" and rt == "vec3":
                result = "vec3"
            elif lt == "mat4" and rt == "instances":
                result = "instances"  # transform whole set
            elif lt == "mat4" and rt == "splats":
                result = "splats"  # transform whole set
            elif lt == "mat4" and rt == "geometry":
                result = "geometry"  # transform whole mesh
            elif lt == "mat4" and rt == "field":
                result = "field"  # transform the domain
            elif lt == rt == "frame":
                result = "frame"  # compose connection frames
            elif lt == "frame" and rt == "vec3":
                result = "vec3"  # transform a point
            elif lt == rt == "quat":
                result = "quat"  # compose rotations (rhs first)
            elif lt == "quat" and rt == "vec3":
                result = "vec3"  # rotate a direction
            elif lt == "frame" and rt in ("instances", "splats",
                                          "geometry", "field"):
                result = rt  # place a set by a connection frame
        elif op in ("/", "%"):
            if lt == rt and lt in ("f32", "i32") and \
                    not (op == "%" and lt == "f32"):
                result = lt
            elif op == "/" and lt == "vec3" and rt == "f32":
                result = "vec3"
        if result is None:
            hint = ""
            if {lt, rt} == {"i32", "f32"}:
                hint = ("; i32 and f32 do not mix implicitly -- "
                        "convert explicitly with f32(...) or i32(...) "
                        "(an integer literal is i32 next to an i32 "
                        "operand and f32 otherwise; write 4.0 for f32)")
            elif {lt, rt} in ({"shape", "path"}, {"frame", "mat4"}) \
                    or ("quat" in (lt, rt)
                        and {lt, rt} <= {"quat", "mat4", "frame"}):
                hint = _mix_hint(lt, rt)
            elif op == "%" and lt == rt == "f32":
                hint = "; for float remainder use mod(a, b)"
            elif "i32" in (lt, rt):
                hint = "; convert the i32 with f32(...) first"
            for ty in (lt, rt):
                if is_struct(ty):
                    ports = ", ".join(
                        f"'.{p.name}'"
                        for p in self.compounds[ty[1]].outputs)
                    hint = f"; select an output port ({ports})"
                    break
            raise CompileError(
                f"operator '{op}' does not apply to {type_name(lt)} and "
                f"{type_name(rt)}{hint}", expr.line, expr.col)
        return result
