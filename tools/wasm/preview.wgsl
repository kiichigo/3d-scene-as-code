struct Uniforms {
  mvp: mat4x4<f32>,
  light_dir: vec4<f32>,
}
@group(0) @binding(0) var<uniform> u: Uniforms;

struct VsIn {
  @location(0) pos: vec3<f32>,
  @location(1) normal: vec3<f32>,
  @location(2) color: vec4<f32>,
  @location(3) emissive: vec3<f32>,
  @location(4) shader_id: f32,
}
struct VsOut {
  @builtin(position) clip: vec4<f32>,
  @location(0) normal: vec3<f32>,
  @location(1) color: vec4<f32>,
  @location(2) emissive: vec3<f32>,
  @location(3) world_pos: vec3<f32>,
  @location(5) @interpolate(flat) part_id: u32,
  @location(4) shader_id: f32,
}

@vertex
fn vs_main(in: VsIn) -> VsOut {
  var out: VsOut;
  out.clip = u.mvp * vec4<f32>(in.pos, 1.0);
  out.normal = in.normal;
  out.color = in.color;
  out.emissive = in.emissive;
  out.world_pos = in.pos;
  out.shader_id = in.shader_id;
  out.part_id = u32(in.color.a); // Native opaque pass packs path index in alpha.
  return out;
}

__MATERIAL_SHADER_WGSL__

fn linear_to_srgb(c: vec3<f32>) -> vec3<f32> {
  let lo = c * 12.92;
  let hi = 1.055 * pow(max(c, vec3<f32>(0.0)),
                       vec3<f32>(1.0 / 2.4)) - 0.055;
  return select(hi, lo, c <= vec3<f32>(0.0031308));
}

fn preview_color(in: VsOut, front: bool) -> vec4<f32> {
  var n = normalize(in.normal);
  if (!front) { n = -n; }
  let shade = 0.45 + 0.55 * max(dot(n, u.light_dir.xyz), 0.0);
  var base = in.color.rgb;
  if (in.shader_id > 0.5) {
    base = ms_material_color(i32(in.shader_id + 0.5),
                             in.world_pos);
  }
  let col = base * shade + in.emissive;
  return vec4<f32>(
    clamp(linear_to_srgb(col), vec3<f32>(0.0), vec3<f32>(1.0)),
    in.color.a);
}

@fragment
fn fs_main(in: VsOut, @builtin(front_facing) front: bool)
    -> @location(0) vec4<f32> {
  return preview_color(in, front);
}
