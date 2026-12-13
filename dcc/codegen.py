"""LLVM IR text code generation.

Representation:
  f32  -> float
  i32  -> i32 (v0.34; + - * wrap, / % via runtime helpers that
               error on a zero divisor instead of LLVM poison)
  bool -> i1
  vec3 -> <3 x float>
  mat4 -> <16 x float>, column-major (element col*4+row)
  frame -> same <16 x float> representation (v0.60); rigid by
               construction (frame_* constructors, frame_of
               orthonormalizes), distinct from mat4 only in the
               checker, like shape vs path
  quat  -> <4 x float> (x, y, z, w) (v1.04); unit by
               construction (no raw component constructor),
               operations call the runtime rt_quat_* helpers --
               the same code keyframe slerp always used, so
               numerics match the keyframe path and LTO inlines
               them like other small rt_* functions
  instances -> ptr to an immutable runtime list of (shape name, mat4);
               merge/transform allocate new lists in the arena
               (generation-managed v0.45: fold-step and frame resets)
  splats    -> ptr to an immutable runtime list of Gaussians (position,
               covariance, opacity, color); same list discipline (v0.10)
  geometry  -> ptr to an immutable runtime mesh (vertex positions +
               face indices; normals derived, not stored) (v0.12)
  field     -> ptr to an immutable runtime SDF expression tree
               (primitives / CSG / blends / repeat / transform);
               evaluated point -> signed distance (v0.13)
  shape     -> ptr to an interned name string (a string global);
               built only from literals (v0.51), so the pointer
               outlives every arena generation and frame reset.
               Equality goes through rt_shape_equal (strcmp), not
               pointer identity, so it stays correct if a future
               construction path produces a non-interned name.
  path      -> same representation (v0.52): ptr to an interned
               provenance-path string; rt_path_equal for == / !=.
               Shape and path differ only in the checker, which
               keeps the two from being wired into each other.
  f32[]/vec3[]/mat4[]/quat[] -> ptr to an immutable runtime
               array of packed floats (1/3/16/4 per element,
               quat v1.16); literals copy
               their elements in, indexing copies one element out,
               + concatenates, collect appends (v0.27)
  compound outputs -> struct { ... } returned by value

Each compound becomes an internal alwaysinline function; the scene block
becomes @scene_eval, which calls compounds in netlist (topological) order.
opt -O2 then inlines everything, erasing compound boundaries.
"""
import struct

from . import ast_nodes as A

def is_struct(ty):
    return isinstance(ty, tuple) and ty[0] == "struct"


def is_array(ty):
    return isinstance(ty, tuple) and ty[0] == "array"


ELEM_FLOATS = {"f32": 1, "i32": 1, "vec3": 3, "mat4": 16, "quat": 4}

IR_TYPE = {
    "f32": "float",
    "i32": "i32",
    "bool": "i1",
    "vec3": "<3 x float>",
    "mat4": "<16 x float>",
    "frame": "<16 x float>",
    "quat": "<4 x float>",
    "instances": "ptr",
    "splats": "ptr",
    "geometry": "ptr",
    "field": "ptr",
    "shape": "ptr",
    "path": "ptr",
    "prototypes": "ptr",
}


def f32_const(v: float) -> str:
    v32 = struct.unpack("f", struct.pack("f", v))[0]
    if v32 != v32 or v32 in (float("inf"), float("-inf")):
        # LLVM hex float form (double bits; rounds to the
        # same f32). Decimal inf/nan spellings are not accepted.
        bits = struct.unpack("Q", struct.pack("d", v32))[0]
        return f"0x{bits:016X}"
    if v32 == int(v32) and abs(v32) < 1e15:
        return f"{v32:.1f}"
    # LLVM 19 parses decimal constants as doubles before checking exact
    # f32 representability. Round-trip the promoted value, not just f32.
    s = format(v32, ".17g")
    # LLVM float literals need a decimal point, also in
    # exponent form ("1e-30" is rejected, "1.0e-30" is not);
    # found while verifying rt_fmodf extremes (v0.83).
    if "e" in s:
        mant, exp = s.split("e")
        if "." not in mant:
            mant += ".0"
        return f"{mant}e{exp}"
    return s if "." in s else s + ".0"


class FuncBuilder:
    def __init__(self, header):
        self.header = header
        self.entry_allocas = []
        self.blocks = []  # list of [label, [lines]]
        self.temp = 0
        self.label_id = 0
        self.start_block("entry")

    def start_block(self, label=None):
        if label is None:
            self.label_id += 1
            label = f"b{self.label_id}"
        self.blocks.append([label, []])
        return label

    @property
    def current_label(self):
        return self.blocks[-1][0]

    def emit(self, line):
        self.blocks[-1][1].append("  " + line)

    def fresh(self, hint="t"):
        self.temp += 1
        return f"%{hint}{self.temp}"

    def alloca(self, ir_ty, hint="slot"):
        name = self.fresh(hint)
        self.entry_allocas.append(f"  {name} = alloca {ir_ty}")
        return name

    def render(self):
        out = [self.header + " {"]
        for label, lines in self.blocks:
            out.append(f"{label}:")
            if label == "entry":
                out.extend(self.entry_allocas)
            out.extend(lines)
        out.append("}")
        return "\n".join(out)


class Codegen:
    def __init__(self, program):
        self.program = program
        self.compounds = {c.name: c for c in program.compounds}
        self.string_globals = []  # (global_name, text)
        self.string_ids = {}

    def struct_ir_type(self, compound):
        inner = ", ".join(self.ir_type(p.ty) for p in compound.outputs)
        return "{ " + inner + " }"

    def ir_type(self, ty):
        if is_struct(ty):
            return self.struct_ir_type(self.compounds[ty[1]])
        if is_array(ty):
            return "ptr"
        return IR_TYPE[ty]

    def string_global(self, text):
        if text not in self.string_ids:
            name = f"@str.{len(self.string_ids)}"
            self.string_ids[text] = name
            self.string_globals.append((name, text))
        return self.string_ids[text]

    def generate(self):
        funcs = []
        for c in self.program.compounds:
            funcs.append(self.gen_compound(c))
        funcs.append(self.gen_scene())
        header = [
            "; generated by llvm-dcc prototype compiler",
            "declare float @llvm.sqrt.f32(float)",
            "declare float @llvm.fabs.f32(float)",
            "declare float @llvm.minnum.f32(float, float)",
            "declare float @llvm.floor.f32(float)",
            "declare float @llvm.ceil.f32(float)",
            "declare float @llvm.round.f32(float)",
            # self-contained libm (v0.83): the runtime's rt_*f
            # implementations, identical on native and Wasm.
            # sqrt/abs/floor/ceil/round above stay intrinsics:
            # IEEE-exact operations with no implementation
            # variance to remove.
            "declare float @rt_sinf(float)",
            "declare float @rt_cosf(float)",
            "declare float @rt_tanf(float)",
            "declare float @rt_asinf(float)",
            "declare float @rt_acosf(float)",
            "declare float @rt_atan2f(float, float)",
            "declare float @rt_powf(float, float)",
            "declare float @rt_fmodf(float, float)",
            "declare float @llvm.maxnum.f32(float, float)",
            "declare void @rt_instance(ptr, ptr)",
            "declare void @rt_output_f32(ptr, float)",
            "declare void @rt_output_i32(ptr, i32)",
            "declare void @rt_assert_cmp_i32(i32, i32, ptr, ptr, "
            "i32, i32)",
            "declare i32 @rt_i32_div(i32, i32)",
            "declare i32 @rt_i32_rem(i32, i32)",
            "declare i32 @rt_f32_to_i32(float)",
            "declare float @rt_hash01(float, float, float, float)",
            "declare float @rt_noise_f32(float, float, float, float)",
            "declare i32 @llvm.abs.i32(i32, i1)",
            "declare void @rt_output_bool(ptr, i32)",
            "declare void @rt_output_vec3(ptr, float, float, float)",
            "declare void @rt_output_mat4(ptr, ptr)",
            "declare void @rt_output_frame(ptr, ptr)",
            "declare void @rt_output_quat(ptr, float, float, float, float)",
            # quat values (v1.04): unit quaternions (x, y, z, w)
            # in 4-float buffers, runtime helpers shared with
            # keyframe slerp
            "declare void @rt_quat_identity(ptr)",
            "declare void @rt_quat_axis_angle(ptr, float, ptr)",
            "declare void @rt_quat_mul(ptr, ptr, ptr)",
            "declare void @rt_quat_inverse(ptr, ptr)",
            "declare void @rt_quat_normalize(ptr, ptr)",
            "declare void @rt_quat_slerp(ptr, ptr, float, ptr)",
            "declare void @rt_quat_log(ptr, ptr)",
            "declare void @rt_quat_exp(ptr, ptr)",
            "declare void @rt_quat_rotate(ptr, ptr, ptr)",
            "declare void @rt_quat_of_mat4(ptr, ptr)",
            "declare void @rt_quat_to_mat4(ptr, ptr)",
            "declare void @rt_output_shape(ptr, ptr)",
            "declare i32 @rt_shape_equal(ptr, ptr)",
            "declare void @rt_output_path(ptr, ptr)",
            "declare i32 @rt_path_equal(ptr, ptr)",
            "declare void @rt_assert(i32, i32, ptr)",
            "declare void @rt_require(i32, i32, i32, ptr, ptr)",
            "declare void @rt_require_cmp(i32, i32, i32, ptr, ptr, ptr, "
            "float, float)",
            "declare void @rt_require_cmp_i32(i32, i32, i32, ptr, ptr, "
            "ptr, i32, i32)",
            "declare void @rt_note(ptr, ptr, ptr)",
            "declare void @rt_assert_cmp(i32, i32, ptr, ptr, float, float)",
            "declare ptr @rt_instances_empty()",
            "declare ptr @rt_instances_one(ptr, ptr)",
            "declare ptr @rt_instances_one_material(ptr, ptr, float, "
            "float, float, float, float, float, float, float)",
            "declare ptr @rt_instances_material(ptr, float, float, "
            "float, float, float, float, float, float)",
            "declare ptr @rt_instances_color(ptr, float, float, float)",
            "declare ptr @rt_instances_emissive(ptr, float, float, "
            "float)",
            "declare ptr @rt_instances_merge(ptr, ptr)",
            "declare ptr @rt_instances_collect_append(ptr, ptr)",
            "declare ptr @rt_instances_transform(ptr, ptr)",
            "declare float @rt_instances_count(ptr)",
            "declare float @rt_instances_material_count(ptr)",
            "declare float @rt_instances_unmaterialed_count(ptr)",
            "declare float @rt_instances_pathed_count(ptr)",
            "declare float @rt_instances_unpathed_count(ptr)",
            "declare float @rt_instances_emissive_count(ptr)",
            "declare float @rt_instances_transparent_count(ptr)",
            "declare float @rt_instances_max_emissive(ptr)",
            "declare float @rt_instances_min_opacity(ptr)",
            "declare ptr @rt_instances_to_geometry(ptr)",
            "declare ptr @rt_instances_to_geometry_bound(ptr, ptr)",
            "declare ptr @rt_prototypes_empty()",
            "declare ptr @rt_prototypes_bind(ptr, ptr, ptr)",
            "declare ptr @rt_prototypes_bind_paint(ptr, ptr, ptr, ptr)",
            "declare float @rt_prototypes_count(ptr)",
            "declare i32 @rt_prototypes_has(ptr, ptr)",
            "declare ptr @rt_instances_filter(ptr, ptr)",
            "declare ptr @rt_instances_without(ptr, ptr)",
            "declare ptr @rt_instances_rename(ptr, ptr, ptr)",
            "declare float @rt_instances_count_shape(ptr, ptr)",
            "declare ptr @rt_instances_prefix(ptr, ptr)",
            "declare ptr @rt_instances_prefix_index(ptr, ptr, float)",
            "declare ptr @rt_instances_prefix_numbered(ptr, ptr, float)",
            "declare ptr @rt_instances_filter_path(ptr, ptr)",
            "declare ptr @rt_instances_without_path(ptr, ptr)",
            "declare float @rt_instances_count_path(ptr, ptr)",
            "declare void @rt_instances_bounds(ptr, ptr, ptr)",
            "declare float @rt_instances_overlap(ptr, ptr, ptr)",
            "declare void @rt_instances_emit(ptr)",
            "declare void @rt_instanced_emit(ptr, ptr)",
            "declare ptr @rt_splats_empty()",
            "declare ptr @rt_splats_one(float, float, float, float, float, "
            "float, ptr, float, float, float, float)",
            "declare ptr @rt_splats_merge(ptr, ptr)",
            "declare ptr @rt_splats_collect_append(ptr, ptr)",
            "declare ptr @rt_splats_transform(ptr, ptr)",
            "declare float @rt_splats_count(ptr)",
            "declare void @rt_splats_bounds(ptr, ptr, ptr)",
            "declare void @rt_splats_emit(ptr)",
            "declare ptr @rt_geometry_empty()",
            "declare ptr @rt_geometry_merge(ptr, ptr)",
            "declare ptr @rt_geometry_collect_append(ptr, ptr)",
            "declare ptr @rt_geometry_transform(ptr, ptr)",
            "declare float @rt_geometry_vertex_count(ptr)",
            "declare float @rt_geometry_face_count(ptr)",
            "declare float @rt_geometry_material_face_count(ptr)",
            "declare float @rt_geometry_unmaterialed_face_count(ptr)",
            "declare float @rt_geometry_emissive_face_count(ptr)",
            "declare float @rt_geometry_transparent_face_count(ptr)",
            "declare float @rt_geometry_max_emissive(ptr)",
            "declare float @rt_geometry_min_opacity(ptr)",
            "declare ptr @rt_geometry_prefix(ptr, ptr)",
            "declare ptr @rt_geometry_prefix_index(ptr, ptr, float)",
            "declare ptr @rt_geometry_prefix_numbered(ptr, ptr, float)",
            "declare ptr @rt_geometry_filter_path(ptr, ptr)",
            "declare ptr @rt_geometry_without_path(ptr, ptr)",
            "declare float @rt_geometry_count_path(ptr, ptr)",
            "declare float @rt_geometry_pathed_face_count(ptr)",
            "declare float @rt_geometry_unpathed_face_count(ptr)",
            "declare float @rt_geometry_penetration(ptr, ptr)",
            "declare float @rt_geometry_instances_penetration(ptr, ptr)",
            "declare float @rt_geometry_distance(ptr, ptr)",
            "declare i32 @rt_geometry_intersects(ptr, ptr)",
            "declare void @rt_geometry_raycast(ptr, float, float, "
            "float, float, float, float, ptr, ptr, ptr)",
            "declare void @rt_instances_raycast(ptr, float, float, "
            "float, float, float, float, ptr, ptr, ptr)",
            "declare void @rt_geometry_bounds(ptr, ptr, ptr)",
            "declare float @rt_geometry_volume(ptr)",
            "declare ptr @rt_geometry_material(ptr, float, float, "
            "float, float, float, float, float, float)",
            "declare ptr @rt_geometry_color(ptr, float, float, float)",
            "declare ptr @rt_geometry_emissive(ptr, float, float, "
            "float)",
            "declare ptr @rt_geometry_weld(ptr, float)",
            "declare i32 @rt_geometry_has_uv(ptr)",
            "declare ptr @rt_geometry_uv_planar(ptr, float)",
            "declare ptr @rt_geometry_uv_cylindrical(ptr, float)",
            "declare ptr @rt_geometry_uv_spherical(ptr)",
            "declare ptr @rt_geometry_uv_box(ptr, float)",
            "declare ptr @rt_geometry_uv_transform(ptr, float, "
            "float, float, float)",
            "declare i32 @rt_geometry_closed(ptr)",
            "declare float @rt_geometry_component_count(ptr)",
            "declare float @rt_geometry_open_component_count(ptr)",
            "declare float @rt_geometry_open_edge_count(ptr)",
            "declare float @rt_geometry_nonmanifold_edge_count(ptr)",
            "declare void @rt_geometry_open_bounds(ptr, ptr, ptr)",
            "declare float @rt_geometry_open_axis_mask(ptr, float, "
            "float, float, float, float, float)",
            "declare ptr @rt_geometry_box(float, float, float)",
            "declare ptr @rt_geometry_rounded_box(float, float, "
            "float, float, float)",
            "declare ptr @rt_geometry_sphere(float, float, float)",
            "declare ptr @rt_geometry_cylinder(float, float, float)",
            "declare ptr @rt_geometry_lathe_band(float, float, float, "
            "float, float)",
            "declare ptr @rt_geometry_disc(float, float)",
            "declare ptr @rt_geometry_torus(float, float, float, float)",
            "declare ptr @rt_geometry_helix_tube(float, float, float, "
            "float, float, float)",
            "declare ptr @rt_geometry_extrude_polygon(float, float, float)",
            "declare ptr @rt_geometry_extrude_star(float, float, float, "
            "float)",
            "declare void @rt_geometry_emit(ptr, ptr)",
            "declare ptr @rt_field_empty()",
            "declare ptr @rt_field_merge(ptr, ptr)",
            "declare ptr @rt_field_transform(ptr, ptr)",
            "declare ptr @rt_field_sphere(float)",
            "declare ptr @rt_field_box(float, float, float)",
            "declare ptr @rt_field_torus(float, float)",
            "declare ptr @rt_field_capsule(float, float, float, "
            "float, float, float, float)",
            "declare ptr @rt_field_cylinder(float, float)",
            "declare ptr @rt_field_plane(float, float, float, float)",
            "declare ptr @rt_field_mandelbulb(float, float)",
            "declare ptr @rt_field_union(ptr, ptr)",
            "declare ptr @rt_field_intersect(ptr, ptr)",
            "declare ptr @rt_field_subtract(ptr, ptr)",
            "declare ptr @rt_field_smooth_union(ptr, ptr, float)",
            "declare ptr @rt_field_smooth_subtract(ptr, ptr, float)",
            "declare ptr @rt_field_smooth_intersect(ptr, ptr, float)",
            "declare ptr @rt_field_offset(ptr, float)",
            "declare ptr @rt_field_repeat(ptr, float, float, float)",
            "declare ptr @rt_field_twist(ptr, float)",
            "declare ptr @rt_field_bend(ptr, float)",
            "declare ptr @rt_field_mirror(ptr, float, float, float)",
            "declare float @rt_field_eval(ptr, float, float, float)",
            "declare void @rt_field_gradient(ptr, float, float, "
            "float, ptr)",
            "declare ptr @rt_field_to_geometry(ptr, float, float, "
            "float, float, float, float, float)",
            "declare ptr @rt_field_to_geometry_adaptive(ptr, float, "
            "float, float, float, float, float, float, float)",
            "declare float @rt_field_to_geometry_face_estimate(ptr, "
            "float, float, float, float, float, float, float)",
            "declare float "
            "@rt_field_to_geometry_adaptive_face_estimate(ptr, "
            "float, float, float, float, float, float, float, "
            "float)",
            "declare ptr @rt_field_to_splats(ptr, float, float, "
            "float, float, float, float, float, float, float, "
            "float, float, float)",
            # simulation checkpoint cache (v0.11, array state v0.45):
            # lookup returns the resume step (0 = start over) and,
            # on a hit, a malloc'd copy of the serialized state via
            # the out slots (state length may differ from the
            # initial state's when arrays grow); store_maybe records
            # interval checkpoints; remember keeps the exact final
            # state in memory for continuous evaluation.
            "declare i64 @rt_sim_cache_lookup(ptr, ptr, i64, ptr, i64, "
            "ptr, ptr, float, i64)",
            "declare void @rt_sim_cache_store_maybe(ptr, ptr, i64, ptr, "
            "i64, ptr, i64, float, i64)",
            "declare void @rt_sim_cache_remember(ptr, ptr, i64, ptr, "
            "i64, ptr, i64, float)",
            "declare void @rt_sim_record_steps(float, i64)",
            # arena generations (v0.45): fold steps push/pop around
            # the body; scratch is malloc for serialization buffers
            # and the fold state held between steps
            "declare void @rt_arena_push()",
            "declare void @rt_arena_pop()",
            "declare ptr @rt_scratch_alloc(i64)",
            "declare void @rt_scratch_free(ptr)",
            "declare i64 @rt_array_serialized_size(ptr)",
            "declare i64 @rt_array_write(ptr, ptr)",
            "declare ptr @rt_array_read(ptr, i32, ptr, i32)",
            "declare void @rt_array_scratch_free(ptr)",
            # arrays (v0.27): immutable packed-float lists; get
            # rounds the f32 index and errors out of range
            "declare ptr @rt_array_empty(i32)",
            "declare ptr @rt_array_from(ptr, i32, i32)",
            "declare ptr @rt_array_concat(ptr, ptr)",
            "declare ptr @rt_array_append(ptr, ptr)",
            "declare ptr @rt_array_collect_append(ptr, ptr)",
            "declare float @rt_array_len(ptr)",
            "declare void @rt_array_get(ptr, float, ptr)",
            "declare void @rt_array_get_i32(ptr, i32, ptr)",
            # grid self-collision separation (v0.54)
            "declare ptr @rt_vec3_array_separate(ptr, i32, i32, float)",
            "declare ptr @rt_vec3_array_separate_surface(ptr, i32, i32, float)",
            "declare float @rt_vec3_array_min_separation(ptr, i32, i32, float)",
            # grid self-friction prev corrections (v0.81)
            "declare ptr @rt_vec3_array_self_friction(ptr, ptr, i32, i32, float, float)",
            # keyframe curves (v0.28): times/values arrays + t +
            # mode (0 linear, 1 smooth, 2 catmull v0.40);
            # vec3/mat4/quat (v1.16) results via out buffer
            "declare float @rt_keyframe_f32(ptr, ptr, float, i32)",
            "declare void @rt_keyframe_vec3(ptr, ptr, float, i32, ptr)",
            "declare void @rt_keyframe_mat4(ptr, ptr, float, i32, ptr)",
            "declare void @rt_keyframe_quat(ptr, ptr, float, i32, ptr)",
            "declare ptr @rt_geometry_extrude_profile(ptr, float)",
            "declare ptr @rt_geometry_lathe_profile(ptr, float)",
            "declare ptr @rt_geometry_lathe_shell(ptr, float, float)",
            "declare ptr @rt_geometry_sweep_tube(ptr, float, float)",
            "declare ptr @rt_geometry_grid(ptr, i32, i32)",
            "declare ptr @rt_geometry_skin(ptr, ptr, ptr)",
            "declare ptr @rt_geometry_skin_weights(ptr, ptr, float)",
            # scene parameters (v0.64): host-supplied typed inputs,
            # read once at scene entry by declaration index (the
            # evaluation time is not one of these; it stays the
            # scene_eval argument). Metadata tables are emitted as
            # globals below for the runtime / host to read.
            "declare float @rt_param_f32(i32)",
            "declare i32 @rt_param_i32(i32)",
            "declare i32 @rt_param_bool(i32)",
            "declare void @rt_param_vec3(i32, ptr)",
            "",
        ]
        param_meta = self.scene_param_metadata()
        for name, text in self.string_globals:
            # UTF-8 bytes with \XX escapes for non-printable /
            # non-ASCII bytes: note text and assert labels may be
            # Japanese (v0.39); the array length is in bytes.
            raw = text.encode("utf-8")
            esc = "".join(
                chr(b) if 0x20 <= b < 0x7f and chr(b) not in '"\\'
                else f"\\{b:02X}" for b in raw)
            header.append(
                f'{name} = private unnamed_addr constant '
                f'[{len(raw) + 1} x i8] c"{esc}\\00"')
        if self.string_globals:
            header.append("")
        header.extend(param_meta)
        return "\n".join(header + funcs) + "\n"

    def scene_param_metadata(self):
        """Parallel metadata tables for the declared scene
        parameters (v0.64), read by the runtime (CLI --param /
        --list-params) and exported to hosts (dcc_param_*; a Wasm
        playground builds its UI from these). Parallel arrays, not
        a struct array, so no C/LLVM struct-layout agreement is
        needed across targets (x86_64 / wasm32). Type codes:
        0 f32, 1 i32, 2 bool, 3 vec3. Defaults are 3 doubles per
        parameter (bool as 0/1, scalars in component 0); range
        bounds are doubles with a has-range flag. Always emitted
        (count 0 with one dummy element) so the runtime links
        unchanged for parameter-free scenes."""
        params = [p for p in self.program.scene_params
                  if not p.is_time]
        type_code = {"f32": 0, "i32": 1, "bool": 2, "vec3": 3}

        def d(v):
            s = format(float(v), ".17g")
            return s if any(c in s for c in ".e") else s + ".0"

        def arr(name, elem_ty, elems, dummy):
            body = ", ".join(elems) if elems else dummy
            return (f"@{name} = constant [{max(len(elems), 1)} x "
                    f"{elem_ty}] [{body}]")

        names = [f"ptr {self.string_global(p.name)}" for p in params]
        types = [f"i32 {type_code[p.ty]}" for p in params]
        defaults = []
        for p in params:
            comps = list(p.default) + [0.0] * (3 - len(p.default))
            defaults.extend(f"double {d(c)}" for c in comps)
        los = [f"double {d(p.range[0] if p.range else 0.0)}"
               for p in params]
        his = [f"double {d(p.range[1] if p.range else 0.0)}"
               for p in params]
        has = [f"i32 {1 if p.range else 0}" for p in params]
        return [
            "; scene parameter metadata (v0.64)",
            f"@rt_scene_param_count = constant i32 {len(params)}",
            arr("rt_scene_param_names", "ptr", names, "ptr null"),
            arr("rt_scene_param_types", "i32", types, "i32 0"),
            arr("rt_scene_param_defaults", "double", defaults,
                "double 0.0"),
            arr("rt_scene_param_range_lo", "double", los, "double 0.0"),
            arr("rt_scene_param_range_hi", "double", his, "double 0.0"),
            arr("rt_scene_param_has_range", "i32", has, "i32 0"),
            "",
        ]

    # ---- compounds ----
    def gen_compound(self, c):
        params = ", ".join(
            f"{self.ir_type(p.ty)} %{p.name}" for p in c.inputs)
        header = (f"define internal {self.struct_ir_type(c)} "
                  f"@compound__{c.name}({params}) alwaysinline")
        fb = FuncBuilder(header)
        env = {p.name: f"%{p.name}" for p in c.inputs}
        for stmt in c.body:
            if isinstance(stmt, A.Let):
                self.gen_let(fb, stmt, env)
            elif isinstance(stmt, A.Require):
                self.gen_assert(fb, stmt, env, compound=c.name)
            else:  # Return
                vals = [self.gen_expr(fb, e, env) for e in stmt.exprs]
                agg = "poison"
                for i, (v, port) in enumerate(zip(vals, c.outputs)):
                    t = fb.fresh("ret")
                    fb.emit(f"{t} = insertvalue {self.struct_ir_type(c)} {agg}, "
                            f"{self.ir_type(port.ty)} {v}, {i}")
                    agg = t
                fb.emit(f"ret {self.struct_ir_type(c)} {agg}")
        return fb.render()

    # ---- scene ----
    def gen_scene(self):
        # scene_eval always takes the evaluation time; a static scene
        # simply does not name it. Time is an explicit input, and
        # compounds receive it as an ordinary f32 argument. Declared
        # scene parameters (v0.64) are read from the runtime once at
        # entry, by declaration index; the host sets them before
        # evaluation (--param / dcc_set_param) or they hold their
        # declared defaults.
        fb = FuncBuilder("define void @scene_eval(float %__t)")
        env = {}
        index = 0
        for p in self.program.scene_params:
            if p.is_time:
                env[p.name] = "%__t"
                continue
            if p.ty == "f32":
                v = fb.fresh("param")
                fb.emit(f"{v} = call float @rt_param_f32(i32 {index})")
            elif p.ty == "i32":
                v = fb.fresh("param")
                fb.emit(f"{v} = call i32 @rt_param_i32(i32 {index})")
            elif p.ty == "bool":
                raw = fb.fresh("param")
                fb.emit(f"{raw} = call i32 @rt_param_bool(i32 {index})")
                v = fb.fresh("param")
                fb.emit(f"{v} = trunc i32 {raw} to i1")
            else:  # vec3
                slot = fb.alloca("[3 x float]", "param_vec3")
                fb.emit(f"call void @rt_param_vec3(i32 {index}, "
                        f"ptr {slot})")
                comps = []
                for i in range(3):
                    ptr = fb.fresh("p")
                    fb.emit(f"{ptr} = getelementptr [3 x float], "
                            f"ptr {slot}, i64 0, i64 {i}")
                    c = fb.fresh("param")
                    fb.emit(f"{c} = load float, ptr {ptr}")
                    comps.append(c)
                v = self.build_vec3(fb, comps)
            env[p.name] = v
            index += 1
        self.gen_scene_stmts(fb, self.program.scene, env)
        fb.emit("ret void")
        return fb.render()

    def gen_let(self, fb, stmt, env):
        v = self.gen_expr(fb, stmt.expr, env)
        if not stmt.destructure:
            env[stmt.names[0]] = v
            return
        comp = self.compounds[stmt.expr.ty[1]]
        for i, name in enumerate(stmt.names):
            t = fb.fresh("port")
            fb.emit(f"{t} = extractvalue {self.struct_ir_type(comp)} {v}, {i}")
            env[name] = t

    def gen_scene_stmts(self, fb, stmts, env):
        for stmt in stmts:
            if isinstance(stmt, A.Let):
                self.gen_let(fb, stmt, env)
            elif isinstance(stmt, A.Instance):
                if stmt.kind == "instanced":
                    v = self.gen_expr(fb, stmt.expr, env)
                    t = self.gen_expr(fb, stmt.table, env)
                    fb.emit(f"call void @rt_instanced_emit(ptr {v}, "
                            f"ptr {t})")
                    continue
                if stmt.kind == "splats":
                    v = self.gen_expr(fb, stmt.expr, env)
                    fb.emit(f"call void @rt_splats_emit(ptr {v})")
                    continue
                if stmt.kind == "geometry":
                    v = self.gen_expr(fb, stmt.expr, env)
                    name_ptr = (self.string_global(stmt.name)
                                if stmt.name is not None else "null")
                    fb.emit(f"call void @rt_geometry_emit(ptr {v}, "
                            f"ptr {name_ptr})")
                    continue
                if stmt.expr.ty == "instances":
                    v = self.gen_expr(fb, stmt.expr, env)
                    fb.emit(f"call void @rt_instances_emit(ptr {v})")
                    continue
                m = self.gen_expr(fb, stmt.expr, env)
                ptr = self.store_mat4(fb, m)
                if stmt.name is not None:
                    gname = self.string_global(stmt.name)
                    fb.emit(f"call void @rt_instance(ptr {gname}, ptr {ptr})")
                else:
                    fb.emit(f"call void @rt_instance(ptr null, ptr {ptr})")
            elif isinstance(stmt, A.Output):
                v = self.gen_expr(fb, stmt.expr, env)
                ty = stmt.expr.ty
                # named output (v1.25): the name rides as a string
                # global, null when unnamed (old line form)
                nm = (self.string_global(stmt.label)
                      if stmt.label is not None else "null")
                if ty == "f32":
                    fb.emit(f"call void @rt_output_f32(ptr {nm}, "
                            f"float {v})")
                elif ty == "i32":
                    fb.emit(f"call void @rt_output_i32(ptr {nm}, "
                            f"i32 {v})")
                elif ty == "bool":
                    t = fb.fresh("ok")
                    fb.emit(f"{t} = zext i1 {v} to i32")
                    fb.emit(f"call void @rt_output_bool(ptr {nm}, "
                            f"i32 {t})")
                elif ty == "vec3":
                    comps = [self.extract_n(fb, v, i, 3) for i in range(3)]
                    fb.emit(f"call void @rt_output_vec3(ptr {nm}, "
                            + ", ".join(f"float {c}" for c in comps) + ")")
                elif ty == "mat4":
                    ptr = self.store_mat4(fb, v)
                    fb.emit(f"call void @rt_output_mat4(ptr {nm}, "
                            f"ptr {ptr})")
                elif ty == "frame":
                    ptr = self.store_mat4(fb, v)
                    fb.emit(f"call void @rt_output_frame(ptr {nm}, "
                            f"ptr {ptr})")
                elif ty == "quat":
                    comps = [self.extract_n(fb, v, i, 4)
                             for i in range(4)]
                    fb.emit(f"call void @rt_output_quat(ptr {nm}, "
                            + ", ".join(f"float {c}" for c in comps)
                            + ")")
                elif ty == "shape":
                    fb.emit(f"call void @rt_output_shape(ptr {nm}, "
                            f"ptr {v})")
                elif ty == "path":
                    fb.emit(f"call void @rt_output_path(ptr {nm}, "
                            f"ptr {v})")
            elif isinstance(stmt, A.Assert):
                self.gen_assert(fb, stmt, env)
            elif isinstance(stmt, A.Note):
                # Semantic annotation (v0.39): emits a note line and
                # is collected into --summary; no effect on values.
                target_ptr = (self.string_global(stmt.target)
                              if stmt.target is not None else "null")
                key_ptr = self.string_global(stmt.key)
                text_ptr = self.string_global(stmt.text)
                fb.emit(f"call void @rt_note(ptr {target_ptr}, "
                        f"ptr {key_ptr}, ptr {text_ptr})")
            elif isinstance(stmt, A.For):
                self.gen_for(fb, stmt, env)

    def gen_assert(self, fb, stmt, env, compound=None):
        """assert ["label"] expr;  (scene)
        require ["label"] expr;  (compound precondition, v0.43)

        A top-level f32/i32 comparison is evaluated operand-wise so
        the runtime can show both values on failure (the actual
        error magnitude for abs(x - expected) < eps checks). The
        label, when present, replaces the line number in the
        output. A require passes the compound name along: the
        runtime stays silent while it holds and prints one FAIL
        line per require site when it does not.
        """
        label_ptr = (self.string_global(stmt.label)
                     if stmt.label is not None else "null")
        comp_ptr = (self.string_global(compound)
                    if compound is not None else None)
        expr = stmt.expr
        if (isinstance(expr, A.Binary)
                and expr.op in ("==", "!=", "<", "<=", ">", ">=")
                and expr.lhs.ty == "i32"):
            a = self.gen_expr(fb, expr.lhs, env)
            b = self.gen_expr(fb, expr.rhs, env)
            pred = {"==": "eq", "!=": "ne", "<": "slt",
                    "<=": "sle", ">": "sgt", ">=": "sge"}[expr.op]
            cmpv = self.binop(fb, f"icmp {pred}", "i32", a, b)
            t = fb.fresh("ok")
            fb.emit(f"{t} = zext i1 {cmpv} to i32")
            op_ptr = self.string_global(expr.op)
            if compound is not None:
                fb.emit(f"call void @rt_require_cmp_i32(i32 {t}, "
                        f"i32 {stmt.line}, i32 {stmt.col}, "
                        f"ptr {label_ptr}, "
                        f"ptr {comp_ptr}, ptr {op_ptr}, "
                        f"i32 {a}, i32 {b})")
            else:
                fb.emit(f"call void @rt_assert_cmp_i32(i32 {t}, "
                        f"i32 {stmt.line}, ptr {label_ptr}, "
                        f"ptr {op_ptr}, i32 {a}, i32 {b})")
            return
        if (isinstance(expr, A.Binary)
                and expr.op in ("==", "!=", "<", "<=", ">", ">=")
                and expr.lhs.ty == "f32"):
            a = self.gen_expr(fb, expr.lhs, env)
            b = self.gen_expr(fb, expr.rhs, env)
            pred = {"==": "oeq", "!=": "one", "<": "olt",
                    "<=": "ole", ">": "ogt", ">=": "oge"}[expr.op]
            cmpv = self.binop(fb, f"fcmp {pred}", "float", a, b)
            t = fb.fresh("ok")
            fb.emit(f"{t} = zext i1 {cmpv} to i32")
            op_ptr = self.string_global(expr.op)
            if compound is not None:
                fb.emit(f"call void @rt_require_cmp(i32 {t}, "
                        f"i32 {stmt.line}, i32 {stmt.col}, "
                        f"ptr {label_ptr}, "
                        f"ptr {comp_ptr}, ptr {op_ptr}, "
                        f"float {a}, float {b})")
            else:
                fb.emit(f"call void @rt_assert_cmp(i32 {t}, "
                        f"i32 {stmt.line}, ptr {label_ptr}, "
                        f"ptr {op_ptr}, float {a}, float {b})")
            return
        v = self.gen_expr(fb, expr, env)
        t = fb.fresh("ok")
        fb.emit(f"{t} = zext i1 {v} to i32")
        if compound is not None:
            fb.emit(f"call void @rt_require(i32 {t}, "
                    f"i32 {stmt.line}, i32 {stmt.col}, "
                    f"ptr {label_ptr}, ptr {comp_ptr})")
        else:
            fb.emit(f"call void @rt_assert(i32 {t}, i32 {stmt.line}, "
                    f"ptr {label_ptr})")

    def loop_slot(self, fb, var_ty):
        """Loop-variable slot initialized to 0 (f32 or i32, v0.34)."""
        slot = fb.alloca(IR_TYPE[var_ty], "loopvar")
        zero = "0" if var_ty == "i32" else "0.0"
        fb.emit(f"store {IR_TYPE[var_ty]} {zero}, ptr {slot}")
        return slot

    def loop_cond(self, fb, slot, var_ty, count):
        cur = fb.fresh("i")
        fb.emit(f"{cur} = load {IR_TYPE[var_ty]}, ptr {slot}")
        cmpv = fb.fresh("cmp")
        if var_ty == "i32":
            fb.emit(f"{cmpv} = icmp slt i32 {cur}, {count}")
        else:
            fb.emit(f"{cmpv} = fcmp olt float {cur}, {count}")
        return cur, cmpv

    def loop_step(self, fb, slot, var_ty, cur):
        nxt = fb.fresh("inext")
        if var_ty == "i32":
            fb.emit(f"{nxt} = add i32 {cur}, 1")
        else:
            fb.emit(f"{nxt} = fadd float {cur}, 1.0")
        fb.emit(f"store {IR_TYPE[var_ty]} {nxt}, ptr {slot}")

    def gen_for(self, fb, stmt, env):
        count = self.gen_expr(fb, stmt.count, env)
        slot = self.loop_slot(fb, stmt.var_ty)
        cond_label = fb.start_block()
        # placeholder branch from previous block is emitted below by patching:
        # we emitted nothing yet into the previous block, so add branch there.
        fb.blocks[-2][1].append(f"  br label %{cond_label}")
        cur, cmpv = self.loop_cond(fb, slot, stmt.var_ty, count)
        body_label = fb.start_block()
        exit_label = None  # created after body
        cond_block = fb.blocks[-2]
        inner = dict(env)
        inner[stmt.var] = cur
        self.gen_scene_stmts(fb, stmt.body, inner)
        # increment and jump back
        self.loop_step(fb, slot, stmt.var_ty, cur)
        fb.emit(f"br label %{cond_label}")
        exit_label = fb.start_block()
        cond_block[1].append(
            f"  br i1 {cmpv}, label %{body_label}, label %{exit_label}")

    def store_mat4(self, fb, m):
        slot = fb.alloca("[16 x float]", "mat")
        for i in range(16):
            e = self.extract_n(fb, m, i, 16)
            p = fb.fresh("p")
            fb.emit(f"{p} = getelementptr [16 x float], ptr {slot}, "
                    f"i64 0, i64 {i}")
            fb.emit(f"store float {e}, ptr {p}")
        return slot

    def build_quat(self, fb, comps):
        v = "poison"
        for i, c in enumerate(comps):
            t = fb.fresh("q")
            fb.emit(f"{t} = insertelement <4 x float> {v}, "
                    f"float {c}, i32 {i}")
            v = t
        return v

    def store_floats(self, fb, v, n, name):
        """Store an <n x float> value into an alloca buffer for a
        runtime call (quat / vec3 arguments, v1.04)."""
        slot = fb.alloca(f"[{n} x float]", name)
        for i in range(n):
            e = self.extract_n(fb, v, i, n)
            p = fb.fresh("p")
            fb.emit(f"{p} = getelementptr [{n} x float], "
                    f"ptr {slot}, i64 0, i64 {i}")
            fb.emit(f"store float {e}, ptr {p}")
        return slot

    def load_floats(self, fb, slot, n):
        comps = []
        for i in range(n):
            p = fb.fresh("p")
            fb.emit(f"{p} = getelementptr [{n} x float], "
                    f"ptr {slot}, i64 0, i64 {i}")
            t = fb.fresh("ld")
            fb.emit(f"{t} = load float, ptr {p}")
            comps.append(t)
        return comps

    def quat_call(self, fb, fn, ptr_args, float_args=()):
        """Call an rt_quat_* helper writing a quat to a fresh
        buffer; ptr_args are (value, n_floats) pairs to store."""
        stored = [self.store_floats(fb, v, n, "quat_in")
                  for v, n in ptr_args]
        out = fb.alloca("[4 x float]", "quat_out")
        parts = [f"ptr {p}" for p in stored]
        parts += [f"float {a}" for a in float_args]
        parts.append(f"ptr {out}")
        fb.emit(f"call void @{fn}({', '.join(parts)})")
        return self.build_quat(fb, self.load_floats(fb, out, 4))

    # ---- expression helpers ----
    def extract_n(self, fb, vec, idx, n):
        t = fb.fresh("e")
        fb.emit(f"{t} = extractelement <{n} x float> {vec}, i32 {idx}")
        return t

    def splat3(self, fb, s):
        t0 = fb.fresh("sp")
        fb.emit(f"{t0} = insertelement <3 x float> poison, float {s}, i32 0")
        t1 = fb.fresh("sp")
        fb.emit(f"{t1} = shufflevector <3 x float> {t0}, <3 x float> poison, "
                f"<3 x i32> zeroinitializer")
        return t1

    def build_vec3(self, fb, comps):
        v = "poison"
        for i, c in enumerate(comps):
            t = fb.fresh("v")
            fb.emit(f"{t} = insertelement <3 x float> {v}, float {c}, i32 {i}")
            v = t
        return v

    def build_mat4(self, fb, elems):
        """elems: list of 16 entries, each an SSA name or None for 0.0."""
        v = "zeroinitializer"
        for i, e in enumerate(elems):
            if e is None:
                continue
            t = fb.fresh("m")
            fb.emit(f"{t} = insertelement <16 x float> {v}, float {e}, i32 {i}")
            v = t
        return v

    def binop(self, fb, op, ty, a, b):
        t = fb.fresh("r")
        fb.emit(f"{t} = {op} {ty} {a}, {b}")
        return t

    # ---- expressions ----
    def gen_expr(self, fb, expr, env):
        if isinstance(expr, A.Num):
            if expr.ty == "i32":
                # 2147483648 only reaches here negated (checker);
                # wrap to the i32 bit pattern's signed reading.
                v = expr.int_value
                return str(v - 2**32 if v >= 2**31 else v)
            return f32_const(expr.value)
        if isinstance(expr, A.Bool):
            return "true" if expr.value else "false"
        if isinstance(expr, A.Str):
            # shape / path literal (v0.51/v0.52): the interned
            # name itself, whichever of the two types the checker
            # gave it
            return self.string_global(expr.value)
        if isinstance(expr, A.Var):
            if expr.name not in env and expr.name in ("pi", "tau"):
                import math
                return f32_const(math.pi if expr.name == "pi" else math.tau)
            return env[expr.name]
        if isinstance(expr, A.Field):
            obj = self.gen_expr(fb, expr.obj, env)
            if is_struct(expr.obj.ty):
                comp = self.compounds[expr.obj.ty[1]]
                t = fb.fresh("port")
                fb.emit(f"{t} = extractvalue {self.struct_ir_type(comp)} "
                        f"{obj}, {expr.port_index}")
                return t
            if expr.obj.ty == "quat":
                return self.extract_n(
                    fb, obj, "xyzw".index(expr.name), 4)
            # vec3 component
            return self.extract_n(fb, obj, "xyz".index(expr.name), 3)
        if isinstance(expr, A.Unary):
            v = self.gen_expr(fb, expr.expr, env)
            if expr.op == "!":
                t = fb.fresh("not")
                fb.emit(f"{t} = xor i1 {v}, true")
                return t
            if expr.ty == "i32":
                return self.binop(fb, "sub", "i32", "0", v)
            return self._fneg(fb, expr.ty, v)
        if isinstance(expr, A.Binary):
            return self.gen_binary(fb, expr, env)
        if isinstance(expr, A.If):
            return self.gen_if(fb, expr, env)
        if isinstance(expr, A.Collect):
            return self.gen_collect(fb, expr, env)
        if isinstance(expr, A.Fold):
            return self.gen_fold(fb, expr, env)
        if isinstance(expr, A.Block):
            inner = dict(env)
            for stmt in expr.stmts:
                self.gen_let(fb, stmt, inner)
            return self.gen_expr(fb, expr.expr, inner)
        if isinstance(expr, A.Call):
            return self.gen_call(fb, expr, env)
        if isinstance(expr, A.ArrayLit):
            return self.gen_array_lit(fb, expr, env)
        if isinstance(expr, A.Index):
            return self.gen_index(fb, expr, env)
        raise AssertionError(f"unknown node {expr!r}")

    # ---- arrays (v0.27) ----
    def store_elem(self, fb, value, elem_ty, buf, offset):
        """Store one element's packed floats into buf at float
        offset; returns the next offset."""
        n = ELEM_FLOATS[elem_ty]
        if elem_ty == "i32":
            # packed-float array storage holds the i32 bit pattern
            t = fb.fresh("bits")
            fb.emit(f"{t} = bitcast i32 {value} to float")
            value = t
        comps = [value] if n == 1 else \
            [self.extract_n(fb, value, i, n) for i in range(n)]
        for c in comps:
            ptr = fb.fresh("p")
            fb.emit(f"{ptr} = getelementptr float, ptr {buf}, "
                    f"i64 {offset}")
            fb.emit(f"store float {c}, ptr {ptr}")
            offset += 1
        return offset

    def load_elem(self, fb, elem_ty, buf, offset=0):
        n = ELEM_FLOATS[elem_ty]
        comps = []
        for i in range(n):
            ptr = fb.fresh("p")
            fb.emit(f"{ptr} = getelementptr float, ptr {buf}, "
                    f"i64 {offset + i}")
            v = fb.fresh("elem")
            fb.emit(f"{v} = load float, ptr {ptr}")
            comps.append(v)
        if elem_ty == "f32":
            return comps[0]
        if elem_ty == "i32":
            t = fb.fresh("bits")
            fb.emit(f"{t} = bitcast float {comps[0]} to i32")
            return t
        if elem_ty == "vec3":
            return self.build_vec3(fb, comps)
        if elem_ty == "quat":
            return self.build_quat(fb, comps)
        return self.build_mat4(fb, comps)

    def gen_array_lit(self, fb, expr, env):
        elem_ty = expr.ty[1]
        ef = ELEM_FLOATS[elem_ty]
        buf = fb.alloca(f"[{len(expr.elems) * ef} x float]", "array_lit")
        offset = 0
        for e in expr.elems:
            v = self.gen_expr(fb, e, env)
            offset = self.store_elem(fb, v, elem_ty, buf, offset)
        t = fb.fresh("array")
        fb.emit(f"{t} = call ptr @rt_array_from(ptr {buf}, "
                f"i32 {len(expr.elems)}, i32 {ef})")
        return t

    def gen_index(self, fb, expr, env):
        arr = self.gen_expr(fb, expr.obj, env)
        index = self.gen_expr(fb, expr.index, env)
        ef = ELEM_FLOATS[expr.ty]
        buf = fb.alloca(f"[{ef} x float]", "array_elem")
        if expr.index.ty == "i32":
            fb.emit(f"call void @rt_array_get_i32(ptr {arr}, "
                    f"i32 {index}, ptr {buf})")
        else:
            fb.emit(f"call void @rt_array_get(ptr {arr}, "
                    f"float {index}, ptr {buf})")
        return self.load_elem(fb, expr.ty, buf)

    def _fneg(self, fb, ty, v):
        t = fb.fresh("neg")
        fb.emit(f"{t} = fneg {IR_TYPE[ty]} {v}")
        return t

    def gen_if(self, fb, expr, env):
        cond = self.gen_expr(fb, expr.cond, env)
        then_label = fb.start_block()
        # branch will be patched into the block before then_label
        pred_block = fb.blocks[-2]
        then_val = self.gen_expr(fb, expr.then, env)
        then_end = fb.current_label
        else_label = fb.start_block()
        else_val = self.gen_expr(fb, expr.els, env)
        else_end = fb.current_label
        merge_label = fb.start_block()
        # patch branches
        pred_block[1].append(
            f"  br i1 {cond}, label %{then_label}, label %{else_label}")
        # append jumps to merge at end of then/else end blocks
        for label, lines in fb.blocks:
            if label == then_end:
                lines.append(f"  br label %{merge_label}")
            if label == else_end:
                lines.append(f"  br label %{merge_label}")
        t = fb.fresh("if")
        fb.emit(f"{t} = phi {self.ir_type(expr.ty)} "
                f"[ {then_val}, %{then_end} ], [ {else_val}, %{else_end} ]")
        return t

    def gen_collect(self, fb, expr, env):
        """collect i in range(n) { body } -> merged set value
        (instances / splats / geometry; for field, merge is union
        and the empty field is the identity), or, when the body is
        f32 / vec3 / mat4 / quat, an array of the body values in
        iteration
        order (v0.27).

        Loop with an accumulator slot holding the value built so far;
        each iteration merges/appends the body value in. Pure from
        the language's point of view (the accumulator never escapes).
        """
        count = self.gen_expr(fb, expr.count, env)
        acc_slot = fb.alloca("ptr", "collect_acc")
        empty = fb.fresh("empty")
        if is_array(expr.ty):
            fb.emit(f"{empty} = call ptr @rt_array_empty"
                    f"(i32 {ELEM_FLOATS[expr.ty[1]]})")
        else:
            fb.emit(f"{empty} = call ptr @rt_{expr.ty}_empty()")
        fb.emit(f"store ptr {empty}, ptr {acc_slot}")
        slot = self.loop_slot(fb, expr.var_ty)
        cond_label = fb.start_block()
        fb.blocks[-2][1].append(f"  br label %{cond_label}")
        cur, cmpv = self.loop_cond(fb, slot, expr.var_ty, count)
        body_label = fb.start_block()
        cond_block = fb.blocks[-2]
        inner = dict(env)
        inner[expr.var] = cur
        body_val = self.gen_expr(fb, expr.body, inner)
        acc = fb.fresh("acc")
        fb.emit(f"{acc} = load ptr, ptr {acc_slot}")
        merged = fb.fresh("merged")
        if is_array(expr.ty):
            ef = ELEM_FLOATS[expr.ty[1]]
            buf = fb.alloca(f"[{ef} x float]", "collect_elem")
            self.store_elem(fb, body_val, expr.ty[1], buf, 0)
            fb.emit(f"{merged} = call ptr @rt_array_collect_append"
                    f"(ptr {acc}, ptr {buf})")
        elif expr.ty == "field":
            # field merge is a union tree node (O(1)); no copy
            fb.emit(f"{merged} = call ptr @rt_field_merge(ptr {acc}, "
                    f"ptr {body_val})")
        else:
            # in-place amortized append into the collect-internal
            # accumulator (v0.33); merge-per-iteration was O(n^2)
            # in both copy volume and arena memory
            fb.emit(f"{merged} = call ptr "
                    f"@rt_{expr.ty}_collect_append(ptr {acc}, "
                    f"ptr {body_val})")
        fb.emit(f"store ptr {merged}, ptr {acc_slot}")
        self.loop_step(fb, slot, expr.var_ty, cur)
        fb.emit(f"br label %{cond_label}")
        exit_label = fb.start_block()
        cond_block[1].append(
            f"  br i1 {cmpv}, label %{body_label}, label %{exit_label}")
        result = fb.fresh("collect")
        fb.emit(f"{result} = load ptr, ptr {acc_slot}")
        return result

    # ---- fold / simulation checkpoints (v0.11, arrays v0.45) ----
    def ir_type_of(self, ty):
        return self.ir_type(ty)

    def is_serializable(self, ty):
        """Types that serialize to plain bytes: numbers, bools,
        vectors, matrices, arrays of those, bundles of those.
        Mirrors checker._is_cacheable_type; decides both checkpoint
        eligibility (checker) and per-step arena generation resets
        with a scratch-held state (here)."""
        if ty in ("f32", "i32", "bool", "vec3", "mat4", "quat"):
            return True
        if is_array(ty):
            return ty[1] in ("f32", "i32", "vec3", "mat4", "quat")
        if is_struct(ty):
            comp = self.compounds[ty[1]]
            return all(self.is_serializable(port.ty)
                       for port in comp.outputs)
        return False

    def offset_add(self, fb, offset, n):
        """offset/n are int constants or i64 SSA names."""
        if isinstance(offset, int) and isinstance(n, int):
            return offset + n
        t = fb.fresh("off")
        fb.emit(f"{t} = add i64 {offset}, {n}")
        return t

    def serialized_size(self, fb, value, ty):
        """Serialized size in bytes: int when static, else i64 SSA
        (array lengths are runtime values)."""
        if ty in ("f32", "i32", "bool"):
            return 4
        if ty == "vec3":
            return 12
        if ty == "mat4":
            return 64
        if ty == "quat":
            return 16
        if is_array(ty):
            t = fb.fresh("arrsize")
            fb.emit(f"{t} = call i64 @rt_array_serialized_size"
                    f"(ptr {value})")
            return t
        if is_struct(ty):
            comp = self.compounds[ty[1]]
            total = 0
            for i, port in enumerate(comp.outputs):
                v = fb.fresh("port")
                fb.emit(f"{v} = extractvalue "
                        f"{self.struct_ir_type(comp)} {value}, {i}")
                total = self.offset_add(
                    fb, total,
                    self.serialized_size(fb, v, port.ty))
            return total
        raise AssertionError(f"not serializable: {ty}")

    def serialize(self, fb, value, ty, buf, offset):
        """Store a serializable value into buf+offset; returns the
        next offset (int or i64 SSA). Arrays write count + packed
        elements via the runtime, which owns the array layout."""
        def slot_ptr(off):
            p = fb.fresh("sp")
            fb.emit(f"{p} = getelementptr i8, ptr {buf}, i64 {off}")
            return p

        if ty == "f32":
            fb.emit(f"store float {value}, ptr {slot_ptr(offset)}")
            return self.offset_add(fb, offset, 4)
        if ty == "i32":
            fb.emit(f"store i32 {value}, ptr {slot_ptr(offset)}")
            return self.offset_add(fb, offset, 4)
        if ty == "bool":
            t = fb.fresh("ok")
            fb.emit(f"{t} = zext i1 {value} to i32")
            fb.emit(f"store i32 {t}, ptr {slot_ptr(offset)}")
            return self.offset_add(fb, offset, 4)
        if ty in ("vec3", "mat4", "quat"):
            n = {"vec3": 3, "mat4": 16, "quat": 4}[ty]
            for i in range(n):
                e = self.extract_n(fb, value, i, n)
                fb.emit(f"store float {e}, ptr {slot_ptr(offset)}")
                offset = self.offset_add(fb, offset, 4)
            return offset
        if is_array(ty):
            dst = slot_ptr(offset)
            written = fb.fresh("arrbytes")
            fb.emit(f"{written} = call i64 @rt_array_write"
                    f"(ptr {value}, ptr {dst})")
            return self.offset_add(fb, offset, written)
        if is_struct(ty):
            comp = self.compounds[ty[1]]
            for i, port in enumerate(comp.outputs):
                t = fb.fresh("port")
                fb.emit(f"{t} = extractvalue "
                        f"{self.struct_ir_type(comp)} {value}, {i}")
                offset = self.serialize(fb, t, port.ty, buf, offset)
            return offset
        raise AssertionError(f"not serializable: {ty}")

    def deserialize(self, fb, ty, buf, offset, scratch=False):
        """Load a serializable value from buf+offset; returns
        (value, next offset). Array values are allocated in the
        arena, or in malloc'd scratch when scratch=True (fold state
        held between steps, freed with free_scratch_arrays)."""
        def slot_ptr(off):
            p = fb.fresh("sp")
            fb.emit(f"{p} = getelementptr i8, ptr {buf}, i64 {off}")
            return p

        if ty == "f32":
            t = fb.fresh("ld")
            fb.emit(f"{t} = load float, ptr {slot_ptr(offset)}")
            return t, self.offset_add(fb, offset, 4)
        if ty == "i32":
            t = fb.fresh("ld")
            fb.emit(f"{t} = load i32, ptr {slot_ptr(offset)}")
            return t, self.offset_add(fb, offset, 4)
        if ty == "bool":
            t = fb.fresh("ld")
            fb.emit(f"{t} = load i32, ptr {slot_ptr(offset)}")
            b = fb.fresh("boolv")
            fb.emit(f"{b} = icmp ne i32 {t}, 0")
            return b, self.offset_add(fb, offset, 4)
        if ty in ("vec3", "mat4", "quat"):
            n = {"vec3": 3, "mat4": 16, "quat": 4}[ty]
            comps = []
            for _ in range(n):
                t = fb.fresh("ld")
                fb.emit(f"{t} = load float, ptr {slot_ptr(offset)}")
                comps.append(t)
                offset = self.offset_add(fb, offset, 4)
            if ty == "vec3":
                return self.build_vec3(fb, comps), offset
            if ty == "quat":
                return self.build_quat(fb, comps), offset
            return self.build_mat4(fb, comps), offset
        if is_array(ty):
            src = slot_ptr(offset)
            bytes_slot = fb.alloca("i64", "arrbytes")
            arr = fb.fresh("array")
            fb.emit(f"{arr} = call ptr @rt_array_read(ptr {src}, "
                    f"i32 {ELEM_FLOATS[ty[1]]}, ptr {bytes_slot}, "
                    f"i32 {1 if scratch else 0})")
            nbytes = fb.fresh("arrnbytes")
            fb.emit(f"{nbytes} = load i64, ptr {bytes_slot}")
            return arr, self.offset_add(fb, offset, nbytes)
        if is_struct(ty):
            comp = self.compounds[ty[1]]
            agg = "poison"
            for i, port in enumerate(comp.outputs):
                v, offset = self.deserialize(fb, port.ty, buf, offset,
                                             scratch)
                t = fb.fresh("ret")
                fb.emit(f"{t} = insertvalue {self.struct_ir_type(comp)} "
                        f"{agg}, {self.ir_type(port.ty)} {v}, {i}")
                agg = t
            return agg, offset
        raise AssertionError(f"not serializable: {ty}")

    def free_scratch_arrays(self, fb, value, ty):
        """Free the malloc'd arrays of a scratch-held state value
        (deserialize with scratch=True). Numeric parts own nothing.
        Each array field is a distinct allocation even when the
        state was built from aliased arrays, because serialization
        copies every field separately."""
        if is_array(ty):
            fb.emit(f"call void @rt_array_scratch_free(ptr {value})")
        elif is_struct(ty):
            comp = self.compounds[ty[1]]
            for i, port in enumerate(comp.outputs):
                t = fb.fresh("port")
                fb.emit(f"{t} = extractvalue "
                        f"{self.struct_ir_type(comp)} {value}, {i}")
                self.free_scratch_arrays(fb, t, port.ty)

    def serialize_to_scratch(self, fb, value, ty):
        """Serialize into a fresh malloc'd buffer; returns
        (buf, size). Caller frees buf with rt_scratch_free."""
        size = self.serialized_size(fb, value, ty)
        buf = fb.fresh("serbuf")
        fb.emit(f"{buf} = call ptr @rt_scratch_alloc(i64 {size})")
        self.serialize(fb, value, ty, buf, 0)
        return buf, size

    def gen_fold(self, fb, expr, env):
        """fold i in range(n) from initial as state [checkpoint K] { body }

        Pure state transition: the accumulator slot holds S(i), each
        iteration replaces it with body(S(i), i). With a checkpoint
        interval, the runtime cache is consulted before the loop: the
        nearest cached state at or before the target step (keyed by
        program hash + fold site + initial state + captured parameter
        values) becomes the starting point, interval states are stored
        along the way, and the exact final state is remembered in
        memory so continuous evaluation (frame after frame) only
        computes the new steps. Resuming is bitwise identical to
        computing from step 0: the same f32 operations in the same
        order, just fewer of them. Array state checkpoints the same
        way since v0.45 (initial/captured bytes include array counts
        and contents; the stored state's length may differ from the
        initial's).

        Arena generations (v0.45): when the state is serializable
        (numeric / arrays / bundle), the state between steps lives
        in malloc'd scratch -- deep-copied through serialization
        each step -- and the body evaluates inside an arena
        push/pop, so body intermediates never accumulate over steps
        and the previous state generation is freed. Captured
        parameters were allocated before the push and survive it;
        only the serialized state crosses the pop, which is exactly
        the value-semantics boundary. The fold result is
        deserialized into the arena at the end. Non-serializable
        states (instances/geometry/splats/field) keep the plain
        accumulator: their intermediates accumulate until the frame
        reset in main.
        """
        count = self.gen_expr(fb, expr.count, env)
        # the checkpoint runtime speaks float step counts
        count_f = count
        if expr.var_ty == "i32":
            count_f = fb.fresh("countf")
            fb.emit(f"{count_f} = sitofp i32 {count} to float")
        initial = self.gen_expr(fb, expr.initial, env)
        state_ty = expr.ty
        relocatable = self.is_serializable(state_ty)
        acc_slot = fb.alloca(self.ir_type_of(state_ty), "fold_acc")
        slot = fb.alloca(IR_TYPE[expr.var_ty], "loopvar")
        checkpoint = expr.checkpoint
        key_id = key_buf = key_len = init_buf = init_len = None
        start_slot = None
        if checkpoint is not None:
            init_buf, init_len = self.serialize_to_scratch(
                fb, initial, state_ty)
            key_len = 0
            for name, ty in expr.captured:
                key_len = self.offset_add(
                    fb, key_len,
                    self.serialized_size(fb, env[name], ty))
            key_buf = fb.fresh("simkey")
            fb.emit(f"{key_buf} = call ptr @rt_scratch_alloc"
                    f"(i64 {key_len})")
            offset = 0
            for name, ty in expr.captured:
                offset = self.serialize(fb, env[name], ty, key_buf,
                                        offset)
            if is_struct(state_ty):
                sig = ",".join(
                    f"{p.name}:"
                    f"{p.ty[1] + '[]' if is_array(p.ty) else p.ty}"
                    for p in self.compounds[state_ty[1]].outputs)
            elif is_array(state_ty):
                sig = state_ty[1] + "[]"
            else:
                sig = state_ty
            key_id = self.string_global(
                f"sim:{self.program.cache_key}:{expr.line}:{expr.col}:"
                f"{sig}:{checkpoint}")
            start_slot = fb.alloca("i64", "sim_start")
            state_out_slot = fb.alloca("ptr", "sim_state_out")
            state_len_slot = fb.alloca("i64", "sim_state_len")
            start = fb.fresh("simstart")
            fb.emit(
                f"{start} = call i64 @rt_sim_cache_lookup(ptr {key_id}, "
                f"ptr {key_buf}, i64 {key_len}, ptr {init_buf}, "
                f"i64 {init_len}, ptr {state_out_slot}, "
                f"ptr {state_len_slot}, float {count_f}, "
                f"i64 {checkpoint})")
            fb.emit(f"store i64 {start}, ptr {start_slot}")
            if expr.var_ty == "i32":
                start_i = fb.fresh("simstarti")
                fb.emit(f"{start_i} = trunc i64 {start} to i32")
                fb.emit(f"store i32 {start_i}, ptr {slot}")
            else:
                start_f = fb.fresh("simstartf")
                fb.emit(f"{start_f} = sitofp i64 {start} to float")
                fb.emit(f"store float {start_f}, ptr {slot}")
            state_out = fb.fresh("simstateout")
            fb.emit(f"{state_out} = load ptr, ptr {state_out_slot}")
            hit = fb.fresh("simhit")
            fb.emit(f"{hit} = icmp ne ptr {state_out}, null")
            src = fb.fresh("simsrc")
            fb.emit(f"{src} = select i1 {hit}, ptr {state_out}, "
                    f"ptr {init_buf}")
            resumed, _ = self.deserialize(fb, state_ty, src, 0,
                                          scratch=True)
            fb.emit(f"store {self.ir_type_of(state_ty)} {resumed}, "
                    f"ptr {acc_slot}")
            fb.emit(f"call void @rt_scratch_free(ptr {state_out})")
        elif relocatable:
            buf, _ = self.serialize_to_scratch(fb, initial, state_ty)
            scratch_state, _ = self.deserialize(fb, state_ty, buf, 0,
                                                scratch=True)
            fb.emit(f"call void @rt_scratch_free(ptr {buf})")
            fb.emit(f"store {self.ir_type_of(state_ty)} "
                    f"{scratch_state}, ptr {acc_slot}")
            zero = "0" if expr.var_ty == "i32" else "0.0"
            fb.emit(f"store {IR_TYPE[expr.var_ty]} {zero}, ptr {slot}")
        else:
            fb.emit(f"store {self.ir_type_of(state_ty)} {initial}, "
                    f"ptr {acc_slot}")
            zero = "0" if expr.var_ty == "i32" else "0.0"
            fb.emit(f"store {IR_TYPE[expr.var_ty]} {zero}, ptr {slot}")
        cond_label = fb.start_block()
        fb.blocks[-2][1].append(f"  br label %{cond_label}")
        cur, cmpv = self.loop_cond(fb, slot, expr.var_ty, count)
        body_label = fb.start_block()
        cond_block = fb.blocks[-2]
        acc = fb.fresh("state")
        fb.emit(f"{acc} = load {self.ir_type_of(state_ty)}, ptr {acc_slot}")
        if relocatable:
            fb.emit("call void @rt_arena_push()")
        inner = dict(env)
        inner[expr.var] = cur
        inner[expr.state_var] = acc
        body_val = self.gen_expr(fb, expr.body, inner)
        if relocatable:
            buf, size = self.serialize_to_scratch(fb, body_val,
                                                  state_ty)
            if checkpoint is not None:
                cur_f = cur
                if expr.var_ty == "i32":
                    cur_f = fb.fresh("curf")
                    fb.emit(f"{cur_f} = sitofp i32 {cur} to float")
                done_step = fb.fresh("simstep")
                fb.emit(f"{done_step} = fadd float {cur_f}, 1.0")
                fb.emit(
                    f"call void @rt_sim_cache_store_maybe"
                    f"(ptr {key_id}, ptr {key_buf}, i64 {key_len}, "
                    f"ptr {init_buf}, i64 {init_len}, ptr {buf}, "
                    f"i64 {size}, float {done_step}, "
                    f"i64 {checkpoint})")
            fb.emit("call void @rt_arena_pop()")
            next_state, _ = self.deserialize(fb, state_ty, buf, 0,
                                             scratch=True)
            fb.emit(f"call void @rt_scratch_free(ptr {buf})")
            self.free_scratch_arrays(fb, acc, state_ty)
            fb.emit(f"store {self.ir_type_of(state_ty)} {next_state}, "
                    f"ptr {acc_slot}")
        else:
            fb.emit(f"store {self.ir_type_of(state_ty)} {body_val}, "
                    f"ptr {acc_slot}")
        self.loop_step(fb, slot, expr.var_ty, cur)
        fb.emit(f"br label %{cond_label}")
        exit_label = fb.start_block()
        cond_block[1].append(
            f"  br i1 {cmpv}, label %{body_label}, label %{exit_label}")
        result_acc = fb.fresh("fold")
        fb.emit(f"{result_acc} = load {self.ir_type_of(state_ty)}, "
                f"ptr {acc_slot}")
        if relocatable:
            buf, size = self.serialize_to_scratch(fb, result_acc,
                                                  state_ty)
            if checkpoint is not None:
                fb.emit(
                    f"call void @rt_sim_cache_remember(ptr {key_id}, "
                    f"ptr {key_buf}, i64 {key_len}, ptr {init_buf}, "
                    f"i64 {init_len}, ptr {buf}, i64 {size}, "
                    f"float {count_f})")
                start = fb.fresh("simstart")
                fb.emit(f"{start} = load i64, ptr {start_slot}")
                fb.emit(f"call void @rt_sim_record_steps"
                        f"(float {count_f}, i64 {start})")
            result, _ = self.deserialize(fb, state_ty, buf, 0,
                                         scratch=False)
            fb.emit(f"call void @rt_scratch_free(ptr {buf})")
            self.free_scratch_arrays(fb, result_acc, state_ty)
        else:
            result = result_acc
        if checkpoint is not None:
            fb.emit(f"call void @rt_scratch_free(ptr {init_buf})")
            fb.emit(f"call void @rt_scratch_free(ptr {key_buf})")
        return result

    def gen_binary(self, fb, expr, env):
        op = expr.op
        lt, rt = expr.lhs.ty, expr.rhs.ty
        a = self.gen_expr(fb, expr.lhs, env)
        b = self.gen_expr(fb, expr.rhs, env)
        if op in ("&&", "||"):
            return self.binop(fb, "and" if op == "&&" else "or", "i1", a, b)
        if op in ("==", "!="):
            if lt == "bool":
                return self.binop(
                    fb, "icmp eq" if op == "==" else "icmp ne", "i1", a, b)
            if lt in ("shape", "path"):
                # strcmp, not pointer identity (see module docstring)
                t = fb.fresh(f"{lt}eq")
                fb.emit(f"{t} = call i32 @rt_{lt}_equal(ptr {a}, "
                        f"ptr {b})")
                eq = fb.fresh("eq")
                fb.emit(f"{eq} = trunc i32 {t} to i1")
                if op == "==":
                    return eq
                return self.binop(fb, "xor", "i1", eq, "true")
            if lt == "i32":
                return self.binop(
                    fb, "icmp eq" if op == "==" else "icmp ne", "i32", a, b)
            pred = "oeq" if op == "==" else "one"
            return self.binop(fb, f"fcmp {pred}", "float", a, b)
        if op in ("<", "<=", ">", ">="):
            if lt == "i32":
                pred = {"<": "slt", "<=": "sle",
                        ">": "sgt", ">=": "sge"}[op]
                return self.binop(fb, f"icmp {pred}", "i32", a, b)
            pred = {"<": "olt", "<=": "ole", ">": "ogt", ">=": "oge"}[op]
            return self.binop(fb, f"fcmp {pred}", "float", a, b)
        if op in ("+", "-"):
            if lt in ("instances", "splats", "geometry",
                      "field"):  # merge (field: union)
                t = fb.fresh("merged")
                fb.emit(f"{t} = call ptr @rt_{lt}_merge(ptr {a}, "
                        f"ptr {b})")
                return t
            if is_array(lt):  # concatenation
                t = fb.fresh("concat")
                fb.emit(f"{t} = call ptr @rt_array_concat(ptr {a}, "
                        f"ptr {b})")
                return t
            if lt == "i32":
                return self.binop(fb, "add" if op == "+" else "sub",
                                  "i32", a, b)
            ir_op = "fadd" if op == "+" else "fsub"
            return self.binop(fb, ir_op, IR_TYPE[lt], a, b)
        if op == "*":
            if lt == "i32":
                return self.binop(fb, "mul", "i32", a, b)
            if lt == "vec3" and rt == "f32":
                return self.binop(fb, "fmul", "<3 x float>", a, self.splat3(fb, b))
            if lt == "f32" and rt == "vec3":
                return self.binop(fb, "fmul", "<3 x float>", self.splat3(fb, a), b)
            if lt == "f32":
                return self.binop(fb, "fmul", "float", a, b)
            if lt in ("mat4", "frame") and rt == lt:
                return self.mat4_mul(fb, a, b)
            if lt in ("mat4", "frame") and rt == "vec3":
                return self.transform(fb, a, b, point=True)
            if lt in ("mat4", "frame") and rt in (
                    "instances", "splats", "geometry", "field"):
                ptr = self.store_mat4(fb, a)
                t = fb.fresh("xformed")
                fb.emit(f"{t} = call ptr @rt_{rt}_transform(ptr {ptr}, "
                        f"ptr {b})")
                return t
            if lt == rt == "quat":
                return self.quat_call(fb, "rt_quat_mul",
                                      [(a, 4), (b, 4)])
            if lt == "quat" and rt == "vec3":
                qa = self.store_floats(fb, a, 4, "quat_in")
                vb = self.store_floats(fb, b, 3, "vec_in")
                out = fb.alloca("[3 x float]", "vec_out")
                fb.emit(f"call void @rt_quat_rotate(ptr {qa}, "
                        f"ptr {vb}, ptr {out})")
                return self.build_vec3(
                    fb, self.load_floats(fb, out, 3))
        if op in ("/", "%"):
            if lt == "i32":
                # runtime helpers: zero divisor is a runtime error,
                # not LLVM poison; INT_MIN / -1 wraps (v0.34)
                t = fb.fresh("idiv" if op == "/" else "irem")
                fn = "rt_i32_div" if op == "/" else "rt_i32_rem"
                fb.emit(f"{t} = call i32 @{fn}(i32 {a}, i32 {b})")
                return t
            if lt == "f32":
                return self.binop(fb, "fdiv", "float", a, b)
            if lt == "vec3":
                return self.binop(fb, "fdiv", "<3 x float>", a, self.splat3(fb, b))
        raise AssertionError(f"unhandled binary {op} {lt} {rt}")

    def mat4_mul(self, fb, a, b):
        ae = [self.extract_n(fb, a, i, 16) for i in range(16)]
        be = [self.extract_n(fb, b, i, 16) for i in range(16)]
        out = []
        for col in range(4):
            for row in range(4):
                acc = None
                for k in range(4):
                    prod = self.binop(fb, "fmul", "float",
                                      ae[k * 4 + row], be[col * 4 + k])
                    acc = prod if acc is None else self.binop(
                        fb, "fadd", "float", acc, prod)
                out.append(acc)
        return self.build_mat4(fb, out)

    def transform(self, fb, m, v, point):
        me = [self.extract_n(fb, m, i, 16) for i in range(16)]
        ve = [self.extract_n(fb, v, i, 3) for i in range(3)]
        out = []
        for row in range(3):
            acc = None
            for k in range(3):
                prod = self.binop(fb, "fmul", "float", me[k * 4 + row], ve[k])
                acc = prod if acc is None else self.binop(
                    fb, "fadd", "float", acc, prod)
            if point:
                acc = self.binop(fb, "fadd", "float", acc, me[12 + row])
            out.append(acc)
        return self.build_vec3(fb, out)

    # ---- calls ----
    def gen_call(self, fb, expr, env):
        if expr.name == "array_len":
            arr = self.gen_expr(fb, expr.args[0], env)
            t = fb.fresh("len")
            fb.emit(f"{t} = call float @rt_array_len(ptr {arr})")
            return t
        if expr.name in ("instances_one", "instances_one_material"):
            # shape argument: literal or shape value (v0.51);
            # gen_expr yields the interned name pointer either way
            gname = self.gen_expr(fb, expr.args[0], env)
            m = self.gen_expr(fb, expr.args[1], env)
            ptr = self.store_mat4(fb, m)
            t = fb.fresh("inst")
            if expr.name == "instances_one":
                fb.emit(f"{t} = call ptr @rt_instances_one(ptr {gname}, "
                        f"ptr {ptr})")
            else:
                color = self.gen_expr(fb, expr.args[2], env)
                comps = [self.extract_n(fb, color, i, 3)
                         for i in range(3)]
                opacity = self.gen_expr(fb, expr.args[3], env)
                roughness = self.gen_expr(fb, expr.args[4], env)
                if len(expr.args) == 6:
                    emissive = self.gen_expr(fb, expr.args[5], env)
                    ecomps = [self.extract_n(fb, emissive, i, 3)
                              for i in range(3)]
                else:
                    ecomps = ["0.0", "0.0", "0.0"]
                fb.emit(f"{t} = call ptr @rt_instances_one_material"
                        f"(ptr {gname}, ptr {ptr}, "
                        + ", ".join(f"float {c}" for c in comps)
                        + f", float {opacity}, float {roughness}, "
                        + ", ".join(f"float {c}" for c in ecomps)
                        + ")")
            return t
        if expr.name == "instances_rename":
            parts = self.gen_expr(fb, expr.args[0], env)
            from_name = self.gen_expr(fb, expr.args[1], env)
            to_name = self.gen_expr(fb, expr.args[2], env)
            t = fb.fresh("renamed")
            fb.emit(f"{t} = call ptr @rt_instances_rename"
                    f"(ptr {parts}, ptr {from_name}, ptr {to_name})")
            return t
        if expr.name in ("instances_prefix",
                         "instances_prefix_numbered",
                         "geometry_prefix",
                         "geometry_prefix_numbered"):
            parts = self.gen_expr(fb, expr.args[0], env)
            # path argument: literal or path value (v0.52)
            gname = self.gen_expr(fb, expr.args[1], env)
            t = fb.fresh("prefixed")
            if len(expr.args) == 3:
                index = self.gen_expr(fb, expr.args[2], env)
                if expr.args[2].ty == "i32":
                    conv = fb.fresh("indexf")
                    fb.emit(f"{conv} = sitofp i32 {index} to float")
                    index = conv
                rt = f"rt_{expr.name}" \
                    if expr.name.endswith("_numbered") \
                    else f"rt_{expr.name}_index"
                fb.emit(f"{t} = call ptr @{rt}"
                        f"(ptr {parts}, ptr {gname}, float {index})")
            else:
                fb.emit(f"{t} = call ptr @rt_{expr.name}"
                        f"(ptr {parts}, ptr {gname})")
            return t
        if expr.name in ("instances_filter_path",
                         "instances_without_path",
                         "instances_count_path",
                         "geometry_filter_path",
                         "geometry_without_path",
                         "geometry_count_path"):
            parts = self.gen_expr(fb, expr.args[0], env)
            # path argument: literal or path value (v0.52)
            gname = self.gen_expr(fb, expr.args[1], env)
            if expr.name.endswith("_count_path"):
                t = fb.fresh("count")
                fb.emit(f"{t} = call float @rt_{expr.name}"
                        f"(ptr {parts}, ptr {gname})")
            else:
                t = fb.fresh("filtered")
                fb.emit(f"{t} = call ptr @rt_{expr.name}"
                        f"(ptr {parts}, ptr {gname})")
            return t
        if expr.name in ("instances_filter", "instances_without",
                         "instances_count_shape"):
            parts = self.gen_expr(fb, expr.args[0], env)
            gname = self.gen_expr(fb, expr.args[1], env)
            if expr.name in ("instances_filter", "instances_without"):
                t = fb.fresh("filtered")
                fb.emit(f"{t} = call ptr @rt_{expr.name}"
                        f"(ptr {parts}, ptr {gname})")
            else:
                t = fb.fresh("count")
                fb.emit(f"{t} = call float @rt_instances_count_shape"
                        f"(ptr {parts}, ptr {gname})")
            return t
        if expr.name in ("prototypes_bind",
                         "prototypes_bind_paint",
                         "prototypes_has"):
            table = self.gen_expr(fb, expr.args[0], env)
            gname = self.gen_expr(fb, expr.args[1], env)
            if expr.name == "prototypes_has":
                t = fb.fresh("has")
                fb.emit(f"{t} = call i32 @rt_prototypes_has"
                        f"(ptr {table}, ptr {gname})")
                b = fb.fresh("hasb")
                fb.emit(f"{b} = icmp ne i32 {t}, 0")
                return b
            geom = self.gen_expr(fb, expr.args[2], env)
            t = fb.fresh("prototypes")
            if expr.name == "prototypes_bind_paint":
                paint = self.gen_expr(fb, expr.args[3], env)
                fb.emit(f"{t} = call ptr "
                        f"@rt_prototypes_bind_paint"
                        f"(ptr {table}, ptr {gname}, ptr {geom}, "
                        f"ptr {paint})")
            else:
                fb.emit(f"{t} = call ptr @rt_prototypes_bind"
                        f"(ptr {table}, ptr {gname}, ptr {geom})")
            return t
        args = [self.gen_expr(fb, a, env) for a in expr.args]
        name = expr.name
        if name in self.compounds:
            comp = self.compounds[name]
            params = ", ".join(
                f"{self.ir_type(p.ty)} {v}"
                for p, v in zip(comp.inputs, args))
            t = fb.fresh("call")
            fb.emit(f"{t} = call {self.struct_ir_type(comp)} "
                    f"@compound__{name}({params})")
            return t
        return self.gen_builtin(fb, name, args, expr)

    def mat4_inverse(self, fb, m):
        """Full 4x4 inverse via cofactors (column-major in/out)."""
        e = [self.extract_n(fb, m, i, 16) for i in range(16)]
        # a[row][col]
        a = [[e[col * 4 + row] for col in range(4)] for row in range(4)]

        def det3(rows, cols):
            (r0, r1, r2), (c0, c1, c2) = rows, cols
            def mul(x, y):
                return self.binop(fb, "fmul", "float", x, y)
            def sub(x, y):
                return self.binop(fb, "fsub", "float", x, y)
            def add(x, y):
                return self.binop(fb, "fadd", "float", x, y)
            t0 = mul(a[r0][c0], sub(mul(a[r1][c1], a[r2][c2]),
                                     mul(a[r1][c2], a[r2][c1])))
            t1 = mul(a[r0][c1], sub(mul(a[r1][c0], a[r2][c2]),
                                     mul(a[r1][c2], a[r2][c0])))
            t2 = mul(a[r0][c2], sub(mul(a[r1][c0], a[r2][c1]),
                                     mul(a[r1][c1], a[r2][c0])))
            return add(sub(t0, t1), t2)

        cof = [[None] * 4 for _ in range(4)]
        for row in range(4):
            for col in range(4):
                rows = [r for r in range(4) if r != row]
                cols = [c for c in range(4) if c != col]
                d = det3(rows, cols)
                if (row + col) % 2 == 1:
                    d = self._fneg(fb, "f32", d)
                cof[row][col] = d
        # det = sum over first row a[0][col] * cof[0][col]
        det = None
        for col in range(4):
            prod = self.binop(fb, "fmul", "float", a[0][col], cof[0][col])
            det = prod if det is None else self.binop(
                fb, "fadd", "float", det, prod)
        inv_det = self.binop(fb, "fdiv", "float", "1.0", det)
        # inverse[row][col] = cof[col][row] / det ; store column-major
        out = [None] * 16
        for col in range(4):
            for row in range(4):
                out[col * 4 + row] = self.binop(
                    fb, "fmul", "float", cof[col][row], inv_det)
        return self.build_mat4(fb, out)

    # ---- orientation construction (v0.16) ----
    def _select(self, fb, cond, ty, a, b):
        t = fb.fresh("sel")
        fb.emit(f"{t} = select i1 {cond}, {ty} {a}, {ty} {b}")
        return t

    def _safe_normalize(self, fb, v, fallback, expr):
        """normalize(v), or the fallback vec3 when v is (near) zero.

        Deterministic and NaN-free for zero input: the reciprocal
        length is selected to 0 and the fallback blended in with
        weight 1, so no 0 * inf ever materializes in the result.
        """
        len2 = self.gen_builtin(fb, "dot", [v, v], expr)
        cond = self.binop(fb, "fcmp ogt", "float", len2,
                          f32_const(1e-12))
        ln = fb.fresh("len")
        fb.emit(f"{ln} = call float @llvm.sqrt.f32(float {len2})")
        inv = self.binop(fb, "fdiv", "float", "1.0", ln)
        inv = self._select(fb, cond, "float", inv, "0.0")
        scaled = self.binop(fb, "fmul", "<3 x float>", v,
                            self.splat3(fb, inv))
        w = self._select(fb, cond, "float", "0.0", "1.0")
        fb_scaled = self.binop(fb, "fmul", "<3 x float>", fallback,
                               self.splat3(fb, w))
        return self.binop(fb, "fadd", "<3 x float>", scaled, fb_scaled)

    def _facing(self, fb, direction, up, origin, expr):
        """Frame with local +Z along direction, +Y near up.

        Front is +Z by the part convention (chair backrest at -Z).
        x = normalize(cross(up, z)), y = cross(z, x): right-handed.
        A zero direction falls back to +Z; an up parallel to the
        direction falls back to a fixed alternate up axis chosen by
        |z.y| (Y unless z is mostly vertical, then X), so the result
        is always a proper rotation frame.
        """
        z = self._safe_normalize(
            fb, direction,
            self.build_vec3(fb, ["0.0", "0.0", "1.0"]), expr)
        zy = self.extract_n(fb, z, 1, 3)
        abs_zy = fb.fresh("abszy")
        fb.emit(f"{abs_zy} = call float @llvm.fabs.f32(float {zy})")
        mostly_vertical = self.binop(fb, "fcmp ogt", "float", abs_zy,
                                     f32_const(0.9))
        alt_up = self.build_vec3(fb, [
            self._select(fb, mostly_vertical, "float", "1.0", "0.0"),
            self._select(fb, mostly_vertical, "float", "0.0", "1.0"),
            "0.0"])
        x_fallback = self.gen_builtin(
            fb, "normalize",
            [self.gen_builtin(fb, "cross", [alt_up, z], expr)], expr)
        x = self._safe_normalize(
            fb, self.gen_builtin(fb, "cross", [up, z], expr),
            x_fallback, expr)
        y = self.gen_builtin(fb, "cross", [z, x], expr)
        return self.gen_builtin(fb, "mat4_basis", [x, y, z, origin],
                                expr)

    def gen_builtin(self, fb, name, args, expr):
        if name == "vec3":
            if len(args) == 1:
                return self.splat3(fb, args[0])
            return self.build_vec3(fb, args)
        if name == "dot":
            prod = self.binop(fb, "fmul", "<3 x float>", args[0], args[1])
            comps = [self.extract_n(fb, prod, i, 3) for i in range(3)]
            s = self.binop(fb, "fadd", "float", comps[0], comps[1])
            return self.binop(fb, "fadd", "float", s, comps[2])
        if name == "cross":
            a = [self.extract_n(fb, args[0], i, 3) for i in range(3)]
            b = [self.extract_n(fb, args[1], i, 3) for i in range(3)]
            out = []
            for i, j, k in ((1, 2, 0), (2, 0, 1), (0, 1, 2)):
                p1 = self.binop(fb, "fmul", "float", a[i], b[j])
                p2 = self.binop(fb, "fmul", "float", a[j], b[i])
                out.append(self.binop(fb, "fsub", "float", p1, p2))
            return self.build_vec3(fb, out)
        if name == "length":
            d = self.gen_builtin(fb, "dot", [args[0], args[0]], expr)
            t = fb.fresh("len")
            fb.emit(f"{t} = call float @llvm.sqrt.f32(float {d})")
            return t
        if name == "normalize":
            ln = self.gen_builtin(fb, "length", args, expr)
            return self.binop(fb, "fdiv", "<3 x float>",
                              args[0], self.splat3(fb, ln))
        if name == "mat4_identity":
            elems = [None] * 16
            for i in (0, 5, 10, 15):
                elems[i] = "1.0"
            return self.build_mat4(fb, elems)
        if name in ("mat4_translation", "mat4_scale"):
            comps = [self.extract_n(fb, args[0], i, 3) for i in range(3)]
            elems = [None] * 16
            if name == "mat4_translation":
                for i in (0, 5, 10, 15):
                    elems[i] = "1.0"
                elems[12], elems[13], elems[14] = comps
            else:
                elems[0], elems[5], elems[10] = comps
                elems[15] = "1.0"
            return self.build_mat4(fb, elems)
        if name in ("mat4_rotation_x", "mat4_rotation_y", "mat4_rotation_z"):
            s = fb.fresh("sin")
            fb.emit(f"{s} = call float @rt_sinf(float {args[0]})")
            c = fb.fresh("cos")
            fb.emit(f"{c} = call float @rt_cosf(float {args[0]})")
            ns = self._fneg(fb, "f32", s)
            elems = [None] * 16
            elems[15] = "1.0"
            if name == "mat4_rotation_x":
                elems[0] = "1.0"
                elems[5], elems[6] = c, s
                elems[9], elems[10] = ns, c
            elif name == "mat4_rotation_y":
                elems[0], elems[2] = c, ns
                elems[5] = "1.0"
                elems[8], elems[10] = s, c
            else:
                elems[0], elems[1] = c, s
                elems[4], elems[5] = ns, c
                elems[10] = "1.0"
            return self.build_mat4(fb, elems)
        if name == "mat4_basis":
            # columns are the given axes verbatim; origin is translation
            elems = []
            for axis in args[:3]:
                elems += [self.extract_n(fb, axis, i, 3) for i in range(3)]
                elems.append("0.0")
            elems += [self.extract_n(fb, args[3], i, 3) for i in range(3)]
            elems.append("1.0")
            return self.build_mat4(fb, elems)
        if name == "mat4_facing":
            zero = self.build_vec3(fb, ["0.0", "0.0", "0.0"])
            return self._facing(fb, args[0], args[1], zero, expr)
        if name == "mat4_look_at":
            direction = self.binop(fb, "fsub", "<3 x float>",
                                   args[1], args[0])
            return self._facing(fb, direction, args[2], args[0], expr)
        if name == "mat4_align":
            # M with M * local == target, i.e. target * inverse(local)
            return self.mat4_mul(fb, args[0],
                                 self.mat4_inverse(fb, args[1]))
        if name == "transform_point":
            return self.transform(fb, args[0], args[1], point=True)
        if name == "transform_dir":
            return self.transform(fb, args[0], args[1], point=False)
        if name == "translation_of":
            comps = [self.extract_n(fb, args[0], 12 + i, 16) for i in range(3)]
            return self.build_vec3(fb, comps)
        if name == "i32":
            t = fb.fresh("toi32")
            fb.emit(f"{t} = call i32 @rt_f32_to_i32(float {args[0]})")
            return t
        if name == "f32":
            t = fb.fresh("tof32")
            fb.emit(f"{t} = sitofp i32 {args[0]} to float")
            return t
        if name == "abs" and expr.args[0].ty == "i32":
            t = fb.fresh("abs")
            fb.emit(f"{t} = call i32 @llvm.abs.i32(i32 {args[0]}, "
                    f"i1 false)")
            return t
        if name in ("min", "max") and expr.args[0].ty == "i32":
            pred = "slt" if name == "min" else "sgt"
            cond = self.binop(fb, f"icmp {pred}", "i32",
                              args[0], args[1])
            return self._select(fb, cond, "i32", args[0], args[1])
        if name == "clamp" and expr.args[0].ty == "i32":
            lo = self.gen_builtin(fb, "max", [args[0], args[1]], expr)
            # gen_builtin dispatch keys off expr.args[0].ty, which
            # is still the original i32 argument -- correct here.
            cond = self.binop(fb, "icmp slt", "i32", lo, args[2])
            return self._select(fb, cond, "i32", lo, args[2])
        if name in ("sin", "cos"):
            t = fb.fresh(name)
            fb.emit(f"{t} = call float @rt_{name}f(float {args[0]})")
            return t
        if name in ("sqrt", "abs"):
            intr = {"sqrt": "llvm.sqrt", "abs": "llvm.fabs"}[name]
            t = fb.fresh(name)
            fb.emit(f"{t} = call float @{intr}.f32(float {args[0]})")
            return t
        if name in ("min", "max"):
            intr = "llvm.minnum" if name == "min" else "llvm.maxnum"
            t = fb.fresh(name)
            fb.emit(f"{t} = call float @{intr}.f32(float {args[0]}, float {args[1]})")
            return t
        if name == "clamp":
            lo = self.gen_builtin(fb, "max", [args[0], args[1]], expr)
            return self.gen_builtin(fb, "min", [lo, args[2]], expr)
        if name == "mod":
            if expr.args[0].ty == "i32":
                t = fb.fresh("irem")
                fb.emit(f"{t} = call i32 @rt_i32_rem"
                        f"(i32 {args[0]}, i32 {args[1]})")
                return t
            # frem lowers to a libm fmodf call whose rounding
            # path differs per target; rt_fmodf is exact and
            # shared (v0.83).
            t = fb.fresh("mod")
            fb.emit(f"{t} = call float @rt_fmodf"
                    f"(float {args[0]}, float {args[1]})")
            return t
        if name in ("floor", "ceil", "round"):
            t = fb.fresh(name)
            fb.emit(f"{t} = call float @llvm.{name}.f32(float {args[0]})")
            return t
        if name in ("tan", "asin", "acos"):
            t = fb.fresh(name)
            fb.emit(f"{t} = call float @rt_{name}f(float {args[0]})")
            return t
        if name in ("atan2", "pow"):
            t = fb.fresh(name)
            fb.emit(f"{t} = call float @rt_{name}f(float {args[0]}, "
                    f"float {args[1]})")
            return t
        if name in ("hash01", "noise_f32"):
            comps = [self.extract_n(fb, args[0], i, 3)
                     for i in range(3)]
            t = fb.fresh(name)
            fb.emit(f"{t} = call float @rt_{name}"
                    f"(float {comps[0]}, float {comps[1]}, "
                    f"float {comps[2]}, float {args[1]})")
            return t
        if name in ("frame_identity", "frame_translation",
                    "frame_rotation_x", "frame_rotation_y",
                    "frame_rotation_z", "frame_look_at",
                    "frame_facing", "frame_align"):
            # Same construction as the mat4 mirrors; rigidity is
            # by construction, the type tag is the checker's.
            return self.gen_builtin(
                fb, "mat4_" + name[len("frame_"):], args, expr)
        if name == "frame_of" and expr.args[0].ty == "quat":
            # Rotation frame at the origin (v1.04): the quat's
            # rotation matrix is already rigid.
            qa = self.store_floats(fb, args[0], 4, "quat_in")
            out = fb.alloca("[16 x float]", "mat_out")
            fb.emit(f"call void @rt_quat_to_mat4(ptr {qa}, "
                    f"ptr {out})")
            return self.build_mat4(
                fb, self.load_floats(fb, out, 16))
        if name == "frame_of":
            # Orthonormalize a general transform into a frame:
            # the front (+Z) column wins, +Y is re-derived, scale
            # and shear are discarded. _facing's fallbacks keep
            # degenerate axes (zero front, up parallel to front)
            # deterministic and NaN-free.
            z = self.build_vec3(
                fb, [self.extract_n(fb, args[0], 8 + i, 16)
                     for i in range(3)])
            y = self.build_vec3(
                fb, [self.extract_n(fb, args[0], 4 + i, 16)
                     for i in range(3)])
            origin = self.build_vec3(
                fb, [self.extract_n(fb, args[0], 12 + i, 16)
                     for i in range(3)])
            return self._facing(fb, z, y, origin, expr)
        if name == "mat4_of":
            if expr.args[0].ty == "quat":
                qa = self.store_floats(fb, args[0], 4, "quat_in")
                out = fb.alloca("[16 x float]", "mat_out")
                fb.emit(f"call void @rt_quat_to_mat4(ptr {qa}, "
                        f"ptr {out})")
                return self.build_mat4(
                    fb, self.load_floats(fb, out, 16))
            return args[0]
        if name == "quat_identity":
            return self.build_quat(
                fb, ["0.0", "0.0", "0.0", "1.0"])
        if name == "quat_axis_angle":
            return self.quat_call(fb, "rt_quat_axis_angle",
                                  [(args[0], 3)],
                                  float_args=[args[1]])
        if name in ("quat_of_mat4", "quat_of_frame"):
            # A frame shares the mat4 layout; the runtime
            # extraction (TRS rotation, w >= 0) serves both.
            ptr = self.store_mat4(fb, args[0])
            out = fb.alloca("[4 x float]", "quat_out")
            fb.emit(f"call void @rt_quat_of_mat4(ptr {ptr}, "
                    f"ptr {out})")
            return self.build_quat(
                fb, self.load_floats(fb, out, 4))
        if name in ("quat_inverse", "quat_normalize"):
            return self.quat_call(fb, f"rt_{name}", [(args[0], 4)])
        if name == "quat_slerp":
            return self.quat_call(fb, "rt_quat_slerp",
                                  [(args[0], 4), (args[1], 4)],
                                  float_args=[args[2]])
        if name == "quat_log":
            qa = self.store_floats(fb, args[0], 4, "quat_in")
            out = fb.alloca("[3 x float]", "vec_out")
            fb.emit(f"call void @rt_quat_log(ptr {qa}, "
                    f"ptr {out})")
            return self.build_vec3(
                fb, self.load_floats(fb, out, 3))
        if name == "quat_exp":
            return self.quat_call(fb, "rt_quat_exp",
                                  [(args[0], 3)])
        if name in ("frame_origin", "frame_axis_x",
                    "frame_axis_y", "frame_axis_z"):
            col = {"frame_axis_x": 0, "frame_axis_y": 4,
                   "frame_axis_z": 8, "frame_origin": 12}[name]
            comps = [self.extract_n(fb, args[0], col + i, 16)
                     for i in range(3)]
            return self.build_vec3(fb, comps)
        if name == "mat4_transpose":
            elems = [self.extract_n(fb, args[0], (i % 4) * 4 + i // 4, 16)
                     for i in range(16)]
            return self.build_mat4(fb, elems)
        if name == "mat4_inverse":
            return self.mat4_inverse(fb, args[0])
        if name == "lerp":
            diff = self.binop(fb, "fsub", "float", args[1], args[0])
            scaled = self.binop(fb, "fmul", "float", diff, args[2])
            return self.binop(fb, "fadd", "float", args[0], scaled)
        if name == "splats_one":
            # (position, scale, rotation mat4, opacity, color); the
            # runtime forms Sigma = L diag(scale^2) L^T from the
            # rotation's upper 3x3.
            pos = [self.extract_n(fb, args[0], i, 3) for i in range(3)]
            scale = [self.extract_n(fb, args[1], i, 3) for i in range(3)]
            ptr = self.store_mat4(fb, args[2])
            color = [self.extract_n(fb, args[4], i, 3) for i in range(3)]
            t = fb.fresh("splat")
            fb.emit(f"{t} = call ptr @rt_splats_one("
                    + ", ".join(f"float {c}" for c in pos + scale)
                    + f", ptr {ptr}, float {args[3]}, "
                    + ", ".join(f"float {c}" for c in color) + ")")
            return t
        if name in ("array_empty_f32", "array_empty_i32",
                    "array_empty_vec3", "array_empty_mat4",
                    "array_empty_quat"):
            elem_ty = name.rsplit("_", 1)[1]
            t = fb.fresh("empty")
            fb.emit(f"{t} = call ptr @rt_array_empty"
                    f"(i32 {ELEM_FLOATS[elem_ty]})")
            return t
        if name.startswith("keyframe_"):
            # keyframe_<ty>[_smooth|_catmull](times, values, t)
            # (v0.28, _catmull v0.40, quat v1.16); mode: 0 linear
            # (slerp for quat), 1 smooth, 2 catmull
            if name.endswith("_catmull"):
                mode = 2
            elif name.endswith("_smooth"):
                mode = 1
            else:
                mode = 0
            elem_ty = (name[len("keyframe_"):]
                       .removesuffix("_smooth")
                       .removesuffix("_catmull"))
            if elem_ty == "f32":
                t = fb.fresh("keyframe")
                fb.emit(f"{t} = call float @rt_keyframe_f32"
                        f"(ptr {args[0]}, ptr {args[1]}, "
                        f"float {args[2]}, i32 {mode})")
                return t
            ef = ELEM_FLOATS[elem_ty]
            buf = fb.alloca(f"[{ef} x float]", "keyframe_out")
            fb.emit(f"call void @rt_keyframe_{elem_ty}"
                    f"(ptr {args[0]}, ptr {args[1]}, "
                    f"float {args[2]}, i32 {mode}, ptr {buf})")
            return self.load_elem(fb, elem_ty, buf)
        if name in ("geometry_extrude_profile",
                    "geometry_lathe_profile"):
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_{name}(ptr {args[0]}, "
                    f"float {args[1]})")
            return t
        if name in ("geometry_sweep_tube",
                    "geometry_lathe_shell"):
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_{name}"
                    f"(ptr {args[0]}, float {args[1]}, "
                    f"float {args[2]})")
            return t
        if name == "geometry_grid":
            # (positions vec3[], cols i32, rows i32) (v0.44)
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_geometry_grid"
                    f"(ptr {args[0]}, i32 {args[1]}, i32 {args[2]})")
            return t
        if name == "vec3_array_separate":
            # (positions vec3[], cols i32, rows i32, min_dist f32)
            # -> corrections vec3[] (v0.54)
            t = fb.fresh("separate")
            fb.emit(f"{t} = call ptr @rt_vec3_array_separate"
                    f"(ptr {args[0]}, i32 {args[1]}, "
                    f"i32 {args[2]}, float {args[3]})")
            return t
        if name == "vec3_array_separate_surface":
            # (positions vec3[], cols i32, rows i32, min_dist f32)
            # -> corrections vec3[] (v0.92)
            t = fb.fresh("sepsurf")
            fb.emit(f"{t} = call ptr "
                    f"@rt_vec3_array_separate_surface"
                    f"(ptr {args[0]}, i32 {args[1]}, "
                    f"i32 {args[2]}, float {args[3]})")
            return t
        if name == "vec3_array_min_separation":
            # (positions vec3[], cols i32, rows i32, cap f32)
            # -> capped minimum non-neighbor distance (v0.54)
            t = fb.fresh("minsep")
            fb.emit(f"{t} = call float "
                    f"@rt_vec3_array_min_separation"
                    f"(ptr {args[0]}, i32 {args[1]}, "
                    f"i32 {args[2]}, float {args[3]})")
            return t
        if name == "vec3_array_self_friction":
            # (positions vec3[], prev vec3[], cols i32, rows i32,
            # contact_dist f32, coeff f32) -> prev corrections
            # vec3[] (v0.81)
            t = fb.fresh("selffric")
            fb.emit(f"{t} = call ptr @rt_vec3_array_self_friction"
                    f"(ptr {args[0]}, ptr {args[1]}, "
                    f"i32 {args[2]}, i32 {args[3]}, "
                    f"float {args[4]}, float {args[5]})")
            return t
        if name == "geometry_skin":
            # (geometry, weights f32[], bones mat4[]) (v0.31)
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_geometry_skin"
                    f"(ptr {args[0]}, ptr {args[1]}, ptr {args[2]})")
            return t
        if name == "geometry_skin_weights":
            # (geometry, anchors vec3[], radius) -> f32[] (v0.31)
            t = fb.fresh("weights")
            fb.emit(f"{t} = call ptr @rt_geometry_skin_weights"
                    f"(ptr {args[0]}, ptr {args[1]}, "
                    f"float {args[2]})")
            return t
        if name in ("instances_material", "instances_color",
                    "instances_emissive", "geometry_material",
                    "geometry_color", "geometry_emissive"):
            # (value, color[, opacity, roughness[, emissive]])
            # -> same type (instances v0.37, geometry v0.38,
            # emissive v0.57); the partial setters take
            # (value, vec3) and the full setters without an
            # emissive argument pass zeros
            comps = [self.extract_n(fb, args[1], i, 3)
                     for i in range(3)]
            t = fb.fresh("material")
            call = (f"{t} = call ptr @rt_{name}(ptr {args[0]}, "
                    + ", ".join(f"float {c}" for c in comps))
            if name in ("instances_material", "geometry_material"):
                call += f", float {args[2]}, float {args[3]}"
                if len(args) == 5:
                    ecomps = [self.extract_n(fb, args[4], i, 3)
                              for i in range(3)]
                    call += ", " + ", ".join(
                        f"float {c}" for c in ecomps)
                else:
                    call += ", float 0.0, float 0.0, float 0.0"
            fb.emit(call + ")")
            return t
        if name == "instances_to_geometry":
            # (instances) -> geometry (v0.59): bake unit boxes;
            # (instances, prototypes) -> geometry (v0.94): bound
            # shapes bake their prototype geometry instead
            t = fb.fresh("geom")
            if len(args) == 2:
                fb.emit(f"{t} = call ptr "
                        f"@rt_instances_to_geometry_bound"
                        f"(ptr {args[0]}, ptr {args[1]})")
            else:
                fb.emit(f"{t} = call ptr @rt_instances_to_geometry"
                        f"(ptr {args[0]})")
            return t
        if name in ("instances_empty", "splats_empty", "geometry_empty",
                    "field_empty", "prototypes_empty"):
            t = fb.fresh("empty")
            fb.emit(f"{t} = call ptr @rt_{name}()")
            return t
        if name in ("instances_merge", "splats_merge", "geometry_merge",
                    "field_merge", "field_union", "field_intersect",
                    "field_subtract"):
            t = fb.fresh("merged")
            fb.emit(f"{t} = call ptr @rt_{name}(ptr {args[0]}, "
                    f"ptr {args[1]})")
            return t
        if name in ("instances_transform", "splats_transform",
                    "geometry_transform", "field_transform"):
            ptr = self.store_mat4(fb, args[0])
            t = fb.fresh("xformed")
            fb.emit(f"{t} = call ptr @rt_{name}(ptr {ptr}, "
                    f"ptr {args[1]})")
            return t
        if name in ("instances_count", "splats_count",
                    "instances_material_count",
                    "instances_unmaterialed_count",
                    "instances_pathed_count",
                    "instances_unpathed_count",
                    "instances_emissive_count",
                    "instances_transparent_count",
                    "instances_max_emissive",
                    "instances_min_opacity",
                    "geometry_vertex_count", "geometry_face_count",
                    "geometry_material_face_count",
                    "geometry_unmaterialed_face_count",
                    "geometry_emissive_face_count",
                    "geometry_transparent_face_count",
                    "geometry_max_emissive",
                    "geometry_min_opacity",
                    "geometry_pathed_face_count",
                    "geometry_unpathed_face_count",
                    "geometry_component_count",
                    "geometry_open_component_count",
                    "geometry_open_edge_count",
                    "geometry_nonmanifold_edge_count",
                    "geometry_volume",
                    "prototypes_count"):
            t = fb.fresh("count")
            fb.emit(f"{t} = call float @rt_{name}(ptr {args[0]})")
            return t
        if name in ("instances_bounds_min", "instances_bounds_max",
                    "splats_bounds_min", "splats_bounds_max",
                    "geometry_bounds_min", "geometry_bounds_max",
                    "geometry_open_bounds_min",
                    "geometry_open_bounds_max"):
            # one runtime call fills both corners; take the one asked for
            min_slot = fb.alloca("[3 x float]", "bounds_min")
            max_slot = fb.alloca("[3 x float]", "bounds_max")
            rt = ("rt_instances_bounds" if name.startswith("instances")
                  else "rt_splats_bounds" if name.startswith("splats")
                  else "rt_geometry_open_bounds"
                  if name.startswith("geometry_open")
                  else "rt_geometry_bounds")
            fb.emit(f"call void @{rt}(ptr {args[0]}, "
                    f"ptr {min_slot}, ptr {max_slot})")
            slot = min_slot if name.endswith("_min") else max_slot
            comps = []
            for i in range(3):
                p = fb.fresh("p")
                fb.emit(f"{p} = getelementptr [3 x float], ptr {slot}, "
                        f"i64 0, i64 {i}")
                v = fb.fresh("bound")
                fb.emit(f"{v} = load float, ptr {p}")
                comps.append(v)
            return self.build_vec3(fb, comps)
        if name in ("instances_overlap", "instances_penetration",
                    "instances_overlap_depth"):
            # one runtime call returns the deepest pair's penetration
            # and fills its per-axis depths; take what was asked for
            depth_slot = fb.alloca("[3 x float]", "overlap_depth")
            pen = fb.fresh("penetration")
            fb.emit(f"{pen} = call float @rt_instances_overlap("
                    f"ptr {args[0]}, ptr {args[1]}, "
                    f"ptr {depth_slot})")
            if name == "instances_penetration":
                return pen
            if name == "instances_overlap":
                b = fb.fresh("overlap")
                fb.emit(f"{b} = fcmp ogt float {pen}, 0.0")
                return b
            comps = []
            for i in range(3):
                p = fb.fresh("p")
                fb.emit(f"{p} = getelementptr [3 x float], "
                        f"ptr {depth_slot}, i64 0, i64 {i}")
                v = fb.fresh("depth")
                fb.emit(f"{v} = load float, ptr {p}")
                comps.append(v)
            return self.build_vec3(fb, comps)
        if name in ("geometry_penetration",
                    "geometry_instances_penetration",
                    "geometry_distance"):
            t = fb.fresh("penetration")
            fb.emit(f"{t} = call float @rt_{name}(ptr {args[0]}, "
                    f"ptr {args[1]})")
            return t
        if name == "geometry_intersects":
            t = fb.fresh("intersects")
            fb.emit(f"{t} = call i32 @rt_geometry_intersects"
                    f"(ptr {args[0]}, ptr {args[1]})")
            b = fb.fresh("boolv")
            fb.emit(f"{b} = icmp ne i32 {t}, 0")
            return b
        if "_raycast_" in name:
            # one runtime call fills distance / normal / path;
            # take the one asked for (v1.24, bounds pattern)
            dist_slot = fb.alloca("float", "ray_dist")
            normal_slot = fb.alloca("[3 x float]", "ray_normal")
            path_slot = fb.alloca("ptr", "ray_path")
            comps = []
            for arg in args[1:]:
                comps += [self.extract_n(fb, arg, i, 3)
                          for i in range(3)]
            rt = ("rt_geometry_raycast"
                  if name.startswith("geometry")
                  else "rt_instances_raycast")
            fb.emit(f"call void @{rt}(ptr {args[0]}, "
                    + ", ".join(f"float {c}" for c in comps)
                    + f", ptr {dist_slot}, ptr {normal_slot}, "
                    f"ptr {path_slot})")
            if name.endswith("_distance"):
                t = fb.fresh("raydist")
                fb.emit(f"{t} = load float, ptr {dist_slot}")
                return t
            if name.endswith("_path"):
                t = fb.fresh("raypath")
                fb.emit(f"{t} = load ptr, ptr {path_slot}")
                return t
            vals = []
            for i in range(3):
                p = fb.fresh("p")
                fb.emit(f"{p} = getelementptr [3 x float], "
                        f"ptr {normal_slot}, i64 0, i64 {i}")
                v = fb.fresh("raynormal")
                fb.emit(f"{v} = load float, ptr {p}")
                vals.append(v)
            return self.build_vec3(fb, vals)
        if name == "geometry_weld":
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_geometry_weld(ptr {args[0]}, "
                    f"float {args[1]})")
            return t
        if name in ("geometry_uv_planar",
                    "geometry_uv_cylindrical",
                    "geometry_uv_box"):
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_{name}(ptr {args[0]}, "
                    f"float {args[1]})")
            return t
        if name == "geometry_uv_spherical":
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_geometry_uv_spherical"
                    f"(ptr {args[0]})")
            return t
        if name == "geometry_uv_transform":
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_geometry_uv_transform"
                    f"(ptr {args[0]}, "
                    + ", ".join(f"float {a}" for a in args[1:])
                    + ")")
            return t
        if name == "geometry_has_uv":
            t = fb.fresh("hasuv")
            fb.emit(f"{t} = call i32 @rt_geometry_has_uv"
                    f"(ptr {args[0]})")
            b = fb.fresh("boolv")
            fb.emit(f"{b} = icmp ne i32 {t}, 0")
            return b
        if name == "geometry_closed":
            t = fb.fresh("closed")
            fb.emit(f"{t} = call i32 @rt_geometry_closed(ptr {args[0]})")
            b = fb.fresh("boolv")
            fb.emit(f"{b} = icmp ne i32 {t}, 0")
            return b
        if name == "geometry_box":
            comps = [self.extract_n(fb, args[0], i, 3) for i in range(3)]
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_geometry_box("
                    + ", ".join(f"float {c}" for c in comps) + ")")
            return t
        if name == "geometry_rounded_box":
            comps = [self.extract_n(fb, args[0], i, 3) for i in range(3)]
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_geometry_rounded_box("
                    + ", ".join(f"float {c}" for c in comps)
                    + f", float {args[1]}, float {args[2]})")
            return t
        if name in ("geometry_sphere", "geometry_cylinder",
                    "geometry_lathe_band", "geometry_disc",
                    "geometry_torus", "geometry_helix_tube",
                    "geometry_extrude_polygon",
                    "geometry_extrude_star"):
            # all-float generation operations; segment counts are
            # rounded/clamped by the runtime
            t = fb.fresh("geom")
            fb.emit(f"{t} = call ptr @rt_{name}("
                    + ", ".join(f"float {a}" for a in args) + ")")
            return t
        if name in ("field_sphere", "field_torus", "field_cylinder",
                    "field_mandelbulb"):
            # all-float SDF primitives
            t = fb.fresh("field")
            fb.emit(f"{t} = call ptr @rt_{name}("
                    + ", ".join(f"float {a}" for a in args) + ")")
            return t
        if name in ("field_smooth_union", "field_smooth_subtract",
                    "field_smooth_intersect", "field_offset",
                    "field_twist", "field_bend"):
            t = fb.fresh("field")
            fb.emit(f"{t} = call ptr @rt_{name}(ptr {args[0]}, "
                    + (f"ptr {args[1]}, " if len(args) == 3 else "")
                    + f"float {args[-1]})")
            return t
        if name == "field_gradient":
            # analytic gradient (v1.05): runtime fills a vec3 slot,
            # like the bounds queries
            slot = fb.alloca("[3 x float]", "gradient")
            comps = [self.extract_n(fb, args[1], i, 3)
                     for i in range(3)]
            fb.emit(f"call void @rt_field_gradient(ptr {args[0]}, "
                    + ", ".join(f"float {c}" for c in comps)
                    + f", ptr {slot})")
            vals = []
            for i in range(3):
                ptr = fb.fresh("p")
                fb.emit(f"{ptr} = getelementptr [3 x float], "
                        f"ptr {slot}, i64 0, i64 {i}")
                v = fb.fresh("grad")
                fb.emit(f"{v} = load float, ptr {ptr}")
                vals.append(v)
            return self.build_vec3(fb, vals)
        if name == "geometry_open_axis_mask":
            flat = [f"ptr {args[0]}"]
            for arg in args[1:]:
                flat += [f"float {self.extract_n(fb, arg, i, 3)}"
                         for i in range(3)]
            t = fb.fresh("mask")
            fb.emit(f"{t} = call float "
                    f"@rt_geometry_open_axis_mask("
                    + ", ".join(flat) + ")")
            return t
        if name in ("field_box", "field_repeat", "field_plane",
                    "field_capsule", "field_eval", "field_mirror",
                    "field_to_geometry", "field_to_geometry_adaptive",
                    "field_to_geometry_face_estimate",
                    "field_to_geometry_adaptive_face_estimate",
                    "field_to_splats"):
            # vec3 arguments are passed component-wise, like
            # geometry_box / splats_one
            flat = []
            for arg, ty in zip(args, [a.ty for a in expr.args]):
                if ty == "vec3":
                    flat += [f"float {self.extract_n(fb, arg, i, 3)}"
                             for i in range(3)]
                elif ty == "field":
                    flat.append(f"ptr {arg}")
                else:
                    flat.append(f"float {arg}")
            t = fb.fresh("field")
            ret = ("float" if name == "field_eval"
                   or name.endswith("_face_estimate") else "ptr")
            fb.emit(f"{t} = call {ret} @rt_{name}("
                    + ", ".join(flat) + ")")
            return t
        raise AssertionError(f"unknown builtin {name}")
