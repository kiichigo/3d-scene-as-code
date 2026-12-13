/* Runtime for the llvm-dcc prototype.
 *
 * The generated scene_eval() calls these functions. Output format is
 * line-oriented and machine-readable so tests (and an LLM) can verify
 * numeric results:
 *   instance [name] <16 floats, column-major>
 *   material <r g b> <opacity> <roughness> [<er eg eb>]
 *     (v0.37; only after an instance line whose element carries
 *     an explicit material -- see below. A separate line, not a
 *     suffix on the instance line, so parsers that only know
 *     instance lines keep working unchanged and simply see the
 *     old shape-name coloring. The emissive triplet (v0.57) is
 *     appended only when some component is nonzero, so
 *     non-emissive output is byte-identical and parsers reading
 *     the first five values keep working.)
 *   output f32 <v> | output i32 <v> | output bool <0|1>
 *   output vec3 <x y z>
 *   output mat4 <16 floats>
 *   assert ok ["label" | line=<n>]
 *   assert FAIL ["label" | line=<n>] [: <lhs> <op> <rhs> is false]
 *   require FAIL <compound> ["label" | line=<n>]
 *     [: <lhs> <op> <rhs> is false]   (v0.43; compound precondition
 *     violated -- silent while it holds, one line per require site
 *     per run no matter how often the compound is called)
 *   note [target/path] <key> "<text>"   (v0.39; semantic annotation,
 *     unverifiable intent in machine-readable form; text is
 *     double-quoted with backslash escapes. --summary repeats the
 *     notes deduplicated as "summary note ..." lines)
 * Exit code is nonzero if any assert or require failed.
 *
 * Instances values (v0.2): immutable lists of (shape name, mat4) passed
 * by value through compounds. Merge/transform allocate new lists in
 * the arena (generation-managed since v0.45; see the arena section).
 *
 * Time (v0.6): scene_eval(t) takes the evaluation time as an explicit
 * input. main() parses:
 *   (no args)                  evaluate once at t = 0
 *   --time <t>                 evaluate once at t
 *   --frames <n> --dt <dt>     evaluate n frames starting at --time
 *                              (default 0), printing "frame <i> t=<t>"
 *                              before each frame's output
 * Static scenes ignore t. Assert failures accumulate across frames.
 *
 * Values-only evaluation (v1.25): --values-only suppresses the
 * shape emission lines (instance / material / splat / geometry /
 * instanced blocks) and keeps output / assert / require / note /
 * summary lines, so a host that evaluates many candidates (the
 * numeric search in tools/search.py) pays for the numbers it
 * reads, not for printing geometry it discards. Emission records
 * for --summary are still kept, so summary counts are unchanged.
 * Named output (v1.25): output "name" expr; prints
 * "output <name> <kind> ..." so values are read by name, not by
 * position; unnamed output keeps the old line form.
 * Batch evaluation (v1.34): --batch reads one parameter-
 * assignment line per evaluation from stdin and answers with
 * the evaluation's output plus a "batch-end <rc>" line, so a
 * host evaluating many candidates (the numeric search) pays
 * process startup once, not per candidate. See run_batch.
 *
 * Scene parameters (v0.64): declared typed host inputs beyond time
 * (scene(t: f32, seat_w: f32 = 0.45 in [0.25, 0.8], ...)), read at
 * scene entry via rt_param_*; --param name=value overrides the
 * declared default, --list-params prints the metadata (one
 * "param <name> <type> default <v> [range <lo> <hi>]" line each)
 * and exits. See the scene-parameter section before main, which
 * also carries the dcc_param_* / dcc_set_param / dcc_eval host
 * export surface for Wasm / plugin hosts.
 *
 * Queries (v0.7): filter / count-by-shape / axis-aligned bounds over
 * instances values, so a scene can verify itself from the generated
 * geometry (e.g. top tread height from bounds) instead of trusting
 * compound output ports. Bounds cover the unit box (-0.5..0.5 per
 * axis) transformed by each instance matrix, all 8 corners. The empty
 * set has bounds_min = +inf, bounds_max = -inf (the fold identity;
 * an assert against it fails loudly with the value shown).
 *
 * Splats (v0.10): procedural 3D Gaussians as a value type, parallel to
 * instances. A splat is (position, covariance, opacity, color); the
 * covariance (symmetric 3x3, stored xx xy xz yy yz zz) is the internal
 * and output representation because it transforms exactly under any
 * affine map (Sigma' = A Sigma A^T), including shear and non-uniform
 * scale. Scale/rotation (quaternion) are derived views, computed by
 * the PLY exporter. Emitted line:
 *   splat <px py pz> <cxx cxy cxz cyy cyz czz> <opacity> <r g b>
 * Opacity is linear 0..1 and color linear RGB 0..1 here; the 3DGS
 * storage conventions (logit opacity, log scale, SH DC color) are
 * applied only by tools/export_ply.py. Bounds cover position +- 3
 * sigma per axis (sqrt of the covariance diagonal).
 *
 * Geometry (v0.12): indexed triangle meshes as a value type,
 * parallel to instances/splats. Generation operations (primitives,
 * lathe bands, sweeps, extrusions) compose as values; normals are
 * derived by preview/exporters, not stored. Emitted as a
 * "geometry <name> <vcount> <fcount>" header followed by vertex and
 * face lines. See the geometry section below for the full design.
 *
 * Field (v0.13): signed distance fields as a value type -- an
 * immutable expression tree (primitives, CSG, smooth blends,
 * domain repetition, transforms) evaluated point -> distance.
 * field_to_geometry extracts a mesh via marching tetrahedra.
 * See the field section below for the full design.
 *
 * Provenance paths (v0.20): an instances element carries a shape name
 * (its kind, e.g. "leg") plus an optional provenance path assigned
 * explicitly by the author with instances_prefix (e.g. "room/chair1").
 * The emitted instance name is the path and shape joined by '/'
 * ("room/chair1/leg"); elements without a path emit the bare shape
 * name exactly as before, so existing output is unchanged. Shape
 * queries (filter/without/count_shape/rename) match the kind wherever
 * it occurs; path queries (filter_path/without_path/count_path) match
 * a segment-boundary prefix of the full name, anchored at the root of
 * the provenance. --summary counts by shape kind (last segment).
 *
 * Arrays (v0.27): immutable lists of f32 / vec3 / mat4 values
 * (quat elements since v1.16, for key poses), packed as floats
 * (1 / 3 / 16 / 4 per element). Literals copy their
 * elements in, a[i] copies one element out, + concatenates, and
 * collect over a scalar/vector/matrix/quat body appends. The index is
 * f32 like every count: it is rounded to the nearest integer and
 * must lie in [0, length) -- out of range is a runtime error
 * (message on stderr, nonzero exit), never a silent clamp, so a
 * wrong index cannot quietly produce a plausible scene.
 *
 * Keyframe curves (v0.28): keyframe_f32/vec3/mat4 interpolate a
 * values array over a non-decreasing times array at time t
 * (linear, smoothstep-eased for the _smooth variants, or
 * Catmull-Rom tangent interpolation for the _catmull variants,
 * v0.40); mat4 keys decompose to translation/rotation/scale with
 * quaternion slerp (the same rt_quat_slerp the quat type
 * exposes since v1.04). keyframe_quat (v1.16) interpolates quat[]
 * key poses directly: shortest-arc slerp per segment, the
 * _smooth variant eases the segment parameter (zero angular
 * velocity at keys), and _catmull is the spherical-Bezier analog
 * with log-map angular-velocity tangents -- the same rotation
 * construction as keyframe_mat4_catmull, without the TRS
 * decomposition. Out-of-range times
 * clamp to the end values; invalid key data is a runtime error.
 *
 * Material attributes (v0.37): an instances element may carry an
 * explicit material -- linear RGB color, opacity, roughness, all
 * clamped to [0, 1] when set, plus emissive linear RGB (v0.57;
 * components clamped to [0, 100] so intensity above 1 is
 * expressible) -- assigned at creation (instances_one_material)
 * or to a whole set (instances_material / instances_color /
 * instances_emissive). Elements without one keep the old behavior:
 * views color them by shape name (palette / hashed hue) and no
 * material line is emitted, so existing output is byte-identical.
 * The material rides along through merge / transform / collect /
 * filter / without / rename / prefix like the shape name and path
 * do. instances_material replaces the whole material (emissive
 * included; the form without an emissive argument sets it to
 * zero), while instances_color / instances_emissive are partial
 * setters preserving the rest (defaults when previously unset:
 * color black for the emissive form -- a pure emitter -- opacity
 * 1, roughness 0.6). Shape name remains the kind/identity;
 * material is appearance only and plays no part in selection
 * queries. Emissive is self-illumination only: views add it to
 * the shaded color; it casts no light on neighbors (no indirect
 * light, as before) and does not change shadow behavior (an
 * opaque emissive part still casts, a transparent one still does
 * not).
 *
 * Geometry materials (v0.38): a geometry value carries a material
 * table plus one material slot per face (index into the table, or
 * -1 for none), the mesh analogue of the per-element instances
 * material. geometry_material / geometry_color assign to every
 * face; merging meshes with different materials keeps both (the
 * tables concatenate with exact duplicates deduplicated, face
 * slots are remapped), so no material is silently dropped or
 * wins over another. Faces without a material keep geometry-name
 * coloring in the views. Emitted form, only when the table is
 * non-empty (existing output is byte-identical otherwise):
 *   geometry <name> <vcount> <fcount>
 *   geometry_material <r g b> <opacity> <roughness> [<er eg eb>]
 *                               (per table entry; emissive triplet
 *                                only when nonzero, v0.57)
 *   vertex ...
 *   face <a> <b> <c> <material index or -1>
 * The distinct geometry_material keyword (not "material") keeps
 * instance-material parsers from attaching it to the previous
 * instance line.
 *
 * --summary (v0.7): after each frame, print a compact outliner view of
 * the emitted instances instead of relying on the full instance list:
 *   summary instances <n>
 *   summary shape <name> <count>     (first-appearance order)
 *   summary bounds_min <x y z>
 *   summary bounds_max <x y z>
 * plus geometry/splat totals and bounds when present, the
 * face-budget breakdown (v0.78: per-geometry and per-path
 * face counts, instance_faces = 12 per box, total_faces),
 * and deduplicated notes.
 */
#include <limits.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

/* ---- self-contained libm (v0.83) ----
 * The scene language's transcendental builtins (sin/cos/tan/
 * asin/acos/atan2/pow) and every runtime-internal use of them go
 * through the rt_*f functions below, on BOTH the native and the
 * Wasm target. Until v0.82 native used glibc libm (via LLVM
 * intrinsics / -lm) while the Wasm shim carried its own
 * double-compute implementations, and the outputs differed in
 * the last printed digit on trig scenes: glibc sinf/cosf are
 * off by 1 ulp on ~1% of inputs (measured against true values
 * in v0.63), the shim was correctly rounded. One implementation
 * in the runtime makes native and Wasm byte-identical by
 * construction; the shim no longer carries a libm at all.
 *
 * Method: compute in double, round to float. The double result
 * is accurate to a few double ulps, so the float result is the
 * correctly rounded one except for rare double-rounding border
 * cases. Argument reduction for sin/cos/tan uses pi/2 in three
 * parts (~159 bits) with a Dekker two-product for k*(pi/2)_hi,
 * so the reduced argument stays accurate for |x| up to ~1e16
 * (k an exact integer in double). Beyond that a deterministic
 * coarse reduction keeps the result bounded and identical on
 * both targets, but no longer accurate -- angles that large do
 * not occur from parameters/time in practice, and exact
 * Payne-Hanek reduction is out of scope (DESIGN v0.83).
 *
 * Exact operations (sqrt/fabs/floor/ceil/round/min/max) stay on
 * hardware instructions / libm names: IEEE defines their results
 * exactly, so there is no implementation variance to remove.
 * fmod is exact too but its libm lowering differs per target
 * (frem -> rt_fmodf call), so rt_fmodf below computes it exactly
 * with integer arithmetic and both targets use it. */

static const double RT_PI = 3.141592653589793;
static const double RT_PI_LO = 1.2246467991473532e-16;
static const double RT_PIO2_HI = 1.5707963267948966;
static const double RT_PIO2_LO = 6.123233995736766e-17;
static const double RT_PIO2_LO2 = -1.4973849048591698e-33;
static const double RT_TWO_OVER_PI = 0.6366197723675814;
static const double RT_LN2_HI = 0.6931471805599453;
static const double RT_LN2_LO = 2.3190468138462996e-17;
static const double RT_INV_LN2 = 1.4426950408889634;

static double rt_dabs(double x) { return x < 0 ? -x : x; }
static int rt_disnan(double x) { return x != x; }
static int rt_disinf(double x) {
    uint64_t b;
    memcpy(&b, &x, 8);
    return (b & 0x7fffffffffffffffull) == 0x7ff0000000000000ull;
}
static double rt_dtrunc(double x) {
    if (rt_disnan(x) || rt_disinf(x) || x == 0) return x;
    double ax = rt_dabs(x);
    if (ax >= 4503599627370496.0) return x; /* already integral */
    unsigned long long i = (unsigned long long)ax;
    double r = (double)i;
    return x < 0 ? -r : r;
}
static long long rt_llround(double x) {
    double t = rt_dtrunc(x);
    double frac = rt_dabs(x - t);
    if (frac >= 0.5) t += x < 0 ? -1.0 : 1.0;
    return (long long)t;
}
/* Dekker two-product: *p + *e == a * b exactly (no FMA needed,
 * so native and Wasm agree bit for bit). */
static void rt_two_prod(double a, double b, double *p, double *e) {
    *p = a * b;
    const double split = 134217729.0; /* 2^27 + 1 */
    double ca = split * a;
    double a_hi = ca - (ca - a);
    double a_lo = a - a_hi;
    double cb = split * b;
    double b_hi = cb - (cb - b);
    double b_lo = b - b_hi;
    *e = ((a_hi * b_hi - *p) + a_hi * b_lo + a_lo * b_hi)
         + a_lo * b_lo;
}

/* reduce x modulo pi/2: returns quadrant, *r in [-pi/4, pi/4] */
static int rt_reduce_pio2(double x, double *r) {
    /* Coarse deterministic pre-reduction for |x| so large that
     * k = round(x * 2/pi) is no longer an exact integer in
     * double. Each pass shrinks |x| by roughly 2^53; the result
     * is bounded and target-identical but not accurate. */
    for (int i = 0; i < 4 && rt_dabs(x) > 1.0e16; i++) {
        double q = rt_dtrunc(x * (0.5 * RT_TWO_OVER_PI));
        double p, e;
        rt_two_prod(q, 2.0 * RT_PIO2_HI, &p, &e);
        x = (x - p) - e - q * (2.0 * RT_PIO2_LO);
    }
    double kd = x * RT_TWO_OVER_PI;
    long long k = rt_llround(kd);
    double dk = (double)k;
    double p, e;
    rt_two_prod(dk, RT_PIO2_HI, &p, &e);
    double rem = x - p; /* exact: p is within 1 of x (Sterbenz) */
    rem -= e;
    rem -= dk * RT_PIO2_LO;
    rem -= dk * RT_PIO2_LO2;
    *r = rem;
    return (int)(k & 3);
}

static double rt_sin_poly(double x) {
    double x2 = x * x;
    double s = x;
    double term = x;
    for (int i = 1; i <= 10; i++) {
        term *= -x2 / ((2 * i) * (2 * i + 1));
        s += term;
    }
    return s;
}
static double rt_cos_poly(double x) {
    double x2 = x * x;
    double s = 1.0;
    double term = 1.0;
    for (int i = 1; i <= 10; i++) {
        term *= -x2 / ((2 * i - 1) * (2 * i));
        s += term;
    }
    return s;
}

static double rt_dsin(double x) {
    if (rt_disnan(x) || rt_disinf(x)) return NAN;
    double r;
    int q = rt_reduce_pio2(x, &r);
    switch (q) {
    case 0: return rt_sin_poly(r);
    case 1: return rt_cos_poly(r);
    case 2: return -rt_sin_poly(r);
    default: return -rt_cos_poly(r);
    }
}
static double rt_dcos(double x) {
    if (rt_disnan(x) || rt_disinf(x)) return NAN;
    double r;
    int q = rt_reduce_pio2(x, &r);
    switch (q) {
    case 0: return rt_cos_poly(r);
    case 1: return -rt_sin_poly(r);
    case 2: return -rt_cos_poly(r);
    default: return rt_sin_poly(r);
    }
}
float rt_sinf(float x) { return (float)rt_dsin((double)x); }
float rt_cosf(float x) { return (float)rt_dcos((double)x); }
float rt_tanf(float x) {
    if (isnan(x) || isinf(x)) return NAN;
    double r;
    int q = rt_reduce_pio2((double)x, &r);
    double s = rt_sin_poly(r), c = rt_cos_poly(r);
    double t = (q & 1) ? -c / s : s / c;
    return (float)t;
}

static double rt_atan_poly(double x) {
    /* |x| <= tan(pi/12) ~ 0.268 after reductions below */
    double x2 = x * x;
    double s = x;
    double term = x;
    for (int i = 1; i <= 14; i++) {
        term *= -x2;
        s += term / (2 * i + 1);
    }
    return s;
}
static double rt_datan(double x) {
    if (rt_disnan(x)) return NAN;
    int neg = x < 0;
    x = rt_dabs(x);
    double add = 0.0;
    int invert = 0;
    if (x > 1.0) {
        x = 1.0 / x;
        invert = 1;
    }
    /* atan(x) = pi/6 + atan((x - tan(pi/6)) / (1 + x tan(pi/6))) */
    const double TAN_PI_6 = 0.5773502691896258;
    if (x > 0.2679491924311227) { /* tan(pi/12) */
        x = (x - TAN_PI_6) / (1.0 + x * TAN_PI_6);
        add = RT_PI / 6.0;
    }
    double r = add + rt_atan_poly(x);
    if (invert) r = (RT_PI / 2.0 + RT_PIO2_LO) - r;
    return neg ? -r : r;
}
static double rt_datan2(double y, double x) {
    if (rt_disnan(y) || rt_disnan(x)) return NAN;
    if (x > 0) return rt_datan(y / x);
    if (x < 0) {
        double r = rt_datan(y / x);
        return y >= 0 ? r + RT_PI + RT_PI_LO : r - RT_PI - RT_PI_LO;
    }
    if (y > 0) return RT_PI / 2.0;
    if (y < 0) return -RT_PI / 2.0;
    /* atan2(+-0, +-0): sign follows y, quadrant follows x sign */
    if (__builtin_signbit(x)) return y < 0 || __builtin_signbit(y) ? -RT_PI : RT_PI;
    return y;
}
float rt_atan2f(float y, float x) {
    return (float)rt_datan2((double)y, (double)x);
}
float rt_asinf(float x) {
    if (isnan(x) || x > 1.0f || x < -1.0f) return NAN;
    double xd = x;
    return (float)rt_datan2(xd, __builtin_sqrt(1.0 - xd * xd));
}
float rt_acosf(float x) {
    if (isnan(x) || x > 1.0f || x < -1.0f) return NAN;
    double xd = x;
    return (float)rt_datan2(__builtin_sqrt(1.0 - xd * xd), xd);
}

static double rt_dlog(double x) {
    if (rt_disnan(x) || x < 0) return NAN;
    if (x == 0) return -INFINITY;
    if (rt_disinf(x)) return INFINITY;
    uint64_t bits;
    memcpy(&bits, &x, 8);
    int e = (int)((bits >> 52) & 0x7ff) - 1023;
    if (e == -1023) { /* subnormal double: scale up first */
        x *= 18446744073709551616.0; /* 2^64 */
        memcpy(&bits, &x, 8);
        e = (int)((bits >> 52) & 0x7ff) - 1023 - 64;
    }
    /* mantissa in [sqrt(1/2), sqrt(2)) */
    bits = (bits & ((1ull << 52) - 1)) | (1023ull << 52);
    double m;
    memcpy(&m, &bits, 8);
    if (m > 1.4142135623730951) {
        m *= 0.5;
        e++;
    }
    /* log(m) = 2 atanh((m-1)/(m+1)) */
    double t = (m - 1.0) / (m + 1.0);
    double t2 = t * t;
    double s = t;
    double term = t;
    for (int i = 1; i <= 16; i++) {
        term *= t2;
        s += term / (2 * i + 1);
    }
    return e * RT_LN2_HI + (2.0 * s + e * RT_LN2_LO);
}
static double rt_dexp(double x) {
    if (rt_disnan(x)) return NAN;
    if (x > 709.782712893384) return INFINITY;
    if (x < -745.1332191019411) return 0.0;
    long long k = rt_llround(x * RT_INV_LN2);
    double r = x - (double)k * RT_LN2_HI - (double)k * RT_LN2_LO;
    double s = 1.0;
    double term = 1.0;
    for (int i = 1; i <= 16; i++) {
        term *= r / i;
        s += term;
    }
    /* scale by 2^k (k in [-1075, 1024]; split to keep the
     * constructed scale a normal double) */
    if (k > 1023) {
        uint64_t bits = (uint64_t)(1023 + 1023) << 52;
        double scale;
        memcpy(&scale, &bits, 8);
        return s * scale * 2.0;
    }
    if (k < -1022) {
        uint64_t bits = (uint64_t)(-1022 + 1023) << 52;
        double scale;
        memcpy(&scale, &bits, 8);
        return (s * scale) * (1.0 / (double)(1ull << (int)(-1022 - k)));
    }
    uint64_t bits = (uint64_t)(k + 1023) << 52;
    double scale;
    memcpy(&scale, &bits, 8);
    return s * scale;
}
static double rt_dpow(double x, double y) {
    if (y == 0) return 1.0;
    if (x == 1.0) return 1.0;
    if (rt_disnan(x) || rt_disnan(y)) return NAN;
    if (rt_disinf(y)) {
        double ax = rt_dabs(x);
        if (ax == 1.0) return 1.0;
        return (ax > 1.0) == (y > 0) ? INFINITY : 0.0;
    }
    if (x == 0) {
        double r = y > 0 ? 0.0 : INFINITY;
        if (__builtin_signbit(x) && y == rt_dtrunc(y)
                && ((long long)rt_dabs(y) & 1))
            r = -r;
        return r;
    }
    if (rt_disinf(x)) {
        double r = y > 0 ? INFINITY : 0.0;
        if (x < 0 && y == rt_dtrunc(y)
                && ((long long)rt_dabs(y) & 1))
            r = -r;
        return r;
    }
    if (x < 0) {
        /* integer exponent? */
        double iy = y < 0 ? -y : y;
        if (iy == rt_dtrunc(iy) && iy < 9.0e15) {
            double r = rt_dexp(y * rt_dlog(-x));
            return ((long long)iy & 1) ? -r : r;
        }
        return NAN;
    }
    return rt_dexp(y * rt_dlog(x));
}
float rt_powf(float x, float y) {
    return (float)rt_dpow((double)x, (double)y);
}

/* Exact rt_fmodf: the result is always exactly representable, so
 * compute it with integer mantissa arithmetic. |x| = mx*2^ex,
 * |y| = my*2^ey with mx, my < 2^24 integers; the remainder is
 * ((mx mod my) shifted by ex-ey) mod my, scaled by 2^ey. */
float rt_fmodf(float x, float y) {
    if (isnan(x) || isnan(y) || isinf(x) || y == 0) return NAN;
    float ax = fabsf(x), ay = fabsf(y);
    if (ax < ay) return x;
    uint32_t bx, by;
    memcpy(&bx, &ax, 4);
    memcpy(&by, &ay, 4);
    int ex = (int)((bx >> 23) & 0xff);
    int ey = (int)((by >> 23) & 0xff);
    uint32_t mx = bx & 0x7fffff;
    uint32_t my = by & 0x7fffff;
    if (ex == 0) { /* subnormal: value = mx * 2^-149 */
        ex = -149;
    } else {
        mx |= 0x800000;
        ex -= 150; /* value = mx * 2^ex */
    }
    if (ey == 0) {
        ey = -149;
    } else {
        my |= 0x800000;
        ey -= 150;
    }
    uint32_t r = mx % my;
    for (int i = 0; i < ex - ey; i++)
        r = (r * 2) % my;
    /* result = r * 2^ey, exact in double, and exact in float
     * because the true fmod result is representable */
    double v = (double)r;
    int e = ey;
    while (e > 0) { v *= 2.0; e--; }
    while (e < 0) { v *= 0.5; e++; }
    float out = (float)v;
    return x < 0 ? -out : out;
}

void scene_eval(float t);

static int assert_failures = 0;

/* ---- arena lifetime management (v0.45) ----
 *
 * Language values (instances / splats / geometry / field / arrays
 * and the strings they carry) are immutable and never freed
 * individually; they live in a bump arena of reusable blocks.
 * Until v0.44 the arena only grew, so evaluating a frame sequence
 * in one process accumulated every intermediate of every frame
 * (cloth --frames 121 OOM-killed). Two generation boundaries now
 * bound it, both resting on value semantics -- nothing outside a
 * generation can reference its allocations except through a copy:
 *
 *   - fold step: the generated code pushes a mark before each
 *     fold body evaluation and pops it after serializing the next
 *     state out (the state itself is held in malloc'd scratch
 *     between steps, deep-copied each step; see codegen gen_fold).
 *     Captured parameters were allocated before the mark and
 *     survive; body intermediates do not accumulate over steps.
 *     Only folds whose state is numeric / arrays / a bundle of
 *     those take part (the same types checkpoint can serialize);
 *     instances/geometry/splats/field states keep the old
 *     accumulate-until-frame-end behavior.
 *   - frame: main resets the arena after each frame's output (and
 *     --summary) is printed. Emitted records only hold pointers
 *     into arena strings, and their counts are reset per frame;
 *     notes / require sites point at string globals; the sim
 *     checkpoint cache keeps its own malloc'd copies. Nothing
 *     else crosses a frame boundary.
 *
 * Blocks are kept and reused after a pop/reset, so peak RSS is
 * the high-water mark of one generation, not of the whole run.
 * arena_live / arena_peak count logical bytes handed out since
 * the oldest live mark (alignment included); --arena-stats
 * reports the peak so boundedness is measurable, not asserted.
 * Scratch allocations (rt_scratch_alloc) are plain malloc for
 * serialization buffers and fold state arrays: explicitly freed
 * by the generated code, never part of the arena. */

typedef struct ArenaBlock {
    struct ArenaBlock *next;
    size_t cap;  /* usable bytes after the header */
    size_t used;
} ArenaBlock;

#define ARENA_BLOCK_BYTES (1024 * 1024)
#define ARENA_ALIGN 16

static ArenaBlock *arena_first = NULL;
static ArenaBlock *arena_current = NULL;
static size_t arena_live = 0;
static size_t arena_peak = 0;
static size_t arena_block_bytes = 0; /* total block capacity kept */

typedef struct {
    ArenaBlock *block;
    size_t used;
    size_t live;
} ArenaMark;

static ArenaMark *arena_marks = NULL;
static int arena_mark_count = 0;
static int arena_mark_cap = 0;

static void *xmalloc(size_t size) {
    void *p = malloc(size ? size : 1);
    if (!p) {
        fflush(stdout);
        fprintf(stderr, "error: out of memory allocating %zu bytes\n",
                size);
        exit(1);
    }
    return p;
}

static void *arena_alloc(size_t size) {
    size_t aligned = (size + ARENA_ALIGN - 1) & ~(size_t)(ARENA_ALIGN - 1);
    if (!aligned) aligned = ARENA_ALIGN;
    if (!arena_current && arena_first) {
        /* popped back to before the first allocation */
        arena_current = arena_first;
        arena_current->used = 0;
    }
    if (!arena_current ||
        arena_current->used + aligned > arena_current->cap) {
        ArenaBlock *next = arena_current ? arena_current->next : NULL;
        if (next && aligned <= next->cap) {
            /* Reuse a block kept from before a pop/reset; its old
             * contents are dead by the generation discipline. */
            next->used = 0;
            arena_current = next;
        } else {
            size_t cap = aligned > ARENA_BLOCK_BYTES
                             ? aligned
                             : ARENA_BLOCK_BYTES;
            ArenaBlock *block =
                xmalloc(sizeof(ArenaBlock) + ARENA_ALIGN + cap);
            block->cap = cap;
            block->used = 0;
            block->next = next;
            if (arena_current)
                arena_current->next = block;
            else
                arena_first = block;
            arena_current = block;
            arena_block_bytes += cap;
        }
    }
    char *base = (char *)(arena_current + 1);
    /* align the payload start (header size may not be a multiple) */
    size_t offset = (size_t)(base - (char *)arena_current);
    offset = (offset + ARENA_ALIGN - 1) & ~(size_t)(ARENA_ALIGN - 1);
    void *p = (char *)arena_current + offset + arena_current->used;
    arena_current->used += aligned;
    arena_live += aligned;
    if (arena_live > arena_peak) arena_peak = arena_live;
    return p;
}

static void *arena_alloc_zero(size_t size) {
    void *p = arena_alloc(size);
    memset(p, 0, size);
    return p;
}

/* Grow a buffer that lives in the arena (collect accumulators,
 * material tables): allocate the new size in the arena and copy.
 * The old buffer becomes dead space until the generation ends --
 * geometric growth keeps that waste within 2x of the live size,
 * and unlike realloc it never moves a block another value might
 * point into. */
static void *arena_grow(const void *old, size_t old_bytes,
                        size_t new_bytes) {
    void *p = arena_alloc(new_bytes);
    if (old && old_bytes) memcpy(p, old, old_bytes);
    return p;
}

void rt_arena_push(void) {
    if (arena_mark_count == arena_mark_cap) {
        arena_mark_cap = arena_mark_cap ? arena_mark_cap * 2 : 16;
        arena_marks = realloc(arena_marks,
                              sizeof(ArenaMark) * (size_t)arena_mark_cap);
        if (!arena_marks) {
            fflush(stdout);
            fprintf(stderr, "error: out of memory (arena marks)\n");
            exit(1);
        }
    }
    ArenaMark *m = &arena_marks[arena_mark_count++];
    m->block = arena_current;
    m->used = arena_current ? arena_current->used : 0;
    m->live = arena_live;
}

void rt_arena_pop(void) {
    if (arena_mark_count <= 0) return; /* generated code balances */
    ArenaMark *m = &arena_marks[--arena_mark_count];
    arena_current = m->block;
    if (arena_current) arena_current->used = m->used;
    arena_live = m->live;
}

/* Frame-lifetime malloc registry (v0.73): evaluation caches
 * attached to arena values (the field union BVH) must outlive
 * fold-step arena pops -- a captured field can be evaluated
 * inside a numeric fold body, and a cache allocated in the arena
 * there would dangle after the pop -- but must not leak across
 * frames. Registered blocks are freed at the frame boundary,
 * when every arena value they hang off is dead. */
typedef struct FrameMalloc {
    struct FrameMalloc *next;
    void *ptr;
} FrameMalloc;

static FrameMalloc *frame_mallocs = NULL;

static void *frame_malloc(size_t size) {
    void *ptr = xmalloc(size);
    FrameMalloc *node = xmalloc(sizeof(FrameMalloc));
    node->ptr = ptr;
    node->next = frame_mallocs;
    frame_mallocs = node;
    return ptr;
}

/* Frame boundary: every arena value of the finished frame is
 * dead (output already printed). Blocks stay for reuse. */
static void arena_frame_reset(void) {
    arena_current = arena_first;
    if (arena_current) arena_current->used = 0;
    arena_live = 0;
    arena_mark_count = 0;
    while (frame_mallocs) {
        FrameMalloc *next = frame_mallocs->next;
        free(frame_mallocs->ptr);
        free(frame_mallocs);
        frame_mallocs = next;
    }
}

void *rt_scratch_alloc(long long size) {
    return xmalloc(size > 0 ? (size_t)size : 1);
}

void rt_scratch_free(void *p) { free(p); }

static void print_mat(const float *m) {
    for (int i = 0; i < 16; i++) {
        printf("%s%.9g", i ? " " : "", (double)m[i]);
    }
}

/* ---- emitted-instance record (for --summary) ---- */

/* --values-only (v1.25): suppress shape emission lines, keep
 * output/assert/note/summary. Set by main() or dcc_set_values_only. */
static int values_only = 0;

typedef struct {
    const char *shape; /* shape kind (last path segment); NULL unnamed */
    float m[16];
} Emitted;

static Emitted *emitted = NULL;
static int emitted_count = 0;
static int emitted_cap = 0;
/* Drawn faces of emitted instances for --summary (v0.78/v0.98):
 * a plain instance is a unit box (12 faces); an instanced element
 * (v0.98) draws its bound prototype's faces, or 12 when unbound. */
static long long emitted_instance_faces = 0;
/* Prototype bindings emitted by instanced statements (v0.98). */
static int emitted_instanced_prototypes = 0;

static void record_emitted(const char *name, const float *m) {
    if (emitted_count == emitted_cap) {
        emitted_cap = emitted_cap ? emitted_cap * 2 : 64;
        emitted = realloc(emitted, sizeof(Emitted) * (size_t)emitted_cap);
    }
    emitted[emitted_count].shape = name;
    memcpy(emitted[emitted_count].m, m, sizeof(float) * 16);
    emitted_count++;
}

/* The shape kind of an emitted name is its last '/'-separated
 * segment ("room/chair1/leg" -> "leg"); views color by kind and
 * --summary counts by kind, so provenance does not change either. */
static const char *kind_of(const char *name) {
    if (!name) return NULL;
    const char *slash = strrchr(name, '/');
    return slash ? slash + 1 : name;
}

static void emit_instance_faces(const char *name, const float *m,
                                long long faces) {
    if (!values_only) {
        printf("instance");
        if (name) printf(" %s", name);
        printf(" ");
        print_mat(m);
        printf("\n");
    }
    record_emitted(kind_of(name), m);
    emitted_instance_faces += faces;
}

static void emit_instance(const char *name, const float *m) {
    emit_instance_faces(name, m, 12);
}

#ifdef DCC_DIRECT_V1
/* Borrowed wasm32 data. The host must consume synchronously, before
 * arena_frame_reset. The original dcc_eval and main remain text APIs. */
static int direct_output;
static void direct_one(const char *, const float *);
__attribute__((import_module("env"), import_name("dcc_instances_v1")))
void host_instances(const void *items, int count, int stride);
#endif

void rt_instance(const char *name, const float *m) {
#ifdef DCC_DIRECT_V1
    if (direct_output) {
        /* The standalone instance form has no path or material. */
        direct_one(name, m);
        return;
    }
#endif
    emit_instance(name, m);
}

/* Named output (v1.25): name is NULL for the unnamed form, which
 * keeps the old "output <kind> ..." line byte-identical. */
static void print_output_prefix(const char *name, const char *kind) {
    if (name) printf("output %s %s", name, kind);
    else printf("output %s", kind);
}

void rt_output_f32(const char *name, float v) {
    print_output_prefix(name, "f32");
    printf(" %.9g\n", (double)v);
}
void rt_output_i32(const char *name, int v) {
    print_output_prefix(name, "i32");
    printf(" %d\n", v);
}

/* i32 arithmetic helpers (v0.34). Division truncates toward zero,
 * remainder takes the dividend's sign (C semantics, matching the
 * float mod/frem convention). A zero divisor is a runtime error,
 * never LLVM poison -- same policy as array indexing. Overflow of
 * + - * wraps (two's complement, deterministic); INT_MIN / -1
 * wraps to INT_MIN and INT_MIN % -1 is 0, consistent with that.
 * i32(f32) conversion truncates toward zero and errors on
 * NaN/inf/out-of-range instead of clamping silently. */
static void i32_error(const char *msg) {
    fflush(stdout);
    fprintf(stderr, "error: %s\n", msg);
    exit(1);
}

int rt_i32_div(int a, int b) {
    if (b == 0) i32_error("i32 division by zero");
    if (a == INT_MIN && b == -1) return INT_MIN;
    return a / b;
}

int rt_i32_rem(int a, int b) {
    if (b == 0) i32_error("i32 remainder by zero");
    if (a == INT_MIN && b == -1) return 0;
    return a % b;
}

int rt_f32_to_i32(float v) {
    if (!(v >= -2147483648.0f && v < 2147483648.0f)) {
        fflush(stdout);
        fprintf(stderr,
                "error: i32 conversion of %.9g is out of i32 range\n",
                (double)v);
        exit(1);
    }
    return (int)v; /* truncates toward zero */
}

/* Deterministic hash / value noise (v0.62), the randomness-free
 * variation source for procedural materials: color as a function
 * of position, evaluated at generation time (collect over tiles /
 * planks / panels / lathe bands). Integer mixing only -- no rand,
 * no state -- so the same (position, seed) always yields the same
 * value, on every run and every frame.
 *
 * rt_hash01(x, y, z, seed): hash of the integer lattice cell
 * containing (x, y, z) (component-wise floor) and the seed
 * (rounded to the nearest integer), in [0, 1). Piecewise constant
 * per unit cell; scale the position for finer cells, e.g.
 * hash01(center * 4.0, seed) varies per quarter-metre cell.
 * Per-element tints pass the element index as a coordinate:
 * hash01(vec3(f32(i), f32(j), 0.0), seed).
 *
 * rt_noise_f32(x, y, z, seed): value noise -- trilinear
 * interpolation with smoothstep weights of the hash values at the
 * 8 lattice corners of the containing cell, in [0, 1]. Continuous
 * everywhere; at lattice points it equals rt_hash01 there. The
 * author scales the position to set the feature size
 * (noise_f32(p * 3.0, seed) has ~1/3 m features). Octaves (fbm)
 * are an author-side sum of scaled calls (lib/procedural.scene),
 * not a builtin mode.
 *
 * Non-finite coordinates or seed yield 0 (deterministic fallback,
 * never NaN into a color). Coordinates clamp to +-2^30 cells. */
static uint32_t rt_hash_mix(uint32_t h) {
    h ^= h >> 16;
    h *= 0x7feb352du;
    h ^= h >> 15;
    h *= 0x846ca68bu;
    h ^= h >> 16;
    return h;
}
static int64_t rt_lattice_coord(float v) {
    double d = floor((double)v);
    if (!(d >= -1073741824.0)) return -1073741824;
    if (d > 1073741824.0) return 1073741824;
    return (int64_t)d;
}
static float rt_hash_cell(int64_t ix, int64_t iy, int64_t iz,
                          int64_t seed) {
    uint32_t h = (uint32_t)seed * 0x9e3779b9u;
    h ^= (uint32_t)ix * 0x85ebca6bu;
    h = rt_hash_mix(h);
    h ^= (uint32_t)iy * 0xc2b2ae35u;
    h = rt_hash_mix(h);
    h ^= (uint32_t)iz * 0x27d4eb2fu;
    h = rt_hash_mix(h);
    /* top 24 bits -> [0, 1), exact in f32 */
    return (float)(h >> 8) * (1.0f / 16777216.0f);
}
static int64_t rt_hash_seed(float seed) {
    double d = floor((double)seed + 0.5);
    if (!(d >= -1073741824.0)) return -1073741824;
    if (d > 1073741824.0) return 1073741824;
    return (int64_t)d;
}
float rt_hash01(float x, float y, float z, float seed) {
    if (!isfinite(x) || !isfinite(y) || !isfinite(z)
        || !isfinite(seed))
        return 0.0f;
    return rt_hash_cell(rt_lattice_coord(x), rt_lattice_coord(y),
                        rt_lattice_coord(z), rt_hash_seed(seed));
}
static float rt_smooth01(float t) { return t * t * (3.0f - 2.0f * t); }
float rt_noise_f32(float x, float y, float z, float seed) {
    if (!isfinite(x) || !isfinite(y) || !isfinite(z)
        || !isfinite(seed))
        return 0.0f;
    int64_t ix = rt_lattice_coord(x);
    int64_t iy = rt_lattice_coord(y);
    int64_t iz = rt_lattice_coord(z);
    int64_t s = rt_hash_seed(seed);
    float fx = rt_smooth01(x - (float)ix);
    float fy = rt_smooth01(y - (float)iy);
    float fz = rt_smooth01(z - (float)iz);
    float c000 = rt_hash_cell(ix, iy, iz, s);
    float c100 = rt_hash_cell(ix + 1, iy, iz, s);
    float c010 = rt_hash_cell(ix, iy + 1, iz, s);
    float c110 = rt_hash_cell(ix + 1, iy + 1, iz, s);
    float c001 = rt_hash_cell(ix, iy, iz + 1, s);
    float c101 = rt_hash_cell(ix + 1, iy, iz + 1, s);
    float c011 = rt_hash_cell(ix, iy + 1, iz + 1, s);
    float c111 = rt_hash_cell(ix + 1, iy + 1, iz + 1, s);
    float x00 = c000 + (c100 - c000) * fx;
    float x10 = c010 + (c110 - c010) * fx;
    float x01 = c001 + (c101 - c001) * fx;
    float x11 = c011 + (c111 - c011) * fx;
    float y0 = x00 + (x10 - x00) * fy;
    float y1 = x01 + (x11 - x01) * fy;
    return y0 + (y1 - y0) * fz;
}
void rt_output_bool(const char *name, int v) {
    print_output_prefix(name, "bool");
    printf(" %d\n", v ? 1 : 0);
}
void rt_output_vec3(const char *name, float x, float y, float z) {
    print_output_prefix(name, "vec3");
    printf(" %.9g %.9g %.9g\n", (double)x, (double)y, (double)z);
}
void rt_output_mat4(const char *name, const float *m) {
    print_output_prefix(name, "mat4");
    printf(" ");
    print_mat(m);
    printf("\n");
}

/* Connection frame (v0.60): rigid transform, same 16-float
 * column-major layout as mat4; the distinct output kind keeps
 * the type visible in the numeric output. */
void rt_output_frame(const char *name, const float *m) {
    print_output_prefix(name, "frame");
    printf(" ");
    print_mat(m);
    printf("\n");
}

/* Unit quaternion (v1.04), components in (x, y, z, w) order. */
void rt_output_quat(const char *name, float x, float y, float z,
                    float w) {
    print_output_prefix(name, "quat");
    printf(" %.9g %.9g %.9g %.9g\n",
           (double)x, (double)y, (double)z, (double)w);
}

/* Shape values (v0.51) and path values (v0.52): a shape name /
 * provenance path passed as a value. The pointer is an interned
 * name string (a string global), so it outlives arena
 * generations and frame resets. Equality is strcmp, not pointer
 * identity, so it does not depend on the interning invariant.
 * The two types are distinct in the checker (a shape wired into
 * a path port is a compile error); at runtime both are just the
 * interned string the path/shape builtins already took. */
void rt_output_shape(const char *name, const char *shape) {
    print_output_prefix(name, "shape");
    printf(" %s\n", shape);
}

void rt_output_path(const char *name, const char *path) {
    print_output_prefix(name, "path");
    printf(" %s\n", path);
}

int rt_shape_equal(const char *a, const char *b) {
    return strcmp(a, b) == 0;
}

int rt_path_equal(const char *a, const char *b) {
    return strcmp(a, b) == 0;
}

/* Labeled asserts print the label instead of the line number: the label
 * is stable under edits (no diff noise) and searchable in the source. */
static void print_assert_head(int ok, int line, const char *label) {
    printf("assert %s ", ok ? "ok" : "FAIL");
    if (label)
        printf("\"%s\"", label);
    else
        printf("line=%d", line);
}

void rt_assert(int ok, int line, const char *label) {
    print_assert_head(ok, line, label);
    printf("\n");
    if (!ok) assert_failures++;
}

/* Comparison assert: on failure show both operand values, so the
 * author sees the actual magnitude (e.g. the real error of an
 * abs(x - expected) < eps check) without extra output statements. */
void rt_assert_cmp(int ok, int line, const char *label, const char *op,
                   float lhs, float rhs) {
    print_assert_head(ok, line, label);
    if (!ok) {
        printf(": %.9g %s %.9g is false", (double)lhs, op, (double)rhs);
        assert_failures++;
    }
    printf("\n");
}

void rt_assert_cmp_i32(int ok, int line, const char *label,
                       const char *op, int lhs, int rhs) {
    print_assert_head(ok, line, label);
    if (!ok) {
        printf(": %d %s %d is false", lhs, op, rhs);
        assert_failures++;
    }
    printf("\n");
}

/* Compound preconditions (v0.43): require ["label"] expr; inside a
 * compound states the caller's obligation (steps >= 1, width > 0).
 * Silent while it holds, so normal output is unchanged however
 * often the compound is called (collect grids, frame sequences).
 * On violation it prints one FAIL line per require site per run
 * (deduplicated by compound + label + line; the first violating
 * values are shown) and counts toward the nonzero exit, exactly
 * like a failed assert. Evaluation continues deterministically --
 * the compound still returns whatever it computes, so the author
 * sees the broken result next to the diagnosis. A `valid` output
 * port remains the soft alternative: validity as data the caller
 * may inspect and recover from, where require is a caller bug. */
typedef struct {
    const char *compound;
    const char *label;
    int line;
    int col;
} RequireSite;
static RequireSite require_sites[256];
static int require_site_count = 0;

/* Returns 1 the first time this site fails (print it), 0 after. */
static int require_first_failure(const char *compound,
                                 const char *label, int line, int col) {
    assert_failures++;
    for (int i = 0; i < require_site_count; i++) {
        if (require_sites[i].compound == compound
                && require_sites[i].label == label
                && require_sites[i].line == line
                && require_sites[i].col == col)
            return 0;
    }
    if (require_site_count < 256) {
        require_sites[require_site_count].compound = compound;
        require_sites[require_site_count].label = label;
        require_sites[require_site_count].line = line;
        require_sites[require_site_count].col = col;
        require_site_count++;
    }
    return 1;
}

static void print_require_head(const char *compound, int line,
                               const char *label) {
    printf("require FAIL %s ", compound);
    if (label)
        printf("\"%s\"", label);
    else
        printf("line=%d", line);
}

void rt_require(int ok, int line, int col, const char *label,
                const char *compound) {
    if (ok) return;
    if (!require_first_failure(compound, label, line, col)) return;
    print_require_head(compound, line, label);
    printf("\n");
}

void rt_require_cmp(int ok, int line, int col, const char *label,
                    const char *compound, const char *op,
                    float lhs, float rhs) {
    if (ok) return;
    if (!require_first_failure(compound, label, line, col)) return;
    print_require_head(compound, line, label);
    printf(": %.9g %s %.9g is false\n", (double)lhs, op, (double)rhs);
}

void rt_require_cmp_i32(int ok, int line, int col, const char *label,
                        const char *compound, const char *op,
                        int lhs, int rhs) {
    if (ok) return;
    if (!require_first_failure(compound, label, line, col)) return;
    print_require_head(compound, line, label);
    printf(": %d %s %d is false\n", lhs, op, rhs);
}

/* Semantic annotations (v0.39): note "key" "text"; records intent
 * that cannot be asserted (which wall has the windows, which chair
 * is for guests) in machine-readable form, where comments are
 * human-only. With a target, note "room/chair1" "role" "...";
 * addresses a provenance path. Notes never affect evaluation:
 * rt_note prints a note line in emission order and records it for
 * --summary (deduplicated there, first-appearance order -- a note
 * inside a for loop or a frame sequence repeats identically).
 * Text is printed double-quoted with backslash escapes, so a
 * shell-style tokenizer recovers it exactly. */
typedef struct {
    const char *target; /* provenance path, or NULL (scene-level) */
    const char *key;
    const char *text;
} EmittedNote;

static EmittedNote *emitted_notes = NULL;
static int emitted_notes_count = 0;
static int emitted_notes_cap = 0;

static void print_quoted(const char *s) {
    putchar('"');
    for (; *s; s++) {
        if (*s == '"' || *s == '\\')
            putchar('\\');
        putchar(*s);
    }
    putchar('"');
}

static void print_note(const char *prefix, const EmittedNote *n) {
    printf("%s", prefix);
    if (n->target)
        printf(" %s", n->target);
    printf(" %s ", n->key);
    print_quoted(n->text);
    printf("\n");
}

void rt_note(const char *target, const char *key, const char *text) {
    if (emitted_notes_count == emitted_notes_cap) {
        emitted_notes_cap = emitted_notes_cap ? emitted_notes_cap * 2 : 16;
        emitted_notes = realloc(emitted_notes,
                                sizeof(EmittedNote)
                                    * (size_t)emitted_notes_cap);
    }
    EmittedNote *n = &emitted_notes[emitted_notes_count++];
    n->target = target;
    n->key = key;
    n->text = text;
    print_note("note", n);
}

/* ---- instances values ---- */

typedef struct {
    const char *shape; /* kind, e.g. "leg" (never contains '/') */
    const char *path;  /* provenance, e.g. "room/chair1"; NULL = none */
    float m[16];
    /* explicit material (v0.37); meaningful only if has_material */
    float color[3];    /* linear RGB, clamped [0, 1] */
    float opacity;     /* clamped [0, 1]; 1 = opaque */
    float roughness;   /* clamped [0, 1]; 0 = glossy, 1 = matte */
    float emissive[3]; /* linear RGB, clamped [0, 100] (v0.57);
                        * > 1 is intensity headroom for HDR views */
    int has_material;
} RtInst;

typedef struct {
    int count;
    int cap; /* capacity of items; > count only while a collect
              * accumulator is being built (v0.33) */
    RtInst *items;
} RtInstances;

static RtInstances *instances_alloc(int count) {
    RtInstances *r = arena_alloc(sizeof(RtInstances));
    r->count = count;
    r->cap = count;
    r->items = count ? arena_alloc(sizeof(RtInst) * (size_t)count) : NULL;
    return r;
}

RtInstances *rt_instances_empty(void) { return instances_alloc(0); }

static float clamp01(float v) {
    if (!(v > 0.0f)) return 0.0f; /* also catches NaN */
    if (v > 1.0f) return 1.0f;
    return v;
}

/* Emissive components (v0.57): negative / NaN -> 0, capped at 100
 * so intensity above 1 works but output stays finite. */
static float clamp_emissive(float v) {
    if (!(v > 0.0f)) return 0.0f; /* also catches NaN */
    if (v > 100.0f) return 100.0f;
    return v;
}

static void inst_set_material(RtInst *it, float r, float g, float b,
                              float opacity, float roughness,
                              float er, float eg, float eb) {
    it->color[0] = clamp01(r);
    it->color[1] = clamp01(g);
    it->color[2] = clamp01(b);
    it->opacity = clamp01(opacity);
    it->roughness = clamp01(roughness);
    it->emissive[0] = clamp_emissive(er);
    it->emissive[1] = clamp_emissive(eg);
    it->emissive[2] = clamp_emissive(eb);
    it->has_material = 1;
}

RtInstances *rt_instances_one(const char *shape, const float *m) {
    RtInstances *r = instances_alloc(1);
    r->items[0].shape = shape;
    r->items[0].path = NULL;
    r->items[0].has_material = 0;
    memcpy(r->items[0].m, m, sizeof(float) * 16);
    return r;
}

RtInstances *rt_instances_one_material(const char *shape,
                                       const float *m,
                                       float r, float g, float b,
                                       float opacity,
                                       float roughness,
                                       float er, float eg, float eb) {
    RtInstances *out = rt_instances_one(shape, m);
    inst_set_material(&out->items[0], r, g, b, opacity, roughness,
                      er, eg, eb);
    return out;
}

/* Assign a material to every element of a set (v0.37): the bulk
 * form, for tinting a whole compound result (a desk top, a plant's
 * leaves) without rebuilding it part by part. The whole material
 * is replaced, emissive included (the language form without an
 * emissive argument passes zeros here, v0.57). */
RtInstances *rt_instances_material(RtInstances *a,
                                   float r, float g, float b,
                                   float opacity, float roughness,
                                   float er, float eg, float eb) {
    RtInstances *out = instances_alloc(a->count);
    for (int i = 0; i < a->count; i++) {
        out->items[i] = a->items[i];
        inst_set_material(&out->items[i], r, g, b, opacity,
                          roughness, er, eg, eb);
    }
    return out;
}

/* Color-only form: opacity, roughness and emissive are preserved
 * where a material already exists, defaulted (1 / 0.6 / black)
 * where it does not. */
RtInstances *rt_instances_color(RtInstances *a,
                                float r, float g, float b) {
    RtInstances *out = instances_alloc(a->count);
    for (int i = 0; i < a->count; i++) {
        out->items[i] = a->items[i];
        float opacity = a->items[i].has_material
                            ? a->items[i].opacity : 1.0f;
        float roughness = a->items[i].has_material
                              ? a->items[i].roughness : 0.6f;
        float er = a->items[i].has_material
                       ? a->items[i].emissive[0] : 0.0f;
        float eg = a->items[i].has_material
                       ? a->items[i].emissive[1] : 0.0f;
        float eb = a->items[i].has_material
                       ? a->items[i].emissive[2] : 0.0f;
        inst_set_material(&out->items[i], r, g, b, opacity,
                          roughness, er, eg, eb);
    }
    return out;
}

/* Emissive-only form (v0.57), mirroring rt_instances_color:
 * color / opacity / roughness are preserved where a material
 * exists; where it does not, the element becomes a pure emitter
 * (black base color, opacity 1, roughness 0.6) -- shape-name
 * coloring no longer applies once a material exists. */
RtInstances *rt_instances_emissive(RtInstances *a,
                                   float er, float eg, float eb) {
    RtInstances *out = instances_alloc(a->count);
    for (int i = 0; i < a->count; i++) {
        out->items[i] = a->items[i];
        float r = a->items[i].has_material ? a->items[i].color[0]
                                           : 0.0f;
        float g = a->items[i].has_material ? a->items[i].color[1]
                                           : 0.0f;
        float b = a->items[i].has_material ? a->items[i].color[2]
                                           : 0.0f;
        float opacity = a->items[i].has_material
                            ? a->items[i].opacity : 1.0f;
        float roughness = a->items[i].has_material
                              ? a->items[i].roughness : 0.6f;
        inst_set_material(&out->items[i], r, g, b, opacity,
                          roughness, er, eg, eb);
    }
    return out;
}

RtInstances *rt_instances_merge(RtInstances *a, RtInstances *b) {
    RtInstances *r = instances_alloc(a->count + b->count);
    if (a->count)
        memcpy(r->items, a->items, sizeof(RtInst) * (size_t)a->count);
    if (b->count)
        memcpy(r->items + a->count, b->items,
               sizeof(RtInst) * (size_t)b->count);
    return r;
}

/* Collect accumulation (v0.33). The accumulator is created empty
 * by the collect codegen and never escapes until the collect
 * finishes, so appending in place with geometric growth does not
 * break value semantics -- the body value is copied from, never
 * mutated, and no language-level name can alias the accumulator.
 * This replaces merge-per-iteration, whose copy volume and arena
 * memory were both quadratic in the collect length:
 * flat collect of 4000 single parts took 546ms / 618MiB RSS and
 * 16000 was OOM-killed (tools/bench.py). */
RtInstances *rt_instances_collect_append(RtInstances *acc,
                                         RtInstances *b) {
    int need = acc->count + b->count;
    if (need > acc->cap) {
        int cap = acc->cap ? acc->cap : 16;
        while (cap < need) cap *= 2;
        acc->items = arena_grow(acc->items,
                                sizeof(RtInst) * (size_t)acc->count,
                                sizeof(RtInst) * (size_t)cap);
        acc->cap = cap;
    }
    if (b->count)
        memcpy(acc->items + acc->count, b->items,
               sizeof(RtInst) * (size_t)b->count);
    acc->count = need;
    return acc;
}

/* out = a * b, column-major (same convention as generated code) */
static void mat4_mul(const float *a, const float *b, float *out) {
    for (int col = 0; col < 4; col++) {
        for (int row = 0; row < 4; row++) {
            float acc = a[row] * b[col * 4];
            for (int k = 1; k < 4; k++)
                acc += a[k * 4 + row] * b[col * 4 + k];
            out[col * 4 + row] = acc;
        }
    }
}

RtInstances *rt_instances_transform(const float *m, RtInstances *a) {
    RtInstances *r = instances_alloc(a->count);
    for (int i = 0; i < a->count; i++) {
        r->items[i] = a->items[i]; /* shape, path, material ride along */
        mat4_mul(m, a->items[i].m, r->items[i].m);
    }
    return r;
}

float rt_instances_count(RtInstances *a) { return (float)a->count; }

/* Material coverage queries (v0.49). Experiment 5 wanted to assert
 * "every element carries an explicit material" inside the scene
 * but could only count material lines in the output externally.
 * Both directions are counts, not a bool, so a failing coverage
 * assert reports how many elements are missing material (the
 * labeled-assert value display). Their sum is instances_count;
 * the empty set is 0 / 0. Per-group coverage composes with
 * instances_filter_path, so no path-taking variant is needed. */
float rt_instances_material_count(RtInstances *a) {
    int n = 0;
    for (int i = 0; i < a->count; i++)
        if (a->items[i].has_material) n++;
    return (float)n;
}

float rt_instances_unmaterialed_count(RtInstances *a) {
    int n = 0;
    for (int i = 0; i < a->count; i++)
        if (!a->items[i].has_material) n++;
    return (float)n;
}

/* Provenance coverage queries (v1.03), the instances mirror of
 * the geometry pathed/unpathed face counts (v0.75): elements
 * carrying an author-assigned provenance path vs none, so
 * "every element is identified" is an in-scene assert
 * (instances_unpathed_count(parts) == 0) instead of the
 * experiment-9 substitute of comparing one root prefix count
 * against the total. Sum is instances_count; empty is 0 / 0. */
float rt_instances_pathed_count(RtInstances *a) {
    int n = 0;
    for (int i = 0; i < a->count; i++)
        if (a->items[i].path) n++;
    return (float)n;
}

float rt_instances_unpathed_count(RtInstances *a) {
    int n = 0;
    for (int i = 0; i < a->count; i++)
        if (!a->items[i].path) n++;
    return (float)n;
}

/* Material value queries (v0.76). Experiment 7 could assert
 * material coverage (v0.49) but not that a lamp actually glows
 * or how strongly, nor that glass stayed transparent: the
 * values were only visible in the output material lines.
 * Aggregates over explicit materials, exact thresholds (no
 * epsilon: emissive components are clamped to [0, 100] and
 * opacity to [0, 1] when set, so > 0 / < 1 are clean tests).
 * Unmaterialed elements are opaque shape-name coloring: never
 * emissive, never transparent, opacity 1 for the minimum.
 * Empty set: counts and max are 0, min_opacity is 1 (the
 * identity, so "nothing transparent" reads min == 1). */
static int material_glows(const float emissive[3]) {
    return emissive[0] > 0.0f || emissive[1] > 0.0f ||
           emissive[2] > 0.0f;
}

float rt_instances_emissive_count(RtInstances *a) {
    int n = 0;
    for (int i = 0; i < a->count; i++)
        if (a->items[i].has_material &&
            material_glows(a->items[i].emissive))
            n++;
    return (float)n;
}

float rt_instances_transparent_count(RtInstances *a) {
    int n = 0;
    for (int i = 0; i < a->count; i++)
        if (a->items[i].has_material && a->items[i].opacity < 1.0f)
            n++;
    return (float)n;
}

float rt_instances_max_emissive(RtInstances *a) {
    float m = 0.0f;
    for (int i = 0; i < a->count; i++) {
        if (!a->items[i].has_material) continue;
        for (int c = 0; c < 3; c++)
            if (a->items[i].emissive[c] > m)
                m = a->items[i].emissive[c];
    }
    return m;
}

float rt_instances_min_opacity(RtInstances *a) {
    float m = 1.0f;
    for (int i = 0; i < a->count; i++)
        if (a->items[i].has_material && a->items[i].opacity < m)
            m = a->items[i].opacity;
    return m;
}

/* One material line (instances "material", geometry
 * "geometry_material"): color, opacity, roughness, and the
 * emissive triplet only when some component is nonzero (v0.57),
 * so non-emissive output is byte-identical to before. */
static void print_material_line(const char *keyword,
                                const float color[3], float opacity,
                                float roughness,
                                const float emissive[3]) {
    if (values_only) return;
    printf("%s %.9g %.9g %.9g %.9g %.9g", keyword,
           (double)color[0], (double)color[1], (double)color[2],
           (double)opacity, (double)roughness);
    if (emissive[0] != 0.0f || emissive[1] != 0.0f ||
        emissive[2] != 0.0f)
        printf(" %.9g %.9g %.9g", (double)emissive[0],
               (double)emissive[1], (double)emissive[2]);
    printf("\n");
}

#ifdef DCC_DIRECT_V1
_Static_assert(sizeof(RtInst) == 108 && __builtin_offsetof(RtInst, m) == 8 &&
               __builtin_offsetof(RtInst, color) == 72 &&
               __builtin_offsetof(RtInst, has_material) == 104, "instances v1 layout");

static void direct_one(const char *name, const float *m) {
    RtInst item = {0};
    item.shape = name;
    memcpy(item.m, m, sizeof(item.m));
    host_instances(&item, 1, sizeof(item));
}
#endif

void rt_instances_emit(RtInstances *a) {
#ifdef DCC_DIRECT_V1
    if (direct_output) {
        if (a->count) host_instances(a->items, a->count, sizeof(RtInst));
        return;
    }
#endif
    for (int i = 0; i < a->count; i++) {
        const RtInst *it = &a->items[i];
        if (!it->path) {
            emit_instance(it->shape, it->m);
        } else {
            size_t n = strlen(it->path) + 1 + strlen(it->shape) + 1;
            char *full = arena_alloc(n);
            snprintf(full, n, "%s/%s", it->path, it->shape);
            emit_instance(full, it->m);
            /* record_emitted keeps a pointer into full (the kind);
             * the arena frame reset reclaims it after --summary. */
        }
        if (it->has_material) {
            print_material_line("material", it->color, it->opacity,
                                it->roughness, it->emissive);
        }
    }
}

/* ---- provenance paths (v0.20) ----
 *
 * instances_prefix prepends an author-chosen path segment chain to
 * every element: prefixing chair parts with "chair1" and then the
 * merged room with "room" yields full names "room/chair1/leg".
 * The compound that builds a part does not name itself; the caller
 * that places it assigns identity, mirroring how the caller applies
 * the placement transform. Identity is therefore stable under edits
 * elsewhere and never auto-numbered by the system -- except the
 * explicit index form below, where the author passes the collect
 * index and it becomes one more segment ("chair/2/leg"), so both
 * the group ("chair") and the individual ("chair/2") are
 * addressable. The index is rounded and clamped to [0, 999999],
 * the same convention as other f32 count parameters; collect
 * indices are exact integers in normal use. The opt-in numbered
 * form (v0.55, rt_instances_prefix_numbered) instead fuses the
 * number into the last segment ("chairs/chair2/leg") for readable
 * individual names; the group is then the parent segment
 * ("chairs"), and segment-boundary matching keeps "chairs/chair1"
 * from matching "chairs/chair12/leg". */
static char *path_join(const char *prefix, const char *old) {
    if (!old) {
        size_t n = strlen(prefix) + 1;
        char *r = arena_alloc(n);
        memcpy(r, prefix, n);
        return r;
    }
    size_t n = strlen(prefix) + 1 + strlen(old) + 1;
    char *r = arena_alloc(n);
    snprintf(r, n, "%s/%s", prefix, old);
    return r;
}

RtInstances *rt_instances_prefix(RtInstances *a, const char *prefix) {
    RtInstances *r = instances_alloc(a->count);
    for (int i = 0; i < a->count; i++) {
        r->items[i] = a->items[i];
        r->items[i].path = path_join(prefix, a->items[i].path);
    }
    return r;
}

static int clamp_path_number(float index) {
    float v = roundf(index);
    if (!(v > 0.0f)) v = 0.0f;      /* also catches NaN */
    if (v > 999999.0f) v = 999999.0f;
    return (int)v;
}

/* Prefix with "<name><sep><number>": sep "/" gives the index
 * segment form ("chair/2"), sep "" fuses the number into the
 * last segment ("chairs/chair2", v0.55). The number shown is the
 * argument itself (rounded/clamped as above); there is no hidden
 * +1, so 1-based naming is written explicitly as i + 1. */
static RtInstances *instances_prefix_number(RtInstances *a,
                                            const char *name,
                                            const char *sep,
                                            float index) {
    int v = clamp_path_number(index);
    size_t n = strlen(name) + strlen(sep) + 16;
    char *segment = arena_alloc(n);
    snprintf(segment, n, "%s%s%d", name, sep, v);
    return rt_instances_prefix(a, segment);
}

RtInstances *rt_instances_prefix_index(RtInstances *a, const char *name,
                                       float index) {
    return instances_prefix_number(a, name, "/", index);
}

RtInstances *rt_instances_prefix_numbered(RtInstances *a,
                                          const char *stem,
                                          float number) {
    return instances_prefix_number(a, stem, "", number);
}

/* ---- queries (v0.7) ---- */

/* Selection predicates. Shape selection matches the kind wherever
 * it occurs in the provenance; path selection matches a
 * segment-boundary prefix of the full name ("room/chair1" matches
 * "room/chair1/leg" and "room/chair1" itself, but not
 * "room/chair12/leg" and not an unprefixed "leg"). A query that
 * matches nothing yields the empty set / removes nothing / counts
 * zero -- a valid answer, not an error, so overrides stay total
 * functions of the set they are applied to. */
typedef int (*InstMatch)(const RtInst *it, const char *query);

static int match_shape(const RtInst *it, const char *query) {
    return strcmp(it->shape, query) == 0;
}

static int match_path(const RtInst *it, const char *query) {
    size_t qlen = strlen(query);
    /* walk the virtual full name: [path "/"] shape */
    const char *parts[3];
    int nparts;
    if (it->path) {
        parts[0] = it->path;
        parts[1] = "/";
        parts[2] = it->shape;
        nparts = 3;
    } else {
        parts[0] = it->shape;
        nparts = 1;
    }
    size_t pos = 0;
    for (int p = 0; p < nparts; p++) {
        for (const char *c = parts[p]; *c; c++, pos++) {
            if (pos < qlen) {
                if (*c != query[pos]) return 0;
            } else {
                /* query exhausted: match only at a segment boundary */
                return *c == '/';
            }
        }
    }
    return pos == qlen;
}

static RtInstances *filter_impl(RtInstances *a, const char *query,
                                InstMatch match, int invert) {
    int n = 0;
    for (int i = 0; i < a->count; i++)
        if (match(&a->items[i], query) != invert) n++;
    RtInstances *r = instances_alloc(n);
    int j = 0;
    for (int i = 0; i < a->count; i++)
        if (match(&a->items[i], query) != invert)
            r->items[j++] = a->items[i];
    return r;
}

static float count_impl(RtInstances *a, const char *query,
                        InstMatch match) {
    int n = 0;
    for (int i = 0; i < a->count; i++)
        if (match(&a->items[i], query)) n++;
    return (float)n;
}

RtInstances *rt_instances_filter(RtInstances *a, const char *shape) {
    return filter_impl(a, shape, match_shape, 0);
}

/* Complement of rt_instances_filter (v0.19 partial override). */
RtInstances *rt_instances_without(RtInstances *a, const char *shape) {
    return filter_impl(a, shape, match_shape, 1);
}

RtInstances *rt_instances_filter_path(RtInstances *a,
                                      const char *path) {
    return filter_impl(a, path, match_path, 0);
}

RtInstances *rt_instances_without_path(RtInstances *a,
                                       const char *path) {
    return filter_impl(a, path, match_path, 1);
}

/* Rename every element shaped `from` to `to` (material override:
 * shape name drives color/material in the views). Provenance paths,
 * transforms and order are unchanged; a missing `from` renames
 * nothing. To rename only within one group, compose with path
 * selection: without_path + rename(filter_path(...)) + merge. */
RtInstances *rt_instances_rename(RtInstances *a, const char *from,
                                 const char *to) {
    RtInstances *r = instances_alloc(a->count);
    for (int i = 0; i < a->count; i++) {
        r->items[i] = a->items[i];
        if (strcmp(a->items[i].shape, from) == 0)
            r->items[i].shape = to;
    }
    return r;
}

float rt_instances_count_shape(RtInstances *a, const char *shape) {
    return count_impl(a, shape, match_shape);
}

float rt_instances_count_path(RtInstances *a, const char *path) {
    return count_impl(a, path, match_path);
}

/* Grow [mn, mx] to cover the unit box (-0.5..0.5 per axis) under m:
 * transform all 8 corners. Column-major m: column c is m[c*4..c*4+2],
 * translation is m[12..14]. */
static void bounds_grow(const float *m, float *mn, float *mx) {
    for (int corner = 0; corner < 8; corner++) {
        float p[3];
        for (int row = 0; row < 3; row++) {
            float acc = m[12 + row];
            for (int col = 0; col < 3; col++) {
                float s = (corner & (1 << col)) ? 0.5f : -0.5f;
                acc += m[col * 4 + row] * s;
            }
            p[row] = acc;
        }
        for (int row = 0; row < 3; row++) {
            if (p[row] < mn[row]) mn[row] = p[row];
            if (p[row] > mx[row]) mx[row] = p[row];
        }
    }
}

static void bounds_init(float *mn, float *mx) {
    for (int i = 0; i < 3; i++) {
        mn[i] = INFINITY;
        mx[i] = -INFINITY;
    }
}

void rt_instances_bounds(RtInstances *a, float *mn, float *mx) {
    bounds_init(mn, mx);
    for (int i = 0; i < a->count; i++)
        bounds_grow(a->items[i].m, mn, mx);
}

/* ---- interference queries (v0.17) ----
 *
 * Pairwise part-level AABB overlap between two instances sets: for
 * every pair (one part from a, one from b) the per-axis overlap
 * length of their AABBs is
 *   depth[axis] = min(max_a, max_b) - max(min_a, min_b)
 * (positive = penetrating on that axis, zero = just touching,
 * negative = separated, magnitude = gap on that axis). A pair
 * interferes iff all three depths are > 0; touching is not
 * interference. The reported pair is the "deepest" one, maximizing
 * the minimum-axis depth (penetration); ties keep the first pair in
 * iteration order, so results are deterministic. The return value
 * is that pair's penetration: > 0 interfering, == 0 touching,
 * < 0 separated (magnitude is the gap along the most-separated
 * axis of the closest pair in this metric, not a Euclidean
 * distance). depth_out receives the deepest pair's per-axis depths.
 * If either set is empty there is no pair: penetration and depths
 * are -inf (an assert penetration <= 0 passes; check counts
 * separately if an empty set would mean a typo'd shape name).
 *
 * AABBs are conservative for rotated parts: two parts whose AABBs
 * overlap may not actually touch (false positive), but parts that
 * do touch always have overlapping AABBs (no false negative).
 * Exact OBB/SAT tests are out of scope for now -- the diagnostic
 * use case (furniture layout) wants candidates with magnitudes,
 * and axis-aligned furniture is exact under AABB.
 *
 * Cost is O(|a| * |b|) pair tests with precomputed part AABBs. */
float rt_instances_overlap(RtInstances *a, RtInstances *b,
                           float *depth_out) {
    for (int i = 0; i < 3; i++) depth_out[i] = -INFINITY;
    if (a->count == 0 || b->count == 0) return -INFINITY;
    /* precompute per-part AABBs: [count][2][3] */
    float *ba = malloc(sizeof(float) * 6 * (size_t)a->count);
    float *bb = malloc(sizeof(float) * 6 * (size_t)b->count);
    for (int i = 0; i < a->count; i++) {
        bounds_init(ba + i * 6, ba + i * 6 + 3);
        bounds_grow(a->items[i].m, ba + i * 6, ba + i * 6 + 3);
    }
    for (int j = 0; j < b->count; j++) {
        bounds_init(bb + j * 6, bb + j * 6 + 3);
        bounds_grow(b->items[j].m, bb + j * 6, bb + j * 6 + 3);
    }
    float best = -INFINITY;
    for (int i = 0; i < a->count; i++) {
        for (int j = 0; j < b->count; j++) {
            float d[3];
            float pen = INFINITY;
            for (int axis = 0; axis < 3; axis++) {
                float lo = ba[i * 6 + axis] > bb[j * 6 + axis]
                               ? ba[i * 6 + axis] : bb[j * 6 + axis];
                float hi = ba[i * 6 + 3 + axis] < bb[j * 6 + 3 + axis]
                               ? ba[i * 6 + 3 + axis]
                               : bb[j * 6 + 3 + axis];
                d[axis] = hi - lo;
                if (d[axis] < pen) pen = d[axis];
            }
            if (pen > best) {
                best = pen;
                for (int axis = 0; axis < 3; axis++)
                    depth_out[axis] = d[axis];
            }
        }
    }
    free(ba);
    free(bb);
    return best;
}


/* ---- splats values (v0.10): procedural 3D Gaussians ---- */

typedef struct {
    float pos[3];
    float cov[6]; /* xx xy xz yy yz zz */
    float opacity;
    float color[3];
} RtSplat;

typedef struct {
    int count;
    int cap; /* see RtInstances.cap */
    RtSplat *items;
} RtSplats;

static RtSplats *splats_alloc(int count) {
    RtSplats *r = arena_alloc(sizeof(RtSplats));
    r->count = count;
    r->cap = count;
    r->items = count ? arena_alloc(sizeof(RtSplat) * (size_t)count) : NULL;
    return r;
}

RtSplats *rt_splats_empty(void) { return splats_alloc(0); }

/* Sigma = L diag(scale^2) L^T, L = upper 3x3 of m (column-major:
 * L[row][col] = m[col*4+row]). The translation part of m is ignored:
 * position is a separate argument. Any L works (rotation, basis,
 * shear); a pure rotation gives the usual oriented ellipsoid. */
RtSplats *rt_splats_one(float px, float py, float pz,
                        float sx, float sy, float sz,
                        const float *m, float opacity,
                        float r, float g, float b) {
    RtSplats *out = splats_alloc(1);
    RtSplat *s = &out->items[0];
    s->pos[0] = px; s->pos[1] = py; s->pos[2] = pz;
    float var[3] = {sx * sx, sy * sy, sz * sz};
    /* cov[row][col] = sum_k L[row][k] var[k] L[col][k] */
    float full[3][3];
    for (int row = 0; row < 3; row++)
        for (int col = 0; col < 3; col++) {
            float acc = 0.0f;
            for (int k = 0; k < 3; k++)
                acc += m[k * 4 + row] * var[k] * m[k * 4 + col];
            full[row][col] = acc;
        }
    s->cov[0] = full[0][0]; s->cov[1] = full[0][1]; s->cov[2] = full[0][2];
    s->cov[3] = full[1][1]; s->cov[4] = full[1][2]; s->cov[5] = full[2][2];
    s->opacity = opacity;
    s->color[0] = r; s->color[1] = g; s->color[2] = b;
    return out;
}

RtSplats *rt_splats_merge(RtSplats *a, RtSplats *b) {
    RtSplats *r = splats_alloc(a->count + b->count);
    if (a->count)
        memcpy(r->items, a->items, sizeof(RtSplat) * (size_t)a->count);
    if (b->count)
        memcpy(r->items + a->count, b->items,
               sizeof(RtSplat) * (size_t)b->count);
    return r;
}

/* See rt_instances_collect_append. */
RtSplats *rt_splats_collect_append(RtSplats *acc, RtSplats *b) {
    int need = acc->count + b->count;
    if (need > acc->cap) {
        int cap = acc->cap ? acc->cap : 16;
        while (cap < need) cap *= 2;
        acc->items = arena_grow(acc->items,
                                sizeof(RtSplat) * (size_t)acc->count,
                                sizeof(RtSplat) * (size_t)cap);
        acc->cap = cap;
    }
    if (b->count)
        memcpy(acc->items + acc->count, b->items,
               sizeof(RtSplat) * (size_t)b->count);
    acc->count = need;
    return acc;
}

/* Exact affine transform: pos' = M pos, Sigma' = A Sigma A^T with
 * A the upper 3x3 of M. Opacity and color are carried unchanged. */
RtSplats *rt_splats_transform(const float *m, RtSplats *a) {
    RtSplats *r = splats_alloc(a->count);
    float A[3][3]; /* A[row][col] */
    for (int row = 0; row < 3; row++)
        for (int col = 0; col < 3; col++)
            A[row][col] = m[col * 4 + row];
    for (int i = 0; i < a->count; i++) {
        const RtSplat *s = &a->items[i];
        RtSplat *o = &r->items[i];
        for (int row = 0; row < 3; row++) {
            float acc = m[12 + row];
            for (int col = 0; col < 3; col++)
                acc += A[row][col] * s->pos[col];
            o->pos[row] = acc;
        }
        float S[3][3] = {{s->cov[0], s->cov[1], s->cov[2]},
                         {s->cov[1], s->cov[3], s->cov[4]},
                         {s->cov[2], s->cov[4], s->cov[5]}};
        float AS[3][3], full[3][3];
        for (int row = 0; row < 3; row++)
            for (int col = 0; col < 3; col++) {
                float acc = 0.0f;
                for (int k = 0; k < 3; k++)
                    acc += A[row][k] * S[k][col];
                AS[row][col] = acc;
            }
        for (int row = 0; row < 3; row++)
            for (int col = 0; col < 3; col++) {
                float acc = 0.0f;
                for (int k = 0; k < 3; k++)
                    acc += AS[row][k] * A[col][k]; /* (A S) A^T */
                full[row][col] = acc;
            }
        o->cov[0] = full[0][0]; o->cov[1] = full[0][1];
        o->cov[2] = full[0][2]; o->cov[3] = full[1][1];
        o->cov[4] = full[1][2]; o->cov[5] = full[2][2];
        o->opacity = s->opacity;
        o->color[0] = s->color[0]; o->color[1] = s->color[1];
        o->color[2] = s->color[2];
    }
    return r;
}

float rt_splats_count(RtSplats *a) { return (float)a->count; }

/* Bounds: position +- 3 sigma per axis. Empty set: +inf / -inf. */
void rt_splats_bounds(RtSplats *a, float *mn, float *mx) {
    bounds_init(mn, mx);
    static const int diag[3] = {0, 3, 5};
    for (int i = 0; i < a->count; i++) {
        const RtSplat *s = &a->items[i];
        for (int axis = 0; axis < 3; axis++) {
            float ext = 3.0f * sqrtf(fmaxf(s->cov[diag[axis]], 0.0f));
            if (s->pos[axis] - ext < mn[axis]) mn[axis] = s->pos[axis] - ext;
            if (s->pos[axis] + ext > mx[axis]) mx[axis] = s->pos[axis] + ext;
        }
    }
}

/* Emitted-splat record (for --summary): count + bounds only. */
static int emitted_splats = 0;
static float splat_mn[3], splat_mx[3];

void rt_splats_emit(RtSplats *a) {
    for (int i = 0; !values_only && i < a->count; i++) {
        const RtSplat *s = &a->items[i];
        printf("splat %.9g %.9g %.9g %.9g %.9g %.9g %.9g %.9g %.9g "
               "%.9g %.9g %.9g %.9g\n",
               (double)s->pos[0], (double)s->pos[1], (double)s->pos[2],
               (double)s->cov[0], (double)s->cov[1], (double)s->cov[2],
               (double)s->cov[3], (double)s->cov[4], (double)s->cov[5],
               (double)s->opacity,
               (double)s->color[0], (double)s->color[1],
               (double)s->color[2]);
    }
    if (a->count) {
        float mn[3], mx[3];
        rt_splats_bounds(a, mn, mx);
        if (emitted_splats == 0) {
            bounds_init(splat_mn, splat_mx);
        }
        for (int axis = 0; axis < 3; axis++) {
            if (mn[axis] < splat_mn[axis]) splat_mn[axis] = mn[axis];
            if (mx[axis] > splat_mx[axis]) splat_mx[axis] = mx[axis];
        }
        emitted_splats += a->count;
    }
}


/* ---- array values (v0.27): immutable f32/vec3/mat4 lists
 * (quat elements v1.16) ---- */

typedef struct {
    int count;
    int cap;         /* see RtInstances.cap */
    int elem_floats; /* 1 = f32, 3 = vec3, 16 = mat4, 4 = quat */
    float *data;     /* count * elem_floats packed floats */
} RtArray;

static RtArray *array_alloc(int count, int elem_floats) {
    RtArray *a = arena_alloc(sizeof(RtArray));
    a->count = count;
    a->cap = count;
    a->elem_floats = elem_floats;
    a->data = count ? arena_alloc(sizeof(float) * (size_t)count *
                                  (size_t)elem_floats)
                    : NULL;
    return a;
}

RtArray *rt_array_empty(int elem_floats) {
    return array_alloc(0, elem_floats);
}

RtArray *rt_array_from(const float *buf, int count, int elem_floats) {
    RtArray *a = array_alloc(count, elem_floats);
    if (count)
        memcpy(a->data, buf,
               sizeof(float) * (size_t)count * (size_t)elem_floats);
    return a;
}

RtArray *rt_array_concat(RtArray *a, RtArray *b) {
    RtArray *r = array_alloc(a->count + b->count, a->elem_floats);
    if (a->count)
        memcpy(r->data, a->data,
               sizeof(float) * (size_t)a->count *
                   (size_t)a->elem_floats);
    if (b->count)
        memcpy(r->data + (size_t)a->count * (size_t)a->elem_floats,
               b->data,
               sizeof(float) * (size_t)b->count *
                   (size_t)b->elem_floats);
    return r;
}

RtArray *rt_array_append(RtArray *a, const float *elem) {
    RtArray *r = array_alloc(a->count + 1, a->elem_floats);
    if (a->count)
        memcpy(r->data, a->data,
               sizeof(float) * (size_t)a->count *
                   (size_t)a->elem_floats);
    memcpy(r->data + (size_t)a->count * (size_t)a->elem_floats, elem,
           sizeof(float) * (size_t)a->elem_floats);
    return r;
}

/* Collect accumulation for arrays: see
 * rt_instances_collect_append. rt_array_append above stays the
 * value-semantics append used by the language-level operation. */
RtArray *rt_array_collect_append(RtArray *acc, const float *elem) {
    if (acc->count == acc->cap) {
        int cap = acc->cap ? acc->cap * 2 : 16;
        acc->data = arena_grow(acc->data,
                               sizeof(float) * (size_t)acc->count *
                                   (size_t)acc->elem_floats,
                               sizeof(float) * (size_t)cap *
                                   (size_t)acc->elem_floats);
        acc->cap = cap;
    }
    memcpy(acc->data + (size_t)acc->count * (size_t)acc->elem_floats,
           elem, sizeof(float) * (size_t)acc->elem_floats);
    acc->count++;
    return acc;
}

float rt_array_len(RtArray *a) { return (float)a->count; }

void rt_array_get_i32(RtArray *a, int index, float *out) {
    if (index < 0 || index >= a->count) {
        fflush(stdout);
        fprintf(stderr,
                "error: array index %d out of range "
                "for array of length %d\n",
                index, a->count);
        exit(1);
    }
    memcpy(out, a->data + (size_t)index * (size_t)a->elem_floats,
           sizeof(float) * (size_t)a->elem_floats);
}

void rt_array_get(RtArray *a, float index, float *out) {
    long i = lroundf(index);
    if (!(index == index) || i < 0 || i >= a->count) {
        fflush(stdout);
        fprintf(stderr,
                "error: array index %.9g (rounded %ld) out of range "
                "for array of length %d\n",
                (double)index, i, a->count);
        exit(1);
    }
    memcpy(out, a->data + (size_t)i * (size_t)a->elem_floats,
           sizeof(float) * (size_t)a->elem_floats);
}

/* Array serialization (v0.45): the byte form used by the fold
 * checkpoint cache and by the per-step state copy that lets the
 * arena generation pop. Format: i32 count, then count *
 * elem_floats packed floats verbatim (i32[] bit patterns ride
 * along unchanged). The element type is known statically at the
 * call site, so elem_floats is not stored. rt_array_read with
 * scratch=1 allocates the array with malloc (fold state held
 * between steps, freed by rt_array_scratch_free); scratch=0
 * allocates in the arena (a value escaping into the scene). */
long long rt_array_serialized_size(RtArray *a) {
    return 4 + (long long)sizeof(float) * a->count * a->elem_floats;
}

long long rt_array_write(RtArray *a, unsigned char *dst) {
    memcpy(dst, &a->count, 4);
    if (a->count)
        memcpy(dst + 4, a->data,
               sizeof(float) * (size_t)a->count *
                   (size_t)a->elem_floats);
    return rt_array_serialized_size(a);
}

RtArray *rt_array_read(const unsigned char *src, int elem_floats,
                       long long *bytes_out, int scratch) {
    int count;
    memcpy(&count, src, 4);
    if (count < 0) count = 0; /* corrupt cache bytes: empty, and
                               * the length check upstream will
                               * treat the entry as a miss */
    RtArray *a = scratch ? xmalloc(sizeof(RtArray))
                         : arena_alloc(sizeof(RtArray));
    a->count = count;
    a->cap = count;
    a->elem_floats = elem_floats;
    size_t bytes = sizeof(float) * (size_t)count * (size_t)elem_floats;
    a->data = count ? (scratch ? xmalloc(bytes) : arena_alloc(bytes))
                    : NULL;
    if (count) memcpy(a->data, src + 4, bytes);
    *bytes_out = 4 + (long long)bytes;
    return a;
}

void rt_array_scratch_free(RtArray *a) {
    if (!a) return;
    free(a->data);
    free(a);
}

/* ---- grid self-collision separation (v0.54) ----
 *
 * vec3_array_separate(pos, cols, rows, min_dist) returns Jacobi
 * correction vectors for a row-major grid of points (a cloth):
 * every pair of points that is not a topological neighbor
 * (|dc| <= 1 and |dr| <= 1 -- the structural/shear ring, whose
 * spacing the distance constraints already own) and is closer
 * than min_dist contributes half the overlap along the pair
 * axis to each point, averaged over the point's contact count
 * like the structural Jacobi average in lib/cloth.scene. The
 * corrections are computed from one snapshot, so adding them is
 * order-independent; pairs are processed in increasing index
 * order, so the float summation order (and hence the result) is
 * deterministic. min_dist <= 0 returns all-zero corrections.
 *
 * Near pairs are found with a spatial hash (cell = min_dist,
 * half-stencil neighbor cells), so the cost is ~O(N) for
 * bounded density instead of O(N^2) all-pairs; the hash tables
 * are scratch (one malloc/free), only the correction array is
 * a value.
 * Coincident points have no pair axis: they are pushed apart
 * along a deterministic axis chosen from the index pair.
 *
 * vec3_array_min_separation(pos, cols, rows, cap) is the
 * diagnostic companion: the smallest distance among
 * non-neighbor pairs, searched only up to cap -- it returns cap
 * when no pair is closer, so ">= cap" is the strongest claim it
 * can make. That keeps it on the same spatial hash instead of
 * an O(N^2) exact minimum. */

static int grid_topological_neighbor(int dc, int dr) {
    if (dc < 0) dc = -dc;
    if (dr < 0) dr = -dr;
    return dc <= 1 && dr <= 1;
}

typedef struct {
    int n;
    int table_size; /* power of two */
    int *head;      /* table_size chain heads, -1 = empty */
    int *next;      /* n chain links */
    int *cx, *cy, *cz;
    int *pc, *pr;   /* grid column / row per point */
    int *block;     /* the one scratch allocation behind the above */
} GridHash;

static unsigned grid_cell_hash(int x, int y, int z) {
    return (unsigned)x * 73856093u ^ (unsigned)y * 19349663u ^
           (unsigned)z * 83492791u;
}

static void grid_hash_build(GridHash *g, const float *pos, int n,
                            int cols, float cell) {
    g->n = n;
    g->table_size = 16;
    while (g->table_size < 2 * n) g->table_size *= 2;
    /* one scratch allocation for all five arrays: this runs
     * every projection iteration, so malloc count matters */
    g->block = xmalloc(sizeof(int) *
                       (size_t)(g->table_size + 6 * (n ? n : 1)));
    g->head = g->block;
    g->next = g->head + g->table_size;
    g->cx = g->next + (n ? n : 1);
    g->cy = g->cx + (n ? n : 1);
    g->cz = g->cy + (n ? n : 1);
    g->pc = g->cz + (n ? n : 1);
    g->pr = g->pc + (n ? n : 1);
    for (int b = 0; b < g->table_size; b++) g->head[b] = -1;
    for (int i = 0; i < n; i++) {
        g->pc[i] = i % cols;
        g->pr[i] = i / cols;
        g->cx[i] = (int)floorf(pos[3 * i] / cell);
        g->cy[i] = (int)floorf(pos[3 * i + 1] / cell);
        g->cz[i] = (int)floorf(pos[3 * i + 2] / cell);
        unsigned b = grid_cell_hash(g->cx[i], g->cy[i], g->cz[i]) &
                     (unsigned)(g->table_size - 1);
        g->next[i] = g->head[b];
        g->head[b] = i;
    }
}

static void grid_hash_free(GridHash *g) { free(g->block); }

/* Candidate partners for point i: non-neighbors in i's cell
 * (j > i there) and the 13 forward neighbor cells (half
 * stencil: dz = 1, or dz = 0 and dy = 1, or dz = dy = 0 and
 * dx = 1), so each unordered pair is found exactly once, by
 * the point in the backward cell. Sorted ascending. *buf /
 * *cap are a growable scratch buffer owned by the caller. */
static int grid_candidates(GridHash *g, int i,
                           int **buf, int *cap) {
    int found = 0;
    for (int dz = 0; dz <= 1; dz++)
        for (int dy = -1; dy <= 1; dy++)
            for (int dx = -1; dx <= 1; dx++) {
                if (dz == 0 && dy < 0) continue;
                if (dz == 0 && dy == 0 && dx < 0) continue;
                int own = dz == 0 && dy == 0 && dx == 0;
                int cx = g->cx[i] + dx;
                int cy = g->cy[i] + dy;
                int cz = g->cz[i] + dz;
                unsigned b = grid_cell_hash(cx, cy, cz) &
                             (unsigned)(g->table_size - 1);
                for (int j = g->head[b]; j >= 0; j = g->next[j]) {
                    if (own ? j <= i : j == i) continue;
                    if (g->cx[j] != cx || g->cy[j] != cy ||
                        g->cz[j] != cz)
                        continue;
                    if (grid_topological_neighbor(
                            g->pc[i] - g->pc[j],
                            g->pr[i] - g->pr[j]))
                        continue;
                    if (found == *cap) {
                        *cap = *cap ? *cap * 2 : 32;
                        *buf = realloc(*buf,
                                       sizeof(int) * (size_t)*cap);
                        if (!*buf) {
                            fflush(stdout);
                            fprintf(stderr,
                                    "error: out of memory "
                                    "(grid candidates)\n");
                            exit(1);
                        }
                    }
                    (*buf)[found++] = j;
                }
            }
    /* insertion sort: candidate lists are short, and ascending
     * order fixes the float summation order */
    for (int a = 1; a < found; a++) {
        int v = (*buf)[a], b = a - 1;
        while (b >= 0 && (*buf)[b] > v) {
            (*buf)[b + 1] = (*buf)[b];
            b--;
        }
        (*buf)[b + 1] = v;
    }
    return found;
}

static void grid_check_shape(const char *what, RtArray *pos,
                             int cols, int rows) {
    if (cols < 1 || rows < 1 || pos->count != cols * rows) {
        fflush(stdout);
        fprintf(stderr,
                "error: %s needs cols*rows positions, got "
                "cols %d, rows %d, %d positions\n",
                what, cols, rows, pos->count);
        exit(1);
    }
}

RtArray *rt_vec3_array_separate(RtArray *pos, int cols, int rows,
                                float min_dist) {
    grid_check_shape("vec3_array_separate", pos, cols, rows);
    RtArray *out = array_alloc(pos->count, 3);
    if (pos->count)
        memset(out->data, 0,
               sizeof(float) * 3 * (size_t)pos->count);
    if (min_dist <= 0.0f || pos->count == 0) return out;
    GridHash g;
    grid_hash_build(&g, pos->data, pos->count, cols, min_dist);
    int *counts = xmalloc(sizeof(int) * (size_t)pos->count);
    memset(counts, 0, sizeof(int) * (size_t)pos->count);
    int *buf = NULL, cap = 0;
    float limit2 = min_dist * min_dist;
    for (int i = 0; i < pos->count; i++) {
        int found = grid_candidates(&g, i, &buf, &cap);
        const float *pi = pos->data + 3 * i;
        for (int k = 0; k < found; k++) {
            int j = buf[k];
            const float *pj = pos->data + 3 * j;
            float d[3] = {pj[0] - pi[0], pj[1] - pi[1],
                          pj[2] - pi[2]};
            float dist2 = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
            if (dist2 >= limit2) continue;
            float push[3];
            float dist = sqrtf(dist2);
            if (dist > 1e-9f) {
                float s = 0.5f * (min_dist - dist) / dist;
                push[0] = d[0] * s;
                push[1] = d[1] * s;
                push[2] = d[2] * s;
            } else {
                /* coincident: no pair axis, use a deterministic
                 * one from the index pair */
                push[0] = push[1] = push[2] = 0.0f;
                push[(i + j) % 3] = 0.5f * min_dist;
            }
            for (int a = 0; a < 3; a++) {
                out->data[3 * i + a] -= push[a];
                out->data[3 * j + a] += push[a];
            }
            counts[i]++;
            counts[j]++;
        }
    }
    for (int i = 0; i < pos->count; i++) {
        if (counts[i] > 1)
            for (int a = 0; a < 3; a++)
                out->data[3 * i + a] /= (float)counts[i];
    }
    free(buf);
    free(counts);
    grid_hash_free(&g);
    return out;
}

/* vec3_array_separate_surface(pos, cols, rows, min_dist) ->
 * corrections vec3[] (v0.92): point-triangle companion to
 * vec3_array_separate. Particle-particle separation alone
 * lets a layer sink between the other layer's particles: once
 * it has slid sideways by ~min_dist, every particle pair is
 * satisfied while the sheet surface has been crossed (the
 * folded-sheet drop reproduced this at drop heights >= 0.5 m
 * with thickness 0.02). Here every particle is also kept
 * min_dist away from the grid triangles themselves (the same
 * triangulation geometry_grid emits), excluding triangles
 * that touch the particle's topological neighborhood
 * (|dc| <= 2, |dr| <= 2 for any vertex -- wider than the
 * particle-pair ring, because a bent sheet's own surface
 * two cells away is legitimately within min_dist of the
 * particle; contacts across a fold are topologically far
 * and still caught). A contact pushes the particle by half the overlap
 * along (particle - closest point) and the triangle vertices
 * by the opposite half distributed by barycentric weights,
 * Jacobi-averaged over each point's contact count like
 * vec3_array_separate; pairs are processed in (particle,
 * triangle) index order, so the summation order is
 * deterministic. A particle exactly on the surface has no
 * push direction from the closest point and is pushed along
 * the triangle normal (winding side). min_dist <= 0 gives
 * all-zero corrections.
 *
 * Broadphase: triangles are hashed by the cells their AABB,
 * expanded by min_dist, overlaps; the cell size is
 * max(min_dist, largest triangle AABB extent), so each
 * triangle lands in at most a few dozen cells and a particle
 * query reads exactly one cell. That keeps the cost ~O(N)
 * for bounded density even when the grid spacing is much
 * larger than min_dist (the case that matters: spacing
 * 0.1 m, thickness 0.02 m). Edge-edge contacts are not
 * handled; with the substep bound in lib/cloth.scene (per-
 * substep displacement <= thickness / 4, so a particle cannot
 * jump over the 2 * thickness capture zone around a triangle
 * in one substep) point-triangle separation is what stops
 * the observed tunneling. */

/* Closest point on triangle abc to p; barycentric weights of
 * the closest point in w[3]. Standard region tests
 * (Ericson, Real-Time Collision Detection). */
static void tri_closest(const float *a, const float *b,
                        const float *c, const float *p,
                        float *closest, float *w) {
    float ab[3], ac[3], ap[3];
    for (int k = 0; k < 3; k++) {
        ab[k] = b[k] - a[k];
        ac[k] = c[k] - a[k];
        ap[k] = p[k] - a[k];
    }
    float d1 = ab[0] * ap[0] + ab[1] * ap[1] + ab[2] * ap[2];
    float d2 = ac[0] * ap[0] + ac[1] * ap[1] + ac[2] * ap[2];
    if (d1 <= 0.0f && d2 <= 0.0f) {
        for (int k = 0; k < 3; k++) closest[k] = a[k];
        w[0] = 1.0f; w[1] = 0.0f; w[2] = 0.0f;
        return;
    }
    float bp[3];
    for (int k = 0; k < 3; k++) bp[k] = p[k] - b[k];
    float d3 = ab[0] * bp[0] + ab[1] * bp[1] + ab[2] * bp[2];
    float d4 = ac[0] * bp[0] + ac[1] * bp[1] + ac[2] * bp[2];
    if (d3 >= 0.0f && d4 <= d3) {
        for (int k = 0; k < 3; k++) closest[k] = b[k];
        w[0] = 0.0f; w[1] = 1.0f; w[2] = 0.0f;
        return;
    }
    float vc = d1 * d4 - d3 * d2;
    if (vc <= 0.0f && d1 >= 0.0f && d3 <= 0.0f) {
        float v = d1 / (d1 - d3);
        for (int k = 0; k < 3; k++) closest[k] = a[k] + v * ab[k];
        w[0] = 1.0f - v; w[1] = v; w[2] = 0.0f;
        return;
    }
    float cp[3];
    for (int k = 0; k < 3; k++) cp[k] = p[k] - c[k];
    float d5 = ab[0] * cp[0] + ab[1] * cp[1] + ab[2] * cp[2];
    float d6 = ac[0] * cp[0] + ac[1] * cp[1] + ac[2] * cp[2];
    if (d6 >= 0.0f && d5 <= d6) {
        for (int k = 0; k < 3; k++) closest[k] = c[k];
        w[0] = 0.0f; w[1] = 0.0f; w[2] = 1.0f;
        return;
    }
    float vb = d5 * d2 - d1 * d6;
    if (vb <= 0.0f && d2 >= 0.0f && d6 <= 0.0f) {
        float v = d2 / (d2 - d6);
        for (int k = 0; k < 3; k++) closest[k] = a[k] + v * ac[k];
        w[0] = 1.0f - v; w[1] = 0.0f; w[2] = v;
        return;
    }
    float va = d3 * d6 - d5 * d4;
    if (va <= 0.0f && (d4 - d3) >= 0.0f && (d5 - d6) >= 0.0f) {
        float v = (d4 - d3) / ((d4 - d3) + (d5 - d6));
        for (int k = 0; k < 3; k++)
            closest[k] = b[k] + v * (c[k] - b[k]);
        w[0] = 0.0f; w[1] = 1.0f - v; w[2] = v;
        return;
    }
    float denom = 1.0f / (va + vb + vc);
    float v = vb * denom;
    float u = vc * denom;
    for (int k = 0; k < 3; k++)
        closest[k] = a[k] + ab[k] * v + ac[k] * u;
    w[0] = 1.0f - v - u; w[1] = v; w[2] = u;
}

typedef struct {
    int tri;       /* triangle index */
    int cx, cy, cz;
    int next;
} TriEntry;

RtArray *rt_vec3_array_separate_surface(RtArray *pos, int cols,
                                        int rows,
                                        float min_dist) {
    grid_check_shape("vec3_array_separate_surface", pos, cols,
                     rows);
    RtArray *out = array_alloc(pos->count, 3);
    if (pos->count)
        memset(out->data, 0,
               sizeof(float) * 3 * (size_t)pos->count);
    if (min_dist <= 0.0f || pos->count == 0 || cols < 2 ||
        rows < 2)
        return out;
    int ntri = 2 * (cols - 1) * (rows - 1);
    /* triangle vertex indices, geometry_grid triangulation */
    int *tris = xmalloc(sizeof(int) * 3 * (size_t)ntri);
    float max_extent = 0.0f;
    int t = 0;
    for (int r = 0; r + 1 < rows; r++)
        for (int c = 0; c + 1 < cols; c++) {
            int i = r * cols + c;
            tris[3 * t] = i;
            tris[3 * t + 1] = i + cols;
            tris[3 * t + 2] = i + 1;
            t++;
            tris[3 * t] = i + 1;
            tris[3 * t + 1] = i + cols;
            tris[3 * t + 2] = i + cols + 1;
            t++;
        }
    float *aabb = xmalloc(sizeof(float) * 6 * (size_t)ntri);
    for (int k = 0; k < ntri; k++) {
        for (int a = 0; a < 3; a++) {
            float lo = pos->data[3 * tris[3 * k] + a];
            float hi = lo;
            for (int v = 1; v < 3; v++) {
                float x = pos->data[3 * tris[3 * k + v] + a];
                if (x < lo) lo = x;
                if (x > hi) hi = x;
            }
            aabb[6 * k + a] = lo;
            aabb[6 * k + 3 + a] = hi;
            if (hi - lo > max_extent) max_extent = hi - lo;
        }
    }
    float cell = max_extent > min_dist ? max_extent : min_dist;
    int table_size = 16;
    while (table_size < 2 * ntri) table_size *= 2;
    int *head = xmalloc(sizeof(int) * (size_t)table_size);
    for (int b = 0; b < table_size; b++) head[b] = -1;
    TriEntry *entries = NULL;
    int nentries = 0, entries_cap = 0;
    for (int k = 0; k < ntri; k++) {
        int clo[3], chi[3];
        for (int a = 0; a < 3; a++) {
            clo[a] = (int)floorf(
                (aabb[6 * k + a] - min_dist) / cell);
            chi[a] = (int)floorf(
                (aabb[6 * k + 3 + a] + min_dist) / cell);
        }
        for (int cz = clo[2]; cz <= chi[2]; cz++)
            for (int cy = clo[1]; cy <= chi[1]; cy++)
                for (int cx = clo[0]; cx <= chi[0]; cx++) {
                    if (nentries == entries_cap) {
                        entries_cap = entries_cap
                                          ? entries_cap * 2
                                          : 256;
                        entries = realloc(
                            entries,
                            sizeof(TriEntry) *
                                (size_t)entries_cap);
                        if (!entries) {
                            fflush(stdout);
                            fprintf(stderr,
                                    "error: out of memory "
                                    "(surface entries)\n");
                            exit(1);
                        }
                    }
                    unsigned b = grid_cell_hash(cx, cy, cz) &
                                 (unsigned)(table_size - 1);
                    entries[nentries].tri = k;
                    entries[nentries].cx = cx;
                    entries[nentries].cy = cy;
                    entries[nentries].cz = cz;
                    entries[nentries].next = head[b];
                    head[b] = nentries;
                    nentries++;
                }
    }
    int *counts = xmalloc(sizeof(int) * (size_t)pos->count);
    memset(counts, 0, sizeof(int) * (size_t)pos->count);
    int *buf = NULL, buf_cap = 0;
    float limit2 = min_dist * min_dist;
    for (int i = 0; i < pos->count; i++) {
        const float *pi = pos->data + 3 * i;
        int cx = (int)floorf(pi[0] / cell);
        int cy = (int)floorf(pi[1] / cell);
        int cz = (int)floorf(pi[2] / cell);
        unsigned b = grid_cell_hash(cx, cy, cz) &
                     (unsigned)(table_size - 1);
        int pc = i % cols, pr = i / cols;
        int found = 0;
        for (int e = head[b]; e >= 0; e = entries[e].next) {
            if (entries[e].cx != cx || entries[e].cy != cy ||
                entries[e].cz != cz)
                continue;
            /* cheap rejects before the sort + closest point:
             * own patch, and outside the expanded AABB (most
             * hash candidates in a dense stack) */
            int tri0 = entries[e].tri;
            int own0 = 0;
            for (int v = 0; v < 3; v++) {
                int vtx0 = tris[3 * tri0 + v];
                int dc0 = pc - vtx0 % cols;
                int dr0 = pr - vtx0 / cols;
                if (dc0 < 0) dc0 = -dc0;
                if (dr0 < 0) dr0 = -dr0;
                /* wider than the particle-pair ring: a bent
                 * sheet's own surface two cells away is
                 * legitimately within thickness of the
                 * particle (chord vs arc), and pushing on it
                 * damps flutter; layer contacts across a fold
                 * are topologically far and still caught */
                if (dc0 <= 2 && dr0 <= 2) own0 = 1;
            }
            if (own0) continue;
            if (pi[0] < aabb[6 * tri0] - min_dist ||
                pi[0] > aabb[6 * tri0 + 3] + min_dist ||
                pi[1] < aabb[6 * tri0 + 1] - min_dist ||
                pi[1] > aabb[6 * tri0 + 4] + min_dist ||
                pi[2] < aabb[6 * tri0 + 2] - min_dist ||
                pi[2] > aabb[6 * tri0 + 5] + min_dist)
                continue;
            if (found == buf_cap) {
                buf_cap = buf_cap ? buf_cap * 2 : 32;
                buf = realloc(buf,
                              sizeof(int) * (size_t)buf_cap);
                if (!buf) {
                    fflush(stdout);
                    fprintf(stderr,
                            "error: out of memory "
                            "(surface candidates)\n");
                    exit(1);
                }
            }
            buf[found++] = entries[e].tri;
        }
        for (int a = 1; a < found; a++) {
            int v = buf[a], bb = a - 1;
            while (bb >= 0 && buf[bb] > v) {
                buf[bb + 1] = buf[bb];
                bb--;
            }
            buf[bb + 1] = v;
        }
        for (int k = 0; k < found; k++) {
            int tri = buf[k];
            int vtx[3] = {tris[3 * tri], tris[3 * tri + 1],
                          tris[3 * tri + 2]};
            int own = 0;
            for (int v = 0; v < 3; v++) {
                int dc1 = pc - vtx[v] % cols;
                int dr1 = pr - vtx[v] / cols;
                if (dc1 < 0) dc1 = -dc1;
                if (dr1 < 0) dr1 = -dr1;
                if (dc1 <= 2 && dr1 <= 2) own = 1;
            }
            if (own) continue;
            const float *pa = pos->data + 3 * vtx[0];
            const float *pb = pos->data + 3 * vtx[1];
            const float *pcc = pos->data + 3 * vtx[2];
            float closest[3], w[3];
            tri_closest(pa, pb, pcc, pi, closest, w);
            float d[3] = {pi[0] - closest[0],
                          pi[1] - closest[1],
                          pi[2] - closest[2]};
            float dist2 = d[0] * d[0] + d[1] * d[1] +
                          d[2] * d[2];
            if (dist2 >= limit2) continue;
            float push[3];
            float dist = sqrtf(dist2);
            if (dist > 1e-9f) {
                float s = 0.5f * (min_dist - dist) / dist;
                push[0] = d[0] * s;
                push[1] = d[1] * s;
                push[2] = d[2] * s;
            } else {
                /* on the surface: push along the winding
                 * normal; a degenerate triangle gives up */
                float ab[3], ac[3];
                for (int a = 0; a < 3; a++) {
                    ab[a] = pb[a] - pa[a];
                    ac[a] = pcc[a] - pa[a];
                }
                float n[3] = {ab[1] * ac[2] - ab[2] * ac[1],
                              ab[2] * ac[0] - ab[0] * ac[2],
                              ab[0] * ac[1] - ab[1] * ac[0]};
                float nl = sqrtf(n[0] * n[0] + n[1] * n[1] +
                                 n[2] * n[2]);
                if (nl <= 1e-12f) continue;
                float s = 0.5f * min_dist / nl;
                push[0] = n[0] * s;
                push[1] = n[1] * s;
                push[2] = n[2] * s;
            }
            for (int a = 0; a < 3; a++)
                out->data[3 * i + a] += push[a];
            counts[i]++;
            for (int v = 0; v < 3; v++) {
                if (w[v] <= 0.0f) continue;
                for (int a = 0; a < 3; a++)
                    out->data[3 * vtx[v] + a] -= push[a] * w[v];
                counts[vtx[v]]++;
            }
        }
    }
    for (int i = 0; i < pos->count; i++) {
        if (counts[i] > 1)
            for (int a = 0; a < 3; a++)
                out->data[3 * i + a] /= (float)counts[i];
    }
    free(buf);
    free(counts);
    free(entries);
    free(head);
    free(aabb);
    free(tris);
    return out;
}

float rt_vec3_array_min_separation(RtArray *pos, int cols,
                                   int rows, float cap) {
    grid_check_shape("vec3_array_min_separation", pos, cols, rows);
    if (cap <= 0.0f || pos->count == 0) return cap;
    GridHash g;
    grid_hash_build(&g, pos->data, pos->count, cols, cap);
    float best = cap;
    int *buf = NULL, buf_cap = 0;
    for (int i = 0; i < pos->count; i++) {
        int found = grid_candidates(&g, i, &buf, &buf_cap);
        const float *pi = pos->data + 3 * i;
        for (int k = 0; k < found; k++) {
            const float *pj = pos->data + 3 * buf[k];
            float dx = pj[0] - pi[0];
            float dy = pj[1] - pi[1];
            float dz = pj[2] - pi[2];
            float dist = sqrtf(dx * dx + dy * dy + dz * dz);
            if (dist < best) best = dist;
        }
    }
    free(buf);
    grid_hash_free(&g);
    return best;
}

/* vec3_array_self_friction(pos, prev, cols, rows, contact_dist,
 * coeff) -> prev corrections vec3[] (v0.81): velocity-level
 * self-friction between cloth layers. For every non-neighbor
 * pair closer than contact_dist, the relative step displacement
 * (disp = pos - prev, the implicit velocity * dt) is split into
 * normal and tangential parts along the pair axis, and each
 * point's displacement is moved halfway toward the other's by
 * coeff of the tangential difference -- coeff 1 removes the
 * relative tangential motion of an isolated pair entirely
 * (layers stick), coeff 0 is no friction. The returned array
 * holds corrections to add to prev (prev' = pos - disp'), so
 * positions and the separation guarantee are untouched, the
 * same velocity-edit shape as the sphere/floor friction in
 * lib/cloth.scene. Corrections are Jacobi: computed from one
 * snapshot, averaged over each point's contact count, pairs in
 * increasing index order -- deterministic and momentum
 * conserving per pair (equal and opposite) before averaging.
 * coeff is clamped to [0, 1]; coeff <= 0 or contact_dist <= 0
 * gives all-zero corrections. Coincident points have no pair
 * axis and are skipped (separation owns pushing them apart). */
RtArray *rt_vec3_array_self_friction(RtArray *pos, RtArray *prev,
                                     int cols, int rows,
                                     float contact_dist,
                                     float coeff) {
    grid_check_shape("vec3_array_self_friction", pos, cols, rows);
    grid_check_shape("vec3_array_self_friction", prev, cols, rows);
    RtArray *out = array_alloc(pos->count, 3);
    if (pos->count)
        memset(out->data, 0,
               sizeof(float) * 3 * (size_t)pos->count);
    if (contact_dist <= 0.0f || coeff <= 0.0f || pos->count == 0)
        return out;
    if (coeff > 1.0f) coeff = 1.0f;
    GridHash g;
    grid_hash_build(&g, pos->data, pos->count, cols, contact_dist);
    int *counts = xmalloc(sizeof(int) * (size_t)pos->count);
    memset(counts, 0, sizeof(int) * (size_t)pos->count);
    int *buf = NULL, cap = 0;
    float limit2 = contact_dist * contact_dist;
    for (int i = 0; i < pos->count; i++) {
        int found = grid_candidates(&g, i, &buf, &cap);
        const float *pi = pos->data + 3 * i;
        const float *qi = prev->data + 3 * i;
        float di[3] = {pi[0] - qi[0], pi[1] - qi[1], pi[2] - qi[2]};
        for (int k = 0; k < found; k++) {
            int j = buf[k];
            const float *pj = pos->data + 3 * j;
            const float *qj = prev->data + 3 * j;
            float d[3] = {pj[0] - pi[0], pj[1] - pi[1],
                          pj[2] - pi[2]};
            float dist2 = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
            if (dist2 >= limit2 || dist2 <= 1e-18f) continue;
            float dist = sqrtf(dist2);
            float n[3] = {d[0] / dist, d[1] / dist, d[2] / dist};
            float rel[3] = {(pj[0] - qj[0]) - di[0],
                            (pj[1] - qj[1]) - di[1],
                            (pj[2] - qj[2]) - di[2]};
            float rn = rel[0] * n[0] + rel[1] * n[1] +
                       rel[2] * n[2];
            /* delta_disp_i = +0.5*coeff*tangential(rel), so the
             * prev correction is its negation; j gets the exact
             * opposite (momentum conserving) */
            for (int a = 0; a < 3; a++) {
                float corr =
                    -0.5f * coeff * (rel[a] - rn * n[a]);
                out->data[3 * i + a] += corr;
                out->data[3 * j + a] -= corr;
            }
            counts[i]++;
            counts[j]++;
        }
    }
    for (int i = 0; i < pos->count; i++) {
        if (counts[i] > 1)
            for (int a = 0; a < 3; a++)
                out->data[3 * i + a] /= (float)counts[i];
    }
    free(buf);
    free(counts);
    grid_hash_free(&g);
    return out;
}

/* ---- keyframe curves (v0.28, Catmull-Rom v0.40) ----
 *
 * keyframe_f32 / keyframe_vec3 / keyframe_mat4 take a times array
 * (f32[], non-decreasing) and a values array of the same length,
 * plus the evaluation time t (the scene's explicit time input, or
 * any f32). The mode argument selects the interpolation:
 *   0 plain:   linear per segment (constant velocity per segment,
 *              velocity jumps at keys)
 *   1 _smooth: segment parameter eased with smoothstep
 *              (u*u*(3-2u)), so velocity is zero at every key
 *   2 _catmull: Catmull-Rom tangent interpolation. Each key gets
 *              a tangent (velocity w.r.t. t) from the finite
 *              difference of its neighbors,
 *              m_i = (v_{i+1} - v_{i-1}) / (t_{i+1} - t_{i-1}),
 *              and the segment is the cubic Hermite curve through
 *              the end keys with those tangents. The curve passes
 *              through every key with continuous velocity (C1 in
 *              t, also for non-uniform key times; uniform times
 *              reduce to the classic Catmull-Rom spline). The
 *              parameter is time itself, so chordal/centripetal
 *              reparameterization (which warps the timing the
 *              author specified) is not used. End keys get the
 *              one-sided secant tangent, so with two keys the
 *              curve is exactly linear. Catmull-Rom overshoots:
 *              values can pass beyond the neighboring key values
 *              (that is what flowing through a key means); scale
 *              components of mat4 keys can likewise overshoot.
 *              Phantom keys outside the evaluated range (extra
 *              keys before/after) shape the end tangents when the
 *              one-sided secant is not wanted.
 * mat4 keys are decomposed into translation / rotation / scale;
 * translation and scale follow the mode's curve and rotation is
 * slerped via quaternions (exposed to authors as the quat type
 * since v1.04, same helpers). For _catmull the rotation is
 * a spherical Bezier whose control points come from angular
 * velocity tangents estimated like the scalar ones (central
 * difference of log maps at each key; see quat_angular_velocity),
 * so angular velocity is continuous across keys too. Shear in a
 * key matrix is not represented by the decomposition and is
 * dropped, even exactly at a key.
 *
 * Out-of-range times clamp to the end values (hold). Looping or
 * extrapolation is the author's explicit choice: wrap t with mod
 * (or scale/shift it) before the call. Duplicate key times are a
 * step: at the duplicated time the later key wins. For _catmull
 * a tangent never looks across a zero-length gap (the side with
 * the duplicate is ignored, falling back to the other side's
 * secant), so a step does not contaminate neighboring segments
 * with overshoot. Invalid data (empty arrays, length mismatch,
 * decreasing times, NaN t) is a runtime error, never a silent
 * fallback -- same policy as array indexing.
 */

static void keyframe_error(const char *what, const char *msg) {
    fflush(stdout);
    fprintf(stderr, "error: %s: %s\n", what, msg);
    exit(1);
}

static void keyframe_validate(RtArray *times, RtArray *values,
                              float t, const char *what) {
    if (times->count != values->count) {
        fflush(stdout);
        fprintf(stderr,
                "error: %s: times length %d != values length %d\n",
                what, times->count, values->count);
        exit(1);
    }
    if (times->count < 1)
        keyframe_error(what, "at least one key is required");
    if (!(t == t))
        keyframe_error(what, "evaluation time is NaN");
    for (int i = 1; i < times->count; i++) {
        if (!(times->data[i] >= times->data[i - 1])) {
            fflush(stdout);
            fprintf(stderr,
                    "error: %s: key times must be non-decreasing "
                    "(times[%d]=%.9g < times[%d]=%.9g)\n",
                    what, i, (double)times->data[i], i - 1,
                    (double)times->data[i - 1]);
            exit(1);
        }
    }
}

/* Find the segment containing t. Sets *i0/*i1 to the bracketing key
 * indices (equal when clamped or single-key) and *u to the segment
 * parameter in [0, 1), eased when mode is smooth. */
static void keyframe_segment(RtArray *times, float t, int mode,
                             int *i0, int *i1, float *u) {
    int n = times->count;
    if (n == 1 || t < times->data[0]) {
        *i0 = *i1 = 0;
        *u = 0.0f;
        return;
    }
    /* largest i with times[i] <= t; duplicates resolve to the
     * later key, which makes duplicate times a step */
    int i = 0;
    while (i + 1 < n && times->data[i + 1] <= t)
        i++;
    if (i == n - 1) {
        *i0 = *i1 = n - 1;
        *u = 0.0f;
        return;
    }
    *i0 = i;
    *i1 = i + 1;
    /* times[i] <= t < times[i+1], so the denominator is > 0 */
    float s = (t - times->data[i]) / (times->data[i + 1] - times->data[i]);
    if (mode == 1)
        s = s * s * (3.0f - 2.0f * s);
    *u = s;
}

/* Catmull-Rom tangent (velocity w.r.t. t) at key i, from the
 * neighbor values vm1 = v[i-1] and vp1 = v[i+1] (read only when
 * the neighbor exists). Central difference when both time gaps
 * are positive; a zero gap (duplicate time / step) or a missing
 * neighbor falls back to the other side's secant; no usable side
 * gives zero. End keys therefore get the one-sided secant. */
static float keyframe_tangent(RtArray *times, int i, float v,
                              float vm1, float vp1) {
    int n = times->count;
    float tl = times->data[i];
    int has_l = i > 0 && tl > times->data[i - 1];
    int has_r = i + 1 < n && times->data[i + 1] > tl;
    if (has_l && has_r)
        return (vp1 - vm1) / (times->data[i + 1] - times->data[i - 1]);
    if (has_r)
        return (vp1 - v) / (times->data[i + 1] - tl);
    if (has_l)
        return (v - vm1) / (tl - times->data[i - 1]);
    return 0.0f;
}

/* Cubic Hermite segment: values p0/p1, tangents m0/m1 (per unit
 * t), segment duration dt, parameter u in [0, 1]. */
static float keyframe_hermite(float p0, float p1, float m0, float m1,
                              float dt, float u) {
    float u2 = u * u, u3 = u2 * u;
    return (2.0f * u3 - 3.0f * u2 + 1.0f) * p0
        + (u3 - 2.0f * u2 + u) * dt * m0
        + (-2.0f * u3 + 3.0f * u2) * p1
        + (u3 - u2) * dt * m1;
}

/* One component of a values array at key i (clamped index, so
 * neighbor reads at the ends are safe; keyframe_tangent ignores
 * them when the neighbor does not exist). */
static float keyframe_comp(RtArray *values, int stride, int i, int c) {
    if (i < 0)
        i = 0;
    if (i >= values->count)
        i = values->count - 1;
    return values->data[(size_t)i * (size_t)stride + (size_t)c];
}

float rt_keyframe_f32(RtArray *times, RtArray *values, float t,
                      int mode) {
    keyframe_validate(times, values, t, "keyframe_f32");
    int i0, i1;
    float u;
    keyframe_segment(times, t, mode, &i0, &i1, &u);
    float a = values->data[i0], b = values->data[i1];
    if (mode != 2 || i0 == i1)
        return a + (b - a) * u;
    float m0 = keyframe_tangent(times, i0, a,
                                keyframe_comp(values, 1, i0 - 1, 0),
                                keyframe_comp(values, 1, i0 + 1, 0));
    float m1 = keyframe_tangent(times, i1, b,
                                keyframe_comp(values, 1, i1 - 1, 0),
                                keyframe_comp(values, 1, i1 + 1, 0));
    return keyframe_hermite(a, b, m0, m1,
                            times->data[i1] - times->data[i0], u);
}

void rt_keyframe_vec3(RtArray *times, RtArray *values, float t,
                      int mode, float *out) {
    keyframe_validate(times, values, t, "keyframe_vec3");
    int i0, i1;
    float u;
    keyframe_segment(times, t, mode, &i0, &i1, &u);
    for (int c = 0; c < 3; c++) {
        float a = values->data[i0 * 3 + c];
        float b = values->data[i1 * 3 + c];
        if (mode != 2 || i0 == i1) {
            out[c] = a + (b - a) * u;
        } else {
            float m0 = keyframe_tangent(
                times, i0, a, keyframe_comp(values, 3, i0 - 1, c),
                keyframe_comp(values, 3, i0 + 1, c));
            float m1 = keyframe_tangent(
                times, i1, b, keyframe_comp(values, 3, i1 - 1, c),
                keyframe_comp(values, 3, i1 + 1, c));
            out[c] = keyframe_hermite(
                a, b, m0, m1, times->data[i1] - times->data[i0], u);
        }
    }
}

/* mat4 key decomposition: translation / quaternion rotation /
 * scale. The quaternion is (x, y, z, w). */
typedef struct {
    float t[3];
    float q[4];
    float s[3];
} Trs;

static void trs_decompose(const float *m, Trs *out) {
    out->t[0] = m[12];
    out->t[1] = m[13];
    out->t[2] = m[14];
    float r[3][3]; /* r[col][row] */
    for (int c = 0; c < 3; c++) {
        float x = m[c * 4], y = m[c * 4 + 1], z = m[c * 4 + 2];
        out->s[c] = sqrtf(x * x + y * y + z * z);
    }
    /* negative determinant: fold the mirror into the x scale so
     * the rotation part stays proper */
    float det =
        m[0] * (m[5] * m[10] - m[6] * m[9])
        - m[4] * (m[1] * m[10] - m[2] * m[9])
        + m[8] * (m[1] * m[6] - m[2] * m[5]);
    if (det < 0.0f)
        out->s[0] = -out->s[0];
    for (int c = 0; c < 3; c++) {
        if (out->s[c] != 0.0f) {
            r[c][0] = m[c * 4] / out->s[c];
            r[c][1] = m[c * 4 + 1] / out->s[c];
            r[c][2] = m[c * 4 + 2] / out->s[c];
        } else {
            /* zero scale: rotation about this axis is undefined;
             * the basis vector keeps slerp finite and the zero
             * scale erases it again on recompose */
            r[c][0] = c == 0 ? 1.0f : 0.0f;
            r[c][1] = c == 1 ? 1.0f : 0.0f;
            r[c][2] = c == 2 ? 1.0f : 0.0f;
        }
    }
    /* rotation matrix (r[col][row]) to quaternion, branch on the
     * largest diagonal term for numerical stability */
    float m00 = r[0][0], m10 = r[0][1], m20 = r[0][2];
    float m01 = r[1][0], m11 = r[1][1], m21 = r[1][2];
    float m02 = r[2][0], m12 = r[2][1], m22 = r[2][2];
    float trace = m00 + m11 + m22;
    float x, y, z, w;
    if (trace > 0.0f) {
        float s = sqrtf(trace + 1.0f) * 2.0f;
        w = 0.25f * s;
        x = (m21 - m12) / s;
        y = (m02 - m20) / s;
        z = (m10 - m01) / s;
    } else if (m00 > m11 && m00 > m22) {
        float s = sqrtf(1.0f + m00 - m11 - m22) * 2.0f;
        w = (m21 - m12) / s;
        x = 0.25f * s;
        y = (m01 + m10) / s;
        z = (m02 + m20) / s;
    } else if (m11 > m22) {
        float s = sqrtf(1.0f + m11 - m00 - m22) * 2.0f;
        w = (m02 - m20) / s;
        x = (m01 + m10) / s;
        y = 0.25f * s;
        z = (m12 + m21) / s;
    } else {
        float s = sqrtf(1.0f + m22 - m00 - m11) * 2.0f;
        w = (m10 - m01) / s;
        x = (m02 + m20) / s;
        y = (m12 + m21) / s;
        z = 0.25f * s;
    }
    float len = sqrtf(x * x + y * y + z * z + w * w);
    if (len == 0.0f) {
        x = y = z = 0.0f;
        w = 1.0f;
        len = 1.0f;
    }
    out->q[0] = x / len;
    out->q[1] = y / len;
    out->q[2] = z / len;
    out->q[3] = w / len;
}

static void quat_slerp(const float *a, const float *b, float u,
                       float *out) {
    float dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3];
    float bb[4] = {b[0], b[1], b[2], b[3]};
    if (dot < 0.0f) { /* shortest arc */
        dot = -dot;
        for (int i = 0; i < 4; i++)
            bb[i] = -bb[i];
    }
    if (dot > 0.9995f) { /* near-parallel: nlerp is accurate enough */
        float len = 0.0f;
        for (int i = 0; i < 4; i++) {
            out[i] = a[i] + (bb[i] - a[i]) * u;
            len += out[i] * out[i];
        }
        len = sqrtf(len);
        if (len == 0.0f) {
            out[0] = out[1] = out[2] = 0.0f;
            out[3] = 1.0f;
            return;
        }
        for (int i = 0; i < 4; i++)
            out[i] /= len;
        return;
    }
    float theta = rt_acosf(dot > 1.0f ? 1.0f : dot);
    float sin_theta = rt_sinf(theta);
    float wa = rt_sinf((1.0f - u) * theta) / sin_theta;
    float wb = rt_sinf(u * theta) / sin_theta;
    for (int i = 0; i < 4; i++)
        out[i] = wa * a[i] + wb * bb[i];
}

static void trs_compose(const Trs *trs, float *m) {
    float x = trs->q[0], y = trs->q[1], z = trs->q[2], w = trs->q[3];
    float r[3][3]; /* r[col][row] */
    r[0][0] = 1.0f - 2.0f * (y * y + z * z);
    r[0][1] = 2.0f * (x * y + z * w);
    r[0][2] = 2.0f * (x * z - y * w);
    r[1][0] = 2.0f * (x * y - z * w);
    r[1][1] = 1.0f - 2.0f * (x * x + z * z);
    r[1][2] = 2.0f * (y * z + x * w);
    r[2][0] = 2.0f * (x * z + y * w);
    r[2][1] = 2.0f * (y * z - x * w);
    r[2][2] = 1.0f - 2.0f * (x * x + y * y);
    for (int c = 0; c < 3; c++) {
        m[c * 4] = r[c][0] * trs->s[c];
        m[c * 4 + 1] = r[c][1] * trs->s[c];
        m[c * 4 + 2] = r[c][2] * trs->s[c];
        m[c * 4 + 3] = 0.0f;
    }
    m[12] = trs->t[0];
    m[13] = trs->t[1];
    m[14] = trs->t[2];
    m[15] = 1.0f;
}

/* Quaternion helpers for Catmull-Rom rotation (v0.40). Quaternions
 * are (x, y, z, w), Hamilton product: quat_mul(a, b) applies b
 * first, then a. Rotation vectors are axis * angle. */
static void quat_mul(const float *a, const float *b, float *out) {
    float ax = a[0], ay = a[1], az = a[2], aw = a[3];
    float bx = b[0], by = b[1], bz = b[2], bw = b[3];
    out[0] = aw * bx + ax * bw + ay * bz - az * by;
    out[1] = aw * by - ax * bz + ay * bw + az * bx;
    out[2] = aw * bz + ax * by - ay * bx + az * bw;
    out[3] = aw * bw - ax * bx - ay * by - az * bz;
}

/* Log map: rotation vector of the shortest-arc rotation taking
 * orientation `from` to orientation `to`, expressed in `from`'s
 * body frame: log(from^-1 * to) with the double cover resolved
 * to w >= 0 (same shortest-arc choice as quat_slerp). */
static void quat_log_rel(const float *from, const float *to,
                         float *out) {
    float inv[4] = {-from[0], -from[1], -from[2], from[3]};
    float rel[4];
    quat_mul(inv, to, rel);
    if (rel[3] < 0.0f)
        for (int i = 0; i < 4; i++)
            rel[i] = -rel[i];
    float s = sqrtf(rel[0] * rel[0] + rel[1] * rel[1]
                    + rel[2] * rel[2]);
    if (s < 1e-6f) { /* angle ~ 2s, axis ~ xyz/s: vector ~ 2xyz */
        out[0] = 2.0f * rel[0];
        out[1] = 2.0f * rel[1];
        out[2] = 2.0f * rel[2];
        return;
    }
    float scale = 2.0f * rt_atan2f(s, rel[3]) / s;
    out[0] = rel[0] * scale;
    out[1] = rel[1] * scale;
    out[2] = rel[2] * scale;
}

/* Exp map: unit quaternion for a rotation vector. */
static void quat_exp(const float *v, float *out) {
    float angle = sqrtf(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]);
    if (angle < 1e-6f) {
        out[0] = 0.5f * v[0];
        out[1] = 0.5f * v[1];
        out[2] = 0.5f * v[2];
        out[3] = 1.0f;
    } else {
        float s = rt_sinf(0.5f * angle) / angle;
        out[0] = v[0] * s;
        out[1] = v[1] * s;
        out[2] = v[2] * s;
        out[3] = rt_cosf(0.5f * angle);
    }
    float len = sqrtf(out[0] * out[0] + out[1] * out[1]
                      + out[2] * out[2] + out[3] * out[3]);
    for (int i = 0; i < 4; i++)
        out[i] /= len;
}

/* Angular velocity tangent at key i (rotation vector per unit t,
 * in key i's body frame), the rotational analog of
 * keyframe_tangent: central difference of log maps at q_i,
 *   w_i = ( log(q_i^-1 q_{i+1}) / dt_r
 *           - log(q_i^-1 q_{i-1}) / dt_l ) / 2
 * (the second term is the backward velocity transported into
 * q_i's frame). Zero-gap / missing sides fall back like the
 * scalar case. qm1/qp1 are read only when the neighbor exists. */
static void quat_angular_velocity(RtArray *times, int i,
                                  const float *q, const float *qm1,
                                  const float *qp1, float *out) {
    int n = times->count;
    float tl = times->data[i];
    int has_l = i > 0 && tl > times->data[i - 1];
    int has_r = i + 1 < n && times->data[i + 1] > tl;
    float fwd[3] = {0.0f, 0.0f, 0.0f};
    float back[3] = {0.0f, 0.0f, 0.0f};
    if (has_r) {
        quat_log_rel(q, qp1, fwd);
        float dt = times->data[i + 1] - tl;
        for (int c = 0; c < 3; c++)
            fwd[c] /= dt;
    }
    if (has_l) {
        quat_log_rel(q, qm1, back);
        float dt = tl - times->data[i - 1];
        for (int c = 0; c < 3; c++)
            back[c] = -back[c] / dt;
    }
    float w = (has_l && has_r) ? 0.5f : 1.0f;
    for (int c = 0; c < 3; c++)
        out[c] = (fwd[c] + back[c]) * w;
}

/* Spherical cubic Bezier (De Casteljau over slerp) through q0/q1
 * with angular velocity tangents w0/w1 (body frames of q0/q1):
 * control points sit dt/3 along each tangent, so the endpoint
 * angular velocities are exactly w0/w1. With two keys both
 * tangents are the secant and the control points lie on the
 * geodesic at 1/3 and 2/3, reducing to plain slerp -- the
 * rotational analog of Catmull-Rom reducing to linear. */
static void quat_catmull(const float *q0, const float *q1,
                         const float *w0, const float *w1,
                         float dt, float u, float *out) {
    float e[3], dq[4], b1[4], b2[4];
    for (int c = 0; c < 3; c++)
        e[c] = w0[c] * dt / 3.0f;
    quat_exp(e, dq);
    quat_mul(q0, dq, b1);
    for (int c = 0; c < 3; c++)
        e[c] = -w1[c] * dt / 3.0f;
    quat_exp(e, dq);
    quat_mul(q1, dq, b2);
    float p01[4], p12[4], p23[4], p012[4], p123[4];
    quat_slerp(q0, b1, u, p01);
    quat_slerp(b1, b2, u, p12);
    quat_slerp(b2, q1, u, p23);
    quat_slerp(p01, p12, u, p012);
    quat_slerp(p12, p23, u, p123);
    quat_slerp(p012, p123, u, out);
}

/* ---- quat values (v1.04): unit quaternions as author values ----
 *
 * The helpers above (quat_mul / quat_slerp / quat_log_rel /
 * quat_exp, TRS decompose/compose) were runtime-internal since
 * keyframe interpolation (v0.28/v0.40). The quat type exposes
 * them so rotation blends -- slerp, log/exp splines -- are
 * scene code composable through ports and fold state, with
 * exactly the numerics the keyframe path already had (same
 * code, so native/Wasm stay byte-identical). Quats are unit by
 * construction: there is no raw component constructor in the
 * language, products renormalize, and the degenerate inputs
 * (zero axis, zero quat) fall back to identity deterministically,
 * never NaN -- the frame_* convention. Layout is (x, y, z, w);
 * q and -q are the same rotation (double cover): extraction
 * canonicalizes to w >= 0 and quat_log takes the shortest arc.
 */
static void quat_normalize_into(const float *q, float *out) {
    float len = sqrtf(q[0] * q[0] + q[1] * q[1] + q[2] * q[2]
                      + q[3] * q[3]);
    if (len == 0.0f || !isfinite(len)) {
        out[0] = out[1] = out[2] = 0.0f;
        out[3] = 1.0f;
        return;
    }
    for (int i = 0; i < 4; i++)
        out[i] = q[i] / len;
}

void rt_quat_identity(float *out) {
    out[0] = out[1] = out[2] = 0.0f;
    out[3] = 1.0f;
}

void rt_quat_axis_angle(const float *axis, float angle, float *out) {
    float len = sqrtf(axis[0] * axis[0] + axis[1] * axis[1]
                      + axis[2] * axis[2]);
    if (len == 0.0f || !isfinite(len)) {
        rt_quat_identity(out);
        return;
    }
    float s = rt_sinf(0.5f * angle) / len;
    out[0] = axis[0] * s;
    out[1] = axis[1] * s;
    out[2] = axis[2] * s;
    out[3] = rt_cosf(0.5f * angle);
    quat_normalize_into(out, out);
}

/* Hamilton product, rhs applied first (mat4 composition order);
 * renormalized so fold chains stay unit. */
void rt_quat_mul(const float *a, const float *b, float *out) {
    float r[4];
    quat_mul(a, b, r);
    quat_normalize_into(r, out);
}

/* Inverse of a unit quat is its conjugate. */
void rt_quat_inverse(const float *q, float *out) {
    out[0] = -q[0];
    out[1] = -q[1];
    out[2] = -q[2];
    out[3] = q[3];
}

void rt_quat_normalize(const float *q, float *out) {
    quat_normalize_into(q, out);
}

/* Shortest-arc slerp, the keyframe runtime's own. u is not
 * clamped: extrapolation follows the same arc. */
void rt_quat_slerp(const float *a, const float *b, float u,
                   float *out) {
    quat_slerp(a, b, u, out);
}

/* Log map: rotation vector (axis * angle) of q itself, shortest
 * arc (angle in [0, pi]). The relative form in a's body frame
 * is quat_log(quat_inverse(a) * b) in scene code. */
void rt_quat_log(const float *q, float *out) {
    static const float ident[4] = {0.0f, 0.0f, 0.0f, 1.0f};
    quat_log_rel(ident, q, out);
}

/* Exp map: unit quat for a rotation vector; inverse of log. */
void rt_quat_exp(const float *v, float *out) {
    quat_exp(v, out);
}

/* Rotate a direction: v + 2 * cross(q.xyz, cross(q.xyz, v)
 * + q.w * v), the expanded q * v * q^-1 for unit q. */
void rt_quat_rotate(const float *q, const float *v, float *out) {
    float cx = q[1] * v[2] - q[2] * v[1] + q[3] * v[0];
    float cy = q[2] * v[0] - q[0] * v[2] + q[3] * v[1];
    float cz = q[0] * v[1] - q[1] * v[0] + q[3] * v[2];
    out[0] = v[0] + 2.0f * (q[1] * cz - q[2] * cy);
    out[1] = v[1] + 2.0f * (q[2] * cx - q[0] * cz);
    out[2] = v[2] + 2.0f * (q[0] * cy - q[1] * cx);
}

/* Rotation part of the TRS decomposition keyframe_mat4 uses:
 * scale discarded, mirror folded into the x scale, shear
 * dropped. Sign canonicalized to w >= 0. Also serves
 * quat_of_frame (a frame is the same 16-float layout). */
void rt_quat_of_mat4(const float *m, float *out) {
    Trs trs;
    trs_decompose(m, &trs);
    float sign = trs.q[3] < 0.0f ? -1.0f : 1.0f;
    for (int i = 0; i < 4; i++)
        out[i] = sign * trs.q[i];
}

/* Rotation matrix (no translation, unit scale). */
void rt_quat_to_mat4(const float *q, float *out) {
    Trs trs;
    trs.t[0] = trs.t[1] = trs.t[2] = 0.0f;
    trs.s[0] = trs.s[1] = trs.s[2] = 1.0f;
    for (int i = 0; i < 4; i++)
        trs.q[i] = q[i];
    trs_compose(&trs, out);
}

void rt_keyframe_mat4(RtArray *times, RtArray *values, float t,
                      int mode, float *out) {
    keyframe_validate(times, values, t, "keyframe_mat4");
    int i0, i1;
    float u;
    keyframe_segment(times, t, mode, &i0, &i1, &u);
    Trs a, b, r;
    trs_decompose(values->data + (size_t)i0 * 16, &a);
    trs_decompose(values->data + (size_t)i1 * 16, &b);
    if (mode != 2 || i0 == i1) {
        for (int c = 0; c < 3; c++) {
            r.t[c] = a.t[c] + (b.t[c] - a.t[c]) * u;
            r.s[c] = a.s[c] + (b.s[c] - a.s[c]) * u;
        }
        quat_slerp(a.q, b.q, u, r.q);
        trs_compose(&r, out);
        return;
    }
    /* neighbor keys for the tangents (clamped reads; the tangent
     * helpers ignore a side that does not exist) */
    int n = times->count;
    Trs am, bp;
    trs_decompose(values->data
                      + (size_t)(i0 > 0 ? i0 - 1 : 0) * 16, &am);
    trs_decompose(values->data
                      + (size_t)(i1 + 1 < n ? i1 + 1 : n - 1) * 16,
                  &bp);
    float dt = times->data[i1] - times->data[i0];
    for (int c = 0; c < 3; c++) {
        float mt0 = keyframe_tangent(times, i0, a.t[c], am.t[c],
                                     b.t[c]);
        float mt1 = keyframe_tangent(times, i1, b.t[c], a.t[c],
                                     bp.t[c]);
        r.t[c] = keyframe_hermite(a.t[c], b.t[c], mt0, mt1, dt, u);
        float ms0 = keyframe_tangent(times, i0, a.s[c], am.s[c],
                                     b.s[c]);
        float ms1 = keyframe_tangent(times, i1, b.s[c], a.s[c],
                                     bp.s[c]);
        r.s[c] = keyframe_hermite(a.s[c], b.s[c], ms0, ms1, dt, u);
    }
    float w0[3], w1[3];
    quat_angular_velocity(times, i0, a.q, am.q, b.q, w0);
    quat_angular_velocity(times, i1, b.q, a.q, bp.q, w1);
    quat_catmull(a.q, b.q, w0, w1, dt, u, r.q);
    trs_compose(&r, out);
}

/* quat key poses (v1.16): values is a quat[] of unit quaternions
 * (unit by construction in the language, so no renormalization
 * here -- the plain/smooth path is exactly rt_quat_slerp, which
 * keeps a hand-written segment slerp and the builtin in
 * agreement). Mode 0 = shortest-arc slerp per segment (constant
 * angular velocity); mode 1 = smoothstep-eased segment parameter
 * (zero angular velocity at keys, keyframe_segment eases u);
 * mode 2 = spherical-Bezier Catmull-Rom analog: log-map
 * angular-velocity tangents at the keys (quat_angular_velocity,
 * one-sided secants at the ends, like the scalar tangents) and
 * de Casteljau over slerp (quat_catmull) -- the rotation half of
 * keyframe_mat4_catmull without decomposing poses to TRS. Two
 * keys reduce to plain slerp. Looping is the author's mod of t
 * plus a repeated first key at the period end; the end tangents
 * are one-sided, so angular velocity across the wrap is not
 * guaranteed continuous (same as the other _catmull types). */
void rt_keyframe_quat(RtArray *times, RtArray *values, float t,
                      int mode, float *out) {
    keyframe_validate(times, values, t, "keyframe_quat");
    int i0, i1;
    float u;
    keyframe_segment(times, t, mode, &i0, &i1, &u);
    const float *a = values->data + (size_t)i0 * 4;
    const float *b = values->data + (size_t)i1 * 4;
    if (mode != 2 || i0 == i1) {
        quat_slerp(a, b, u, out);
        return;
    }
    int n = times->count;
    const float *am = values->data
        + (size_t)(i0 > 0 ? i0 - 1 : 0) * 4;
    const float *bp = values->data
        + (size_t)(i1 + 1 < n ? i1 + 1 : n - 1) * 4;
    float w0[3], w1[3];
    quat_angular_velocity(times, i0, a, am, b, w0);
    quat_angular_velocity(times, i1, b, a, bp, w1);
    quat_catmull(a, b, w0, w1, times->data[i1] - times->data[i0],
                 u, out);
}

/* ---- geometry values (v0.12): indexed triangle meshes ----
 *
 * A geometry value is an immutable indexed triangle mesh: vertex
 * positions + face indices (counter-clockwise seen from outside).
 * Normals are NOT stored; preview/exporters derive them (flat or
 * vertex-averaged), so there is one less attribute to keep
 * consistent under merge/transform. The one stored attribute is
 * material (v0.38): a table of (linear RGB, opacity, roughness,
 * emissive linear RGB since v0.57)
 * plus a slot index per face (-1 = none, name coloring). Per-face
 * slots -- not one material per mesh, not vertex colors -- mirror
 * the per-element instances material: merge/collect of differently
 * materialed pieces keeps every material, and geometry_material
 * (all faces) is the common case. Vertex colors were rejected:
 * they cannot express opacity/roughness changes at a sharp edge
 * without splitting vertices, and weld would have to arbitrate
 * colors of merged vertices.
 *
 * Authors never write raw vertex lists: generation operations
 * (primitives, lathe bands, disc caps, torus / helix-tube sweeps,
 * polygon/star extrusions) are composed as values -- a lathe is a
 * collect over profile bands plus caps, welded at the seams.
 * Merge concatenates (index-offset); it does not weld. Transform
 * moves vertices as points and flips face winding when the matrix
 * determinant is negative, so outward stays outward under mirrors.
 *
 * Emitted form (machine-readable, like instance/splat lines):
 *   geometry <name|(none)> <vertex_count> <face_count>
 *   geometry_material <r g b> <opacity> <roughness>
 *                               (one per material-table entry,
 *                                v0.38; omitted when empty)
 *   geometry_path <path>        (one per provenance-path table
 *                                entry, v0.75; omitted when empty)
 *   vertex <x> <y> <z> [<u> <v>]  (one per vertex; the UV pair
 *                                appears only when the value
 *                                carries UVs, v0.72)
 *   face <a> <b> <c> [<material index or -1>
 *                     [<path index or -1>]]
 *                               (one per face, 0-based indices;
 *                                the material index appears when
 *                                either table is non-empty, the
 *                                path index only when the path
 *                                table is -- so pathless output is
 *                                byte-identical to before v0.75)
 */

typedef struct {
    float color[3]; /* linear RGB, clamped [0, 1] */
    float opacity;  /* clamped [0, 1]; 1 = opaque */
    float roughness; /* clamped [0, 1]; 0 = glossy, 1 = matte */
    float emissive[3]; /* linear RGB, clamped [0, 100] (v0.57) */
} RtMaterial;

static RtMaterial material_make(float r, float g, float b,
                                float opacity, float roughness,
                                float er, float eg, float eb) {
    RtMaterial m;
    m.color[0] = clamp01(r);
    m.color[1] = clamp01(g);
    m.color[2] = clamp01(b);
    m.opacity = clamp01(opacity);
    m.roughness = clamp01(roughness);
    m.emissive[0] = clamp_emissive(er);
    m.emissive[1] = clamp_emissive(eg);
    m.emissive[2] = clamp_emissive(eb);
    return m;
}

typedef struct {
    int vcount;
    int fcount;
    int vcap; /* see RtInstances.cap */
    int fcap;
    float *verts; /* 3 * vcount */
    int *faces;   /* 3 * fcount */
    /* UV attribute (v0.72): per-vertex (u, v) pairs, present
     * only when has_uv. All-or-nothing per geometry value, like
     * the material table: generation operations do NOT assign
     * UVs (existing output stays byte-identical); the author
     * assigns them explicitly with geometry_uv_planar /
     * geometry_uv_cylindrical / geometry_uv_spherical /
     * geometry_uv_box, mirroring explicit material
     * assignment. Merge/collect of UV and non-UV pieces fills
     * the missing side with (0, 0) so the attribute survives;
     * transform/skin/material ops preserve it; weld is
     * positional and the kept vertex's UV wins (deterministic:
     * smallest original index in each quantized group), so
     * welding a UV seam scrambles that seam's UVs -- weld first,
     * assign UVs after, when that matters. Convention follows
     * glTF: (0, 0) is the top-left texel of the image, v grows
     * downward in image space. */
    int has_uv;
    float *uvs; /* 2 * vcount when has_uv, else NULL */
    /* material table + per-face slot (v0.38); slot -1 = none */
    int mcount;
    int mcap;
    RtMaterial *materials;
    int *face_mat; /* fcount entries */
    /* provenance-path table + per-face group slot (v0.75),
     * isomorphic to the material table: faces sharing a path
     * are one named part/group (e.g. "room/armchair/seat").
     * Slot -1 = no path. Author-assigned with geometry_prefix
     * (the caller that places a piece names it, as with
     * instances_prefix); merge/collect/transform/weld/skin and
     * the material/UV setters preserve it. */
    int pcount;
    int pcap;
    const char **paths;
    int *face_path; /* fcount entries */
} RtGeometry;

static RtGeometry *geometry_alloc_uv(int vcount, int fcount,
                                     int has_uv) {
    RtGeometry *g = arena_alloc(sizeof(RtGeometry));
    g->vcount = vcount;
    g->fcount = fcount;
    g->vcap = vcount;
    g->fcap = fcount;
    g->has_uv = has_uv;
    g->uvs = has_uv && vcount
                 ? arena_alloc(sizeof(float) * 2 * (size_t)vcount)
                 : NULL;
    if (g->uvs)
        memset(g->uvs, 0, sizeof(float) * 2 * (size_t)vcount);
    g->verts = vcount ? arena_alloc(sizeof(float) * 3 * (size_t)vcount)
                      : NULL;
    g->faces = fcount ? arena_alloc(sizeof(int) * 3 * (size_t)fcount)
                      : NULL;
    g->mcount = 0;
    g->mcap = 0;
    g->materials = NULL;
    g->face_mat = fcount ? arena_alloc(sizeof(int) * (size_t)fcount)
                         : NULL;
    for (int i = 0; i < fcount; i++)
        g->face_mat[i] = -1;
    g->pcount = 0;
    g->pcap = 0;
    g->paths = NULL;
    g->face_path = fcount ? arena_alloc(sizeof(int) * (size_t)fcount)
                          : NULL;
    for (int i = 0; i < fcount; i++)
        g->face_path[i] = -1;
    return g;
}

static RtGeometry *geometry_alloc(int vcount, int fcount) {
    return geometry_alloc_uv(vcount, fcount, 0);
}

/* Copy UVs from src into dst at vertex offset (dst must have
 * has_uv; a src without UVs leaves the zero fill). */
static void geometry_copy_uvs(RtGeometry *dst, int offset,
                              RtGeometry *src) {
    if (dst->has_uv && src->has_uv && src->vcount)
        memcpy(dst->uvs + 2 * offset, src->uvs,
               sizeof(float) * 2 * (size_t)src->vcount);
}

/* Index of material m in g's table, appending it if new. Exact
 * equality dedupes, so collect over many same-material pieces
 * keeps a one-entry table. */
static int geometry_add_material(RtGeometry *g, RtMaterial m) {
    for (int i = 0; i < g->mcount; i++) {
        RtMaterial *e = &g->materials[i];
        if (e->color[0] == m.color[0] && e->color[1] == m.color[1] &&
            e->color[2] == m.color[2] && e->opacity == m.opacity &&
            e->roughness == m.roughness &&
            e->emissive[0] == m.emissive[0] &&
            e->emissive[1] == m.emissive[1] &&
            e->emissive[2] == m.emissive[2])
            return i;
    }
    if (g->mcount == g->mcap) {
        g->mcap = g->mcap ? g->mcap * 2 : 4;
        g->materials = arena_grow(g->materials,
                                  sizeof(RtMaterial) * (size_t)g->mcount,
                                  sizeof(RtMaterial) * (size_t)g->mcap);
    }
    g->materials[g->mcount] = m;
    return g->mcount++;
}

/* Copy src's material table into dst (dst must be fresh) and
 * return a remap array old index -> new index (malloc'd; caller
 * frees), or NULL when src has no materials. */
static int *geometry_copy_materials(RtGeometry *dst,
                                    RtGeometry *src) {
    if (!src->mcount)
        return NULL;
    int *remap = malloc(sizeof(int) * (size_t)src->mcount);
    for (int i = 0; i < src->mcount; i++)
        remap[i] = geometry_add_material(dst, src->materials[i]);
    return remap;
}

/* Index of path in g's table, appending it if new (exact-string
 * dedupe, as for materials). The string itself is arena-owned
 * by the caller (interned literal or path_join result). */
static int geometry_add_path(RtGeometry *g, const char *path) {
    for (int i = 0; i < g->pcount; i++)
        if (strcmp(g->paths[i], path) == 0)
            return i;
    if (g->pcount == g->pcap) {
        g->pcap = g->pcap ? g->pcap * 2 : 4;
        g->paths = arena_grow(g->paths,
                              sizeof(const char *) * (size_t)g->pcount,
                              sizeof(const char *) * (size_t)g->pcap);
    }
    g->paths[g->pcount] = path;
    return g->pcount++;
}

/* Copy src's path table into dst (dst may already hold paths;
 * dedupe merges) and return a remap array, or NULL when src has
 * no paths. Caller frees. */
static int *geometry_copy_paths(RtGeometry *dst, RtGeometry *src) {
    if (!src->pcount)
        return NULL;
    int *remap = malloc(sizeof(int) * (size_t)src->pcount);
    for (int i = 0; i < src->pcount; i++)
        remap[i] = geometry_add_path(dst, src->paths[i]);
    return remap;
}

/* Copy per-face material + path slots from src into dst at face
 * offset dst_off, remapping both tables. dst's tables may
 * already hold entries (merge / collect append). */
static void geometry_copy_face_slots(RtGeometry *dst, int dst_off,
                                     RtGeometry *src) {
    int *mremap = geometry_copy_materials(dst, src);
    int *premap = geometry_copy_paths(dst, src);
    for (int i = 0; i < src->fcount; i++) {
        dst->face_mat[dst_off + i] =
            (mremap && src->face_mat[i] >= 0)
                ? mremap[src->face_mat[i]] : -1;
        dst->face_path[dst_off + i] =
            (premap && src->face_path[i] >= 0)
                ? premap[src->face_path[i]] : -1;
    }
    free(mremap);
    free(premap);
}

/* Copy verts/faces/materials/paths of a into a fresh geometry
 * (the shared start of transform / skin / material assignment). */
static RtGeometry *geometry_clone(RtGeometry *a) {
    RtGeometry *g = geometry_alloc_uv(a->vcount, a->fcount,
                                      a->has_uv);
    geometry_copy_uvs(g, 0, a);
    if (a->vcount)
        memcpy(g->verts, a->verts, sizeof(float) * 3 * (size_t)a->vcount);
    if (a->fcount)
        memcpy(g->faces, a->faces, sizeof(int) * 3 * (size_t)a->fcount);
    geometry_copy_face_slots(g, 0, a);
    return g;
}

/* Growable builder for the generation operations. */
typedef struct {
    float *verts;
    int vcount, vcap;
    int *faces;
    int fcount, fcap;
} GeomBuilder;

static int gb_vertex(GeomBuilder *b, float x, float y, float z) {
    if (b->vcount == b->vcap) {
        b->vcap = b->vcap ? b->vcap * 2 : 64;
        b->verts = realloc(b->verts, sizeof(float) * 3 * (size_t)b->vcap);
    }
    b->verts[3 * b->vcount] = x;
    b->verts[3 * b->vcount + 1] = y;
    b->verts[3 * b->vcount + 2] = z;
    return b->vcount++;
}

static void gb_face(GeomBuilder *b, int a, int c, int d) {
    if (b->fcount == b->fcap) {
        b->fcap = b->fcap ? b->fcap * 2 : 64;
        b->faces = realloc(b->faces, sizeof(int) * 3 * (size_t)b->fcap);
    }
    b->faces[3 * b->fcount] = a;
    b->faces[3 * b->fcount + 1] = c;
    b->faces[3 * b->fcount + 2] = d;
    b->fcount++;
}

/* Quad a-b-c-d as triangles (a,b,c), (a,c,d); caller orders the
 * corners counter-clockwise seen from outside. */
static void gb_quad(GeomBuilder *b, int a, int c, int d, int e) {
    gb_face(b, a, c, d);
    gb_face(b, a, d, e);
}

static RtGeometry *gb_finish(GeomBuilder *b) {
    RtGeometry *g = geometry_alloc(b->vcount, b->fcount);
    if (b->vcount)
        memcpy(g->verts, b->verts, sizeof(float) * 3 * (size_t)b->vcount);
    if (b->fcount)
        memcpy(g->faces, b->faces, sizeof(int) * 3 * (size_t)b->fcount);
    free(b->verts);
    free(b->faces);
    return g;
}

/* Segment counts arrive as f32 like every count: round, clamp. */
static int seg_count(float n, int minimum) {
    int v = (int)lroundf(n);
    return v < minimum ? minimum : v;
}

RtGeometry *rt_geometry_empty(void) { return geometry_alloc(0, 0); }

RtGeometry *rt_geometry_merge(RtGeometry *a, RtGeometry *b) {
    RtGeometry *g = geometry_alloc_uv(a->vcount + b->vcount,
                                      a->fcount + b->fcount,
                                      a->has_uv || b->has_uv);
    geometry_copy_uvs(g, 0, a);
    geometry_copy_uvs(g, a->vcount, b);
    if (a->vcount)
        memcpy(g->verts, a->verts, sizeof(float) * 3 * (size_t)a->vcount);
    if (b->vcount)
        memcpy(g->verts + 3 * a->vcount, b->verts,
               sizeof(float) * 3 * (size_t)b->vcount);
    if (a->fcount)
        memcpy(g->faces, a->faces, sizeof(int) * 3 * (size_t)a->fcount);
    for (int i = 0; i < 3 * b->fcount; i++)
        g->faces[3 * a->fcount + i] = b->faces[i] + a->vcount;
    /* Materials and paths: both tables survive (deduplicated);
     * face slots remap. Neither side wins, nothing is dropped. */
    geometry_copy_face_slots(g, 0, a);
    geometry_copy_face_slots(g, a->fcount, b);
    return g;
}

/* Assign a material to every face (v0.38), mirroring
 * rt_instances_material: the whole material is replaced,
 * emissive included (v0.57). */
RtGeometry *rt_geometry_material(RtGeometry *a,
                                 float r, float g, float b,
                                 float opacity, float roughness,
                                 float er, float eg, float eb) {
    RtGeometry *out = geometry_clone(a);
    out->mcount = 0; /* drop the cloned table */
    int idx = geometry_add_material(
        out, material_make(r, g, b, opacity, roughness,
                           er, eg, eb));
    for (int i = 0; i < out->fcount; i++)
        out->face_mat[i] = idx;
    return out;
}

/* Partial material setters, mirroring rt_instances_color /
 * rt_instances_emissive: exactly one of new_color / new_emissive
 * is non-NULL and replaces that part per face; the rest is
 * preserved where a material exists and defaulted where it does
 * not (color black for the emissive form, opacity 1, roughness
 * 0.6, emissive black for the color form). Distinct preserved
 * combinations stay distinct table entries. */
static RtGeometry *geometry_partial_material(
        RtGeometry *a, const float *new_color,
        const float *new_emissive) {
    RtGeometry *out = geometry_clone(a);
    /* remap old slot -> rewritten slot, built lazily */
    int *remap = NULL;
    if (a->mcount) {
        remap = malloc(sizeof(int) * (size_t)a->mcount);
        for (int i = 0; i < a->mcount; i++)
            remap[i] = -1;
    }
    out->mcount = 0;
    int plain = -1;
    for (int i = 0; i < out->fcount; i++) {
        int old = a->face_mat[i];
        if (old < 0) {
            if (plain < 0)
                plain = geometry_add_material(
                    out, material_make(
                             new_color ? new_color[0] : 0.0f,
                             new_color ? new_color[1] : 0.0f,
                             new_color ? new_color[2] : 0.0f,
                             1.0f, 0.6f,
                             new_emissive ? new_emissive[0] : 0.0f,
                             new_emissive ? new_emissive[1] : 0.0f,
                             new_emissive ? new_emissive[2] : 0.0f));
            out->face_mat[i] = plain;
        } else {
            if (remap[old] < 0) {
                RtMaterial *om = &a->materials[old];
                remap[old] = geometry_add_material(
                    out, material_make(
                             new_color ? new_color[0]
                                       : om->color[0],
                             new_color ? new_color[1]
                                       : om->color[1],
                             new_color ? new_color[2]
                                       : om->color[2],
                             om->opacity, om->roughness,
                             new_emissive ? new_emissive[0]
                                          : om->emissive[0],
                             new_emissive ? new_emissive[1]
                                          : om->emissive[1],
                             new_emissive ? new_emissive[2]
                                          : om->emissive[2]));
            }
            out->face_mat[i] = remap[old];
        }
    }
    free(remap);
    return out;
}

RtGeometry *rt_geometry_color(RtGeometry *a,
                              float r, float g, float b) {
    float color[3] = {r, g, b};
    return geometry_partial_material(a, color, NULL);
}

RtGeometry *rt_geometry_emissive(RtGeometry *a,
                                 float er, float eg, float eb) {
    float emissive[3] = {er, eg, eb};
    return geometry_partial_material(a, NULL, emissive);
}

/* See rt_instances_collect_append. Face indices are rebased by
 * the accumulator's vertex count at append time. */
RtGeometry *rt_geometry_collect_append(RtGeometry *acc,
                                       RtGeometry *b) {
    int vneed = acc->vcount + b->vcount;
    int fneed = acc->fcount + b->fcount;
    if (b->has_uv && !acc->has_uv) {
        /* The accumulator gains the attribute; existing vertices
         * get the (0, 0) fill, as in merge. */
        acc->has_uv = 1;
        acc->uvs = arena_alloc(sizeof(float) * 2 *
                               (size_t)(acc->vcap ? acc->vcap : 64));
        memset(acc->uvs, 0,
               sizeof(float) * 2 *
                   (size_t)(acc->vcap ? acc->vcap : 64));
    }
    if (vneed > acc->vcap) {
        int cap = acc->vcap ? acc->vcap : 64;
        while (cap < vneed) cap *= 2;
        acc->verts = arena_grow(acc->verts,
                                sizeof(float) * 3 *
                                    (size_t)acc->vcount,
                                sizeof(float) * 3 * (size_t)cap);
        if (acc->has_uv) {
            acc->uvs = arena_grow(acc->uvs,
                                  sizeof(float) * 2 *
                                      (size_t)acc->vcount,
                                  sizeof(float) * 2 * (size_t)cap);
            memset(acc->uvs + 2 * acc->vcount, 0,
                   sizeof(float) * 2 *
                       (size_t)(cap - acc->vcount));
        }
        acc->vcap = cap;
    }
    if (acc->has_uv && b->has_uv && b->vcount)
        memcpy(acc->uvs + 2 * acc->vcount, b->uvs,
               sizeof(float) * 2 * (size_t)b->vcount);
    if (fneed > acc->fcap) {
        int cap = acc->fcap ? acc->fcap : 64;
        while (cap < fneed) cap *= 2;
        acc->faces = arena_grow(acc->faces,
                                sizeof(int) * 3 *
                                    (size_t)acc->fcount,
                                sizeof(int) * 3 * (size_t)cap);
        /* face_mat / face_path capacity tracks fcap */
        acc->face_mat = arena_grow(acc->face_mat,
                                   sizeof(int) * (size_t)acc->fcount,
                                   sizeof(int) * (size_t)cap);
        acc->face_path = arena_grow(acc->face_path,
                                    sizeof(int) * (size_t)acc->fcount,
                                    sizeof(int) * (size_t)cap);
        acc->fcap = cap;
    }
    if (b->vcount)
        memcpy(acc->verts + 3 * acc->vcount, b->verts,
               sizeof(float) * 3 * (size_t)b->vcount);
    for (int i = 0; i < 3 * b->fcount; i++)
        acc->faces[3 * acc->fcount + i] = b->faces[i] + acc->vcount;
    if (fneed > 0)
        geometry_copy_face_slots(acc, acc->fcount, b);
    acc->vcount = vneed;
    acc->fcount = fneed;
    return acc;
}

RtGeometry *rt_geometry_transform(const float *m, RtGeometry *a) {
    RtGeometry *g = geometry_alloc_uv(a->vcount, a->fcount,
                                      a->has_uv);
    geometry_copy_uvs(g, 0, a);
    for (int i = 0; i < a->vcount; i++) {
        const float *p = &a->verts[3 * i];
        float *q = &g->verts[3 * i];
        for (int row = 0; row < 3; row++) {
            float acc = m[12 + row];
            for (int col = 0; col < 3; col++)
                acc += m[col * 4 + row] * p[col];
            q[row] = acc;
        }
    }
    /* Mirror transforms (negative determinant) would turn outward
     * faces inward; flip the winding to compensate. */
    float det =
        m[0] * (m[5] * m[10] - m[9] * m[6]) -
        m[4] * (m[1] * m[10] - m[9] * m[2]) +
        m[8] * (m[1] * m[6] - m[5] * m[2]);
    for (int i = 0; i < a->fcount; i++) {
        int x = a->faces[3 * i], y = a->faces[3 * i + 1],
            z = a->faces[3 * i + 2];
        g->faces[3 * i] = x;
        g->faces[3 * i + 1] = det < 0 ? z : y;
        g->faces[3 * i + 2] = det < 0 ? y : z;
    }
    geometry_copy_face_slots(g, 0, a);
    return g;
}

float rt_geometry_vertex_count(RtGeometry *a) { return (float)a->vcount; }
float rt_geometry_face_count(RtGeometry *a) { return (float)a->fcount; }

/* Material coverage queries (v0.49): the face-level mirror of the
 * instances counts. A face counts as materialed iff its slot is
 * not -1; the two counts sum to geometry_face_count, and the
 * empty mesh is 0 / 0. */
float rt_geometry_material_face_count(RtGeometry *a) {
    int n = 0;
    for (int i = 0; i < a->fcount; i++)
        if (a->face_mat[i] >= 0) n++;
    return (float)n;
}

float rt_geometry_unmaterialed_face_count(RtGeometry *a) {
    int n = 0;
    for (int i = 0; i < a->fcount; i++)
        if (a->face_mat[i] < 0) n++;
    return (float)n;
}

/* Material value queries (v0.76), the face-level mirror of the
 * instances aggregates: a face counts when its material slot
 * glows / is transparent; slot -1 faces are opaque name
 * coloring (never counted, opacity 1 for the minimum). Empty
 * mesh: counts and max are 0, min_opacity is 1. Faces are
 * counted, not table entries, so a merged mesh reports how
 * much of its surface glows, matching the coverage counts. */
float rt_geometry_emissive_face_count(RtGeometry *a) {
    int n = 0;
    for (int i = 0; i < a->fcount; i++)
        if (a->face_mat[i] >= 0 &&
            material_glows(a->materials[a->face_mat[i]].emissive))
            n++;
    return (float)n;
}

float rt_geometry_transparent_face_count(RtGeometry *a) {
    int n = 0;
    for (int i = 0; i < a->fcount; i++)
        if (a->face_mat[i] >= 0 &&
            a->materials[a->face_mat[i]].opacity < 1.0f)
            n++;
    return (float)n;
}

float rt_geometry_max_emissive(RtGeometry *a) {
    float m = 0.0f;
    for (int i = 0; i < a->fcount; i++) {
        if (a->face_mat[i] < 0) continue;
        const float *e = a->materials[a->face_mat[i]].emissive;
        for (int c = 0; c < 3; c++)
            if (e[c] > m) m = e[c];
    }
    return m;
}

float rt_geometry_min_opacity(RtGeometry *a) {
    float m = 1.0f;
    for (int i = 0; i < a->fcount; i++)
        if (a->face_mat[i] >= 0 &&
            a->materials[a->face_mat[i]].opacity < m)
            m = a->materials[a->face_mat[i]].opacity;
    return m;
}

/* ---- provenance paths on geometry (v0.75) ----
 *
 * Face groups carry the same author-assigned provenance paths
 * instances elements do (v0.20), so a merged furniture mesh can
 * be selected, bounded, coverage-checked and interference-
 * checked per named part instead of only as a whole. The
 * assignment form mirrors instances_prefix: the compound that
 * builds a piece does not name itself; the caller that places
 * it prefixes the identity ("room/armchair"), and inner groups
 * the piece already carries ride along below it
 * ("room/armchair/seat"). Selection matches a segment-boundary
 * prefix of the face's path ("room/armchair" matches
 * "room/armchair/seat" and itself, not "room/armchair2/seat");
 * pathless faces match nothing. A query matching nothing yields
 * the empty geometry / removes nothing / counts zero, as on the
 * instances side. */

RtGeometry *rt_geometry_prefix(RtGeometry *a, const char *prefix) {
    RtGeometry *out = geometry_clone(a);
    out->pcount = 0; /* rebuild the table under the prefix */
    for (int i = 0; i < a->fcount; i++) {
        const char *old = a->face_path[i] >= 0
                              ? a->paths[a->face_path[i]] : NULL;
        out->face_path[i] =
            geometry_add_path(out, path_join(prefix, old));
    }
    return out;
}

static RtGeometry *geometry_prefix_number(RtGeometry *a,
                                          const char *name,
                                          const char *sep,
                                          float index) {
    int v = clamp_path_number(index);
    size_t n = strlen(name) + strlen(sep) + 16;
    char *segment = arena_alloc(n);
    snprintf(segment, n, "%s%s%d", name, sep, v);
    return rt_geometry_prefix(a, segment);
}

RtGeometry *rt_geometry_prefix_index(RtGeometry *a,
                                     const char *name, float index) {
    return geometry_prefix_number(a, name, "/", index);
}

RtGeometry *rt_geometry_prefix_numbered(RtGeometry *a,
                                        const char *stem,
                                        float number) {
    return geometry_prefix_number(a, stem, "", number);
}

static int geometry_path_matches(const char *path,
                                 const char *query) {
    if (!path)
        return 0;
    size_t qlen = strlen(query);
    return strncmp(path, query, qlen) == 0 &&
           (path[qlen] == '\0' || path[qlen] == '/');
}

static int geometry_face_matches(RtGeometry *a, int face,
                                 const char *query) {
    return geometry_path_matches(
        a->face_path[face] >= 0 ? a->paths[a->face_path[face]]
                                : NULL,
        query);
}

/* Keep the faces matching query (or, inverted, the rest),
 * compacting vertices to those still referenced -- so bounds
 * of a selection measure the selection, not the source mesh.
 * UVs ride along; material/path tables are rebuilt from the
 * kept faces only (first-appearance order), so no table entry
 * outlives its last face. */
static RtGeometry *geometry_filter_path_impl(RtGeometry *a,
                                             const char *query,
                                             int invert) {
    int nkept = 0;
    for (int i = 0; i < a->fcount; i++)
        if (geometry_face_matches(a, i, query) != invert)
            nkept++;
    int *vremap = malloc(sizeof(int) *
                         (size_t)(a->vcount ? a->vcount : 1));
    for (int i = 0; i < a->vcount; i++)
        vremap[i] = -1;
    int nv = 0;
    for (int i = 0; i < a->fcount; i++) {
        if (geometry_face_matches(a, i, query) == invert)
            continue;
        for (int k = 0; k < 3; k++) {
            int v = a->faces[3 * i + k];
            if (vremap[v] < 0)
                vremap[v] = nv++;
        }
    }
    RtGeometry *g = geometry_alloc_uv(nv, nkept, a->has_uv);
    for (int i = 0; i < a->vcount; i++) {
        if (vremap[i] < 0)
            continue;
        memcpy(&g->verts[3 * vremap[i]], &a->verts[3 * i],
               sizeof(float) * 3);
        if (a->has_uv)
            memcpy(&g->uvs[2 * vremap[i]], &a->uvs[2 * i],
                   sizeof(float) * 2);
    }
    int j = 0;
    for (int i = 0; i < a->fcount; i++) {
        if (geometry_face_matches(a, i, query) == invert)
            continue;
        for (int k = 0; k < 3; k++)
            g->faces[3 * j + k] = vremap[a->faces[3 * i + k]];
        if (a->face_mat[i] >= 0)
            g->face_mat[j] = geometry_add_material(
                g, a->materials[a->face_mat[i]]);
        if (a->face_path[i] >= 0)
            g->face_path[j] = geometry_add_path(
                g, a->paths[a->face_path[i]]);
        j++;
    }
    free(vremap);
    return g;
}

RtGeometry *rt_geometry_filter_path(RtGeometry *a,
                                    const char *path) {
    return geometry_filter_path_impl(a, path, 0);
}

RtGeometry *rt_geometry_without_path(RtGeometry *a,
                                     const char *path) {
    return geometry_filter_path_impl(a, path, 1);
}

float rt_geometry_count_path(RtGeometry *a, const char *path) {
    int n = 0;
    for (int i = 0; i < a->fcount; i++)
        if (geometry_face_matches(a, i, path))
            n++;
    return (float)n;
}

/* Path coverage queries, mirroring the material pair: faces in
 * a named group vs pathless. Their sum is geometry_face_count;
 * the empty mesh is 0 / 0. */
float rt_geometry_pathed_face_count(RtGeometry *a) {
    int n = 0;
    for (int i = 0; i < a->fcount; i++)
        if (a->face_path[i] >= 0) n++;
    return (float)n;
}

float rt_geometry_unpathed_face_count(RtGeometry *a) {
    int n = 0;
    for (int i = 0; i < a->fcount; i++)
        if (a->face_path[i] < 0) n++;
    return (float)n;
}

/* ---- UV assignment (v0.72) ----
 * Explicit, like material assignment: generation operations
 * never assign UVs, so existing scenes' numeric output is
 * unchanged. Four projections cover the bake use cases:
 *  - planar: uv = (x, z) * scale, top-down for floors / roofs /
 *    terrain. v grows with +z (image-down = +z when the floor
 *    is viewed from above with +x right and +z toward viewer).
 *  - cylindrical: u = atan2(z, x) / (2 pi) in [0, 1) around
 *    the Y axis (u = 0 at +x, growing toward +z), v = -y *
 *    v_scale, so v grows downward as y decreases (glTF image
 *    convention). Lathe / cylinder / vase shapes: stacked bands
 *    share u per angle and v by height, so the assignment is
 *    continuous across band seams. The u seam itself sits on
 *    the +X meridian (u jumps 1 -> 0 there); since v0.89 the
 *    assignment splits seam vertices (see below) so no face
 *    interpolates across the whole texture.
 *  - spherical (v0.87): latitude/longitude about the origin,
 *    u as cylindrical, v = acos(y / r) / pi in [0, 1] (0 at
 *    the +Y pole, 1 at -Y). Already normalized, so no scale
 *    argument; globes / sky domes / round props. Same u seam
 *    on the +X meridian as cylindrical, split the same way;
 *    at the poles u is degenerate (the pole vertex gets u = 0
 *    and its triangles pinch across the texture, the usual
 *    lat-long behavior -- seam-adjacent pole triangles are
 *    the exception, their pole corner shifts to u = 1 with
 *    the split). Assign in local space centered on the
 *    origin, then place: transform preserves UVs. A vertex at
 *    the origin has no direction and gets (0, 0.5).
 * Seam split (v0.89, cylindrical / spherical): a face whose
 * corner u values span more than 0.5 crosses the seam (the
 * tessellation is assumed finer than a half turn per face;
 * a coarser face is read the short way around). Its low-u
 * corners are rewired to duplicated vertices carrying u + 1,
 * so seam faces read continuous u (e.g. 0.98..1.02) and
 * plain interpolation / rasterization is correct under a
 * REPEAT sampler -- the bake tool's pixel
 * modulo and the GLB sampler it emits already repeat, so
 * neither bake --wrap nor render --texture-wrap-u is needed
 * for UVs assigned here (both remain for legacy unsplit
 * UVs). Original vertices keep their order and values;
 * duplicates append in face/corner first-use order, and a
 * mesh with no seam-crossing face is byte-identical to the
 * pre-v0.89 assignment. The cost is the box projection's:
 * duplicated seam vertices break index watertightness, so
 * geometry_closed reads false afterwards when a split
 * happened -- check closedness before assigning, and weld
 * before assigning too (welding afterwards collapses the
 * seam copies back together). Faces whose corners genuinely
 * spread over more than a half turn of longitude (boxes
 * straddling a pole, say) stay wide in u under any branch
 * choice; that is the lat-long pole pinch, not the seam.
 *  - box (v0.87): per-face dominant-axis projection (the DCC
 *    "box mapping"): each face projects along its normal's
 *    largest component, uv = the other two coordinates *
 *    scale, oriented so the texture reads unmirrored from
 *    outside each face (+Y matches planar). All faces share
 *    one texture space, so this is for tiling / repeating
 *    textures on crates, blocks, rocks -- baking per-face
 *    colors through it only works when the pattern agrees in
 *    uv space on every face. A vertex shared by faces with
 *    different projections is split per projection (a sharp
 *    box goes 8 -> 24 vertices), so geometry_closed (index
 *    watertightness) reads false afterwards: check closedness
 *    before assigning, as welding afterwards would collapse
 *    the seams' UVs. Ties in the dominant axis resolve in
 *    x, y, z order; a degenerate (zero-area) face projects
 *    as +Y.
 * Triplanar mapping is deliberately absent: it blends three
 * texture samples by normal weights at shading time, which a
 * per-vertex UV attribute cannot represent; it belongs to a
 * future material-shader path, and box projection is the
 * bakeable / exportable approximation.
 * geometry_uv_transform then scales/offsets into [0, 1] (or a
 * tile range); it requires existing UVs and errors otherwise,
 * never silently inventing a constant attribute. Assignment
 * replaces any previous UVs. Non-finite scale factors produce
 * non-finite UVs as stated; nothing is clamped. */

int rt_geometry_has_uv(RtGeometry *a) { return a->has_uv; }

static RtGeometry *geometry_uv_clone(RtGeometry *a) {
    RtGeometry *g = geometry_alloc_uv(a->vcount, a->fcount, 1);
    if (a->vcount)
        memcpy(g->verts, a->verts,
               sizeof(float) * 3 * (size_t)a->vcount);
    if (a->fcount)
        memcpy(g->faces, a->faces,
               sizeof(int) * 3 * (size_t)a->fcount);
    geometry_copy_face_slots(g, 0, a);
    return g;
}

RtGeometry *rt_geometry_uv_planar(RtGeometry *a, float scale) {
    RtGeometry *g = geometry_uv_clone(a);
    for (int i = 0; i < a->vcount; i++) {
        g->uvs[2 * i] = a->verts[3 * i] * scale;
        g->uvs[2 * i + 1] = a->verts[3 * i + 2] * scale;
    }
    return g;
}

/* Build the result of a cylindrical / spherical assignment
 * from per-vertex base UVs (u in [0, 1)), splitting seam
 * vertices as described in the section comment. base_uvs is
 * malloc'd by the caller and freed here. */
static RtGeometry *geometry_uv_seam_split(RtGeometry *a,
                                          float *base_uvs) {
    int *dup = malloc(sizeof(int) *
                      (size_t)(a->vcount ? a->vcount : 1));
    for (int i = 0; i < a->vcount; i++) dup[i] = -1;
    int ndup = 0;
    for (int i = 0; i < a->fcount; i++) {
        float umin = 0.0f, umax = 0.0f;
        for (int k = 0; k < 3; k++) {
            float u = base_uvs[2 * a->faces[3 * i + k]];
            if (k == 0 || u < umin) umin = u;
            if (k == 0 || u > umax) umax = u;
        }
        if (!(umax - umin > 0.5f)) continue;
        for (int k = 0; k < 3; k++) {
            int v = a->faces[3 * i + k];
            if (base_uvs[2 * v] < 0.5f && dup[v] < 0)
                dup[v] = ndup++;
        }
    }
    RtGeometry *g = geometry_alloc_uv(a->vcount + ndup,
                                      a->fcount, 1);
    if (a->vcount) {
        memcpy(g->verts, a->verts,
               sizeof(float) * 3 * (size_t)a->vcount);
        memcpy(g->uvs, base_uvs,
               sizeof(float) * 2 * (size_t)a->vcount);
    }
    for (int v = 0; v < a->vcount; v++) {
        if (dup[v] < 0) continue;
        int id = a->vcount + dup[v];
        memcpy(&g->verts[3 * id], &a->verts[3 * v],
               sizeof(float) * 3);
        g->uvs[2 * id] = base_uvs[2 * v] + 1.0f;
        g->uvs[2 * id + 1] = base_uvs[2 * v + 1];
    }
    for (int i = 0; i < a->fcount; i++) {
        float umin = 0.0f, umax = 0.0f;
        for (int k = 0; k < 3; k++) {
            float u = base_uvs[2 * a->faces[3 * i + k]];
            if (k == 0 || u < umin) umin = u;
            if (k == 0 || u > umax) umax = u;
        }
        int crosses = umax - umin > 0.5f;
        for (int k = 0; k < 3; k++) {
            int v = a->faces[3 * i + k];
            g->faces[3 * i + k] =
                crosses && base_uvs[2 * v] < 0.5f
                    ? a->vcount + dup[v]
                    : v;
        }
    }
    geometry_copy_face_slots(g, 0, a);
    free(dup);
    free(base_uvs);
    return g;
}

RtGeometry *rt_geometry_uv_cylindrical(RtGeometry *a,
                                       float v_scale) {
    float *uvs = malloc(sizeof(float) * 2 *
                        (size_t)(a->vcount ? a->vcount : 1));
    for (int i = 0; i < a->vcount; i++) {
        float x = a->verts[3 * i];
        float z = a->verts[3 * i + 2];
        float u = rt_atan2f(z, x) / 6.283185307179586f;
        if (u < 0.0f) u += 1.0f;
        uvs[2 * i] = u;
        uvs[2 * i + 1] = -a->verts[3 * i + 1] * v_scale;
    }
    return geometry_uv_seam_split(a, uvs);
}

RtGeometry *rt_geometry_uv_spherical(RtGeometry *a) {
    float *uvs = malloc(sizeof(float) * 2 *
                        (size_t)(a->vcount ? a->vcount : 1));
    for (int i = 0; i < a->vcount; i++) {
        float x = a->verts[3 * i];
        float y = a->verts[3 * i + 1];
        float z = a->verts[3 * i + 2];
        double r = sqrt((double)x * x + (double)y * y +
                        (double)z * z);
        if (r == 0.0) {
            uvs[2 * i] = 0.0f;
            uvs[2 * i + 1] = 0.5f;
            continue;
        }
        float u = rt_atan2f(z, x) / 6.283185307179586f;
        if (u < 0.0f) u += 1.0f;
        double c = (double)y / r;
        if (c > 1.0) c = 1.0;
        if (c < -1.0) c = -1.0;
        uvs[2 * i] = u;
        uvs[2 * i + 1] =
            rt_acosf((float)c) / 3.141592653589793f;
    }
    return geometry_uv_seam_split(a, uvs);
}

/* Box projection ids: 0 +X, 1 -X, 2 +Y, 3 -Y, 4 +Z, 5 -Z.
 * The uv formulas orient each face's texture unmirrored as
 * seen from outside (screen right x screen down = view
 * direction); +Y is exactly the planar projection. */
static void geometry_uv_box_point(int proj, const float *p,
                                  float scale, float *uv) {
    switch (proj) {
    case 0: uv[0] = -p[2] * scale; uv[1] = -p[1] * scale; break;
    case 1: uv[0] =  p[2] * scale; uv[1] = -p[1] * scale; break;
    case 2: uv[0] =  p[0] * scale; uv[1] =  p[2] * scale; break;
    case 3: uv[0] =  p[0] * scale; uv[1] = -p[2] * scale; break;
    case 4: uv[0] =  p[0] * scale; uv[1] = -p[1] * scale; break;
    default: uv[0] = -p[0] * scale; uv[1] = -p[1] * scale; break;
    }
}

RtGeometry *rt_geometry_uv_box(RtGeometry *a, float scale) {
    /* Face projection from the winding normal; dominant axis,
     * ties resolve x, then y, then z (strict > keeps the
     * earlier axis); a degenerate face has a zero normal and
     * falls through to +Y. */
    int *proj = malloc(sizeof(int) *
                       (size_t)(a->fcount ? a->fcount : 1));
    for (int i = 0; i < a->fcount; i++) {
        const float *p = &a->verts[3 * a->faces[3 * i]];
        const float *q = &a->verts[3 * a->faces[3 * i + 1]];
        const float *r = &a->verts[3 * a->faces[3 * i + 2]];
        double e1[3], e2[3], n[3];
        for (int k = 0; k < 3; k++) {
            e1[k] = (double)q[k] - p[k];
            e2[k] = (double)r[k] - p[k];
        }
        n[0] = e1[1] * e2[2] - e1[2] * e2[1];
        n[1] = e1[2] * e2[0] - e1[0] * e2[2];
        n[2] = e1[0] * e2[1] - e1[1] * e2[0];
        int axis = 0;
        for (int k = 1; k < 3; k++)
            if (fabs(n[k]) > fabs(n[axis])) axis = k;
        if (n[0] == 0.0 && n[1] == 0.0 && n[2] == 0.0)
            proj[i] = 2;
        else
            proj[i] = 2 * axis + (n[axis] < 0.0 ? 1 : 0);
    }
    /* Split vertices per (vertex, projection): a vertex shared
     * by faces with the same projection stays shared, so a
     * smooth mesh only splits along projection boundaries.
     * New indices are assigned in face/corner first-use order
     * (deterministic). Unreferenced vertices are dropped, as
     * in the path-selection operations. */
    int *map = malloc(sizeof(int) * 6 *
                      (size_t)(a->vcount ? a->vcount : 1));
    for (int i = 0; i < 6 * a->vcount; i++) map[i] = -1;
    int *new_src = malloc(sizeof(int) * 3 *
                          (size_t)(a->fcount ? a->fcount : 1));
    int *new_proj = malloc(sizeof(int) * 3 *
                           (size_t)(a->fcount ? a->fcount : 1));
    int *new_faces = malloc(sizeof(int) * 3 *
                            (size_t)(a->fcount ? a->fcount : 1));
    int nv = 0;
    for (int i = 0; i < a->fcount; i++)
        for (int k = 0; k < 3; k++) {
            int v = a->faces[3 * i + k];
            int id = map[6 * v + proj[i]];
            if (id < 0) {
                id = nv++;
                map[6 * v + proj[i]] = id;
                new_src[id] = v;
                new_proj[id] = proj[i];
            }
            new_faces[3 * i + k] = id;
        }
    RtGeometry *g = geometry_alloc_uv(nv, a->fcount, 1);
    for (int i = 0; i < nv; i++) {
        const float *p = &a->verts[3 * new_src[i]];
        g->verts[3 * i] = p[0];
        g->verts[3 * i + 1] = p[1];
        g->verts[3 * i + 2] = p[2];
        geometry_uv_box_point(new_proj[i], p, scale,
                              &g->uvs[2 * i]);
    }
    if (a->fcount)
        memcpy(g->faces, new_faces,
               sizeof(int) * 3 * (size_t)a->fcount);
    geometry_copy_face_slots(g, 0, a);
    free(proj);
    free(map);
    free(new_src);
    free(new_proj);
    free(new_faces);
    return g;
}

RtGeometry *rt_geometry_uv_transform(RtGeometry *a, float su,
                                     float sv, float ou, float ov) {
    if (!a->has_uv) {
        fflush(stdout);
        fprintf(stderr,
                "error: geometry_uv_transform: geometry has no "
                "UVs; assign them first with geometry_uv_planar, "
                "geometry_uv_cylindrical, geometry_uv_spherical "
                "or geometry_uv_box\n");
        exit(1);
    }
    RtGeometry *g = geometry_clone(a);
    for (int i = 0; i < a->vcount; i++) {
        g->uvs[2 * i] = a->uvs[2 * i] * su + ou;
        g->uvs[2 * i + 1] = a->uvs[2 * i + 1] * sv + ov;
    }
    return g;
}

void rt_geometry_bounds(RtGeometry *a, float *mn, float *mx) {
    bounds_init(mn, mx);
    for (int i = 0; i < a->vcount; i++)
        for (int axis = 0; axis < 3; axis++) {
            float v = a->verts[3 * i + axis];
            if (v < mn[axis]) mn[axis] = v;
            if (v > mx[axis]) mx[axis] = v;
        }
}

/* ---- geometry interference queries (v0.75) ----
 *
 * AABB-proxy penetration, the mesh counterpart of
 * rt_instances_overlap: faces are grouped by provenance path
 * (pathless faces form one group), each group gets the AABB of
 * its face vertices, and the reported value is the deepest
 * group pair's minimum-axis overlap depth (> 0 interfering,
 * 0 touching, < 0 separated; empty side = -inf, as for
 * instances). Grouping by path is what makes the proxy useful
 * on merged furniture: a whole-mesh AABB would report the
 * chair inside the table's bounding box even when no part
 * touches. It stays a proxy -- AABBs of rotated / concave
 * groups can overlap without the surfaces touching (false
 * positives), but touching surfaces always overlap in AABB
 * (no false negatives). Exact mesh-mesh intersection is out of
 * scope; name the parts with geometry_prefix and the proxy
 * granularity follows the naming. */
typedef struct {
    float mn[3], mx[3];
} RtAabb;

static RtAabb *geometry_group_bounds(RtGeometry *a, int *out_n) {
    /* one group per distinct path slot, plus slot -1; indexed
     * by slot + 1, compacted to the groups that have faces */
    int slots = a->pcount + 1;
    RtAabb *all = malloc(sizeof(RtAabb) * (size_t)slots);
    int *seen = calloc((size_t)slots, sizeof(int));
    for (int i = 0; i < slots; i++)
        bounds_init(all[i].mn, all[i].mx);
    for (int i = 0; i < a->fcount; i++) {
        int gi = a->face_path[i] + 1;
        seen[gi] = 1;
        for (int k = 0; k < 3; k++) {
            const float *v = &a->verts[3 * a->faces[3 * i + k]];
            for (int axis = 0; axis < 3; axis++) {
                if (v[axis] < all[gi].mn[axis])
                    all[gi].mn[axis] = v[axis];
                if (v[axis] > all[gi].mx[axis])
                    all[gi].mx[axis] = v[axis];
            }
        }
    }
    int n = 0;
    for (int i = 0; i < slots; i++)
        if (seen[i])
            all[n++] = all[i];
    free(seen);
    *out_n = n;
    return all;
}

static float aabb_penetration(const RtAabb *a, const RtAabb *b) {
    float pen = INFINITY;
    for (int axis = 0; axis < 3; axis++) {
        float hi = a->mx[axis] < b->mx[axis] ? a->mx[axis]
                                             : b->mx[axis];
        float lo = a->mn[axis] > b->mn[axis] ? a->mn[axis]
                                             : b->mn[axis];
        float depth = hi - lo;
        if (depth < pen)
            pen = depth;
    }
    return pen;
}

float rt_geometry_penetration(RtGeometry *a, RtGeometry *b) {
    if (a->fcount == 0 || b->fcount == 0)
        return -INFINITY;
    int na, nb;
    RtAabb *ga = geometry_group_bounds(a, &na);
    RtAabb *gb = geometry_group_bounds(b, &nb);
    float best = -INFINITY;
    for (int i = 0; i < na; i++)
        for (int j = 0; j < nb; j++) {
            float pen = aabb_penetration(&ga[i], &gb[j]);
            if (pen > best)
                best = pen;
        }
    free(ga);
    free(gb);
    return best;
}

/* Mesh groups against instance parts: each part's AABB is its
 * transformed unit box, as in rt_instances_overlap. */
float rt_geometry_instances_penetration(RtGeometry *g,
                                        RtInstances *parts) {
    if (g->fcount == 0 || parts->count == 0)
        return -INFINITY;
    int ng;
    RtAabb *groups = geometry_group_bounds(g, &ng);
    float best = -INFINITY;
    for (int i = 0; i < parts->count; i++) {
        RtAabb part;
        bounds_init(part.mn, part.mx);
        bounds_grow(parts->items[i].m, part.mn, part.mx);
        for (int j = 0; j < ng; j++) {
            float pen = aabb_penetration(&groups[j], &part);
            if (pen > best)
                best = pen;
        }
    }
    free(groups);
    return best;
}

/* ---- exact mesh distance / intersection (v0.97) ----
 *
 * geometry_distance(a, b) is the exact minimum distance between
 * the two surfaces (triangle soups; provenance paths and
 * materials are ignored -- select first with
 * geometry_filter_path to ask about one part). It is >= 0:
 * touching or intersecting surfaces give 0, and distinguishing
 * the two is geometry_intersects(a, b), the exact
 * triangle-triangle intersection test the distance computation
 * needs anyway (an edge crossing a face interior has positive
 * vertex/edge candidate distances, so intersection must be
 * tested explicitly). No negative penetration depth: the
 * minimum translation that separates two meshes is a much
 * heavier definition, and the AABB proxy
 * (geometry_penetration) already gives a signed estimate.
 * Containment without surface contact is not intersection:
 * a small mesh inside a big one reports the gap to the wall.
 * Empty on either side: distance +inf (the mirror of
 * penetration's -inf), intersects false.
 *
 * Acceleration: a BVH over each mesh's triangles (median split
 * on the largest centroid-extent axis, index tie-break, leaf
 * <= 8), then a dual traversal pruning node pairs whose AABB
 * distance lower bound cannot beat the current best. Build is
 * O(n log n); the query is output-sensitive -- worst case is
 * still the face-count product for surfaces interleaved within
 * the final gap over a large area, but separated or touching
 * parts prune hard (best = 0 exits at once). All arithmetic is
 * double over the float inputs, traversal order is fixed, and
 * the minimum is order-independent, so results are
 * deterministic and identical on native and Wasm. */

typedef struct {
    double x, y, z;
} D3;

static D3 d3_make(double x, double y, double z) {
    D3 v = {x, y, z};
    return v;
}
static D3 d3_sub(D3 a, D3 b) {
    return d3_make(a.x - b.x, a.y - b.y, a.z - b.z);
}
static D3 d3_add_scaled(D3 a, D3 b, double s) {
    return d3_make(a.x + b.x * s, a.y + b.y * s, a.z + b.z * s);
}
static double d3_dot(D3 a, D3 b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}
static D3 d3_cross(D3 a, D3 b) {
    return d3_make(a.y * b.z - a.z * b.y,
                   a.z * b.x - a.x * b.z,
                   a.x * b.y - a.y * b.x);
}
static double d3_len2(D3 a) { return d3_dot(a, a); }

static D3 tri_vert(RtGeometry *g, int face, int k) {
    const float *v = &g->verts[3 * g->faces[3 * face + k]];
    return d3_make(v[0], v[1], v[2]);
}

static double point_seg_dist2(D3 p, D3 a, D3 b) {
    D3 ab = d3_sub(b, a);
    double denom = d3_len2(ab);
    double t = denom > 0.0 ? d3_dot(d3_sub(p, a), ab) / denom
                           : 0.0;
    if (t < 0.0) t = 0.0;
    if (t > 1.0) t = 1.0;
    return d3_len2(d3_sub(p, d3_add_scaled(a, ab, t)));
}

/* Closest point on triangle (Ericson, Real-Time Collision
 * Detection 5.1.5), squared distance. Degenerate (zero-area)
 * triangles fall back to their three edges. */
static double point_tri_dist2(D3 p, D3 a, D3 b, D3 c) {
    D3 ab = d3_sub(b, a), ac = d3_sub(c, a);
    if (d3_len2(d3_cross(ab, ac)) == 0.0) {
        double d = point_seg_dist2(p, a, b);
        double d2 = point_seg_dist2(p, b, c);
        if (d2 < d) d = d2;
        d2 = point_seg_dist2(p, c, a);
        if (d2 < d) d = d2;
        return d;
    }
    D3 ap = d3_sub(p, a);
    double d1 = d3_dot(ab, ap), d2 = d3_dot(ac, ap);
    if (d1 <= 0.0 && d2 <= 0.0)
        return d3_len2(ap);
    D3 bp = d3_sub(p, b);
    double d3 = d3_dot(ab, bp), d4 = d3_dot(ac, bp);
    if (d3 >= 0.0 && d4 <= d3)
        return d3_len2(bp);
    double vc = d1 * d4 - d3 * d2;
    if (vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0) {
        double v = d1 / (d1 - d3);
        return d3_len2(d3_sub(p, d3_add_scaled(a, ab, v)));
    }
    D3 cp = d3_sub(p, c);
    double d5 = d3_dot(ab, cp), d6 = d3_dot(ac, cp);
    if (d6 >= 0.0 && d5 <= d6)
        return d3_len2(cp);
    double vb = d5 * d2 - d1 * d6;
    if (vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0) {
        double w = d2 / (d2 - d6);
        return d3_len2(d3_sub(p, d3_add_scaled(a, ac, w)));
    }
    double va = d3 * d6 - d5 * d4;
    if (va <= 0.0 && d4 - d3 >= 0.0 && d5 - d6 >= 0.0) {
        double w = (d4 - d3) / ((d4 - d3) + (d5 - d6));
        return d3_len2(
            d3_sub(p, d3_add_scaled(b, d3_sub(c, b), w)));
    }
    double denom = 1.0 / (va + vb + vc);
    double v = vb * denom, w = vc * denom;
    D3 q = d3_add_scaled(d3_add_scaled(a, ab, v), ac, w);
    return d3_len2(d3_sub(p, q));
}

/* Segment-segment squared distance (Ericson 5.1.9). */
static double seg_seg_dist2(D3 p1, D3 q1, D3 p2, D3 q2) {
    D3 d1 = d3_sub(q1, p1), d2 = d3_sub(q2, p2);
    D3 r = d3_sub(p1, p2);
    double a = d3_len2(d1), e = d3_len2(d2);
    double f = d3_dot(d2, r);
    double s, t;
    if (a <= 0.0 && e <= 0.0)
        return d3_len2(r);
    if (a <= 0.0) {
        s = 0.0;
        t = f / e;
    } else {
        double c = d3_dot(d1, r);
        if (e <= 0.0) {
            t = 0.0;
            s = -c / a;
        } else {
            double b = d3_dot(d1, d2);
            double denom = a * e - b * b;
            s = denom > 0.0 ? (b * f - c * e) / denom : 0.0;
            if (s < 0.0) s = 0.0;
            if (s > 1.0) s = 1.0;
            t = (b * s + f) / e;
            if (t < 0.0) {
                t = 0.0;
                s = -c / a;
                if (s < 0.0) s = 0.0;
                if (s > 1.0) s = 1.0;
            } else if (t > 1.0) {
                t = 1.0;
                s = (b - c) / a;
                if (s < 0.0) s = 0.0;
                if (s > 1.0) s = 1.0;
            }
        }
    }
    if (t < 0.0) t = 0.0;
    if (t > 1.0) t = 1.0;
    D3 c1 = d3_add_scaled(p1, d1, s);
    D3 c2 = d3_add_scaled(p2, d2, t);
    return d3_len2(d3_sub(c1, c2));
}

/* Intersection tolerance in meters: authored contact (a part
 * resting exactly on another) must read as intersecting, and
 * float inputs converted to double keep exact contacts exact;
 * 1e-9 only absorbs the arithmetic rounding. */
#define DIST_TOL 1e-9

/* 2D helpers for the coplanar segment/triangle case, projected
 * onto the plane's dominant axis. */
static void project2(D3 p, int drop, double *u, double *v) {
    double c[3] = {p.x, p.y, p.z};
    *u = c[(drop + 1) % 3];
    *v = c[(drop + 2) % 3];
}
static double orient2(double ax, double ay, double bx, double by,
                      double cx, double cy) {
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
}
static int seg_seg_intersect2(double ax, double ay, double bx,
                              double by, double cx, double cy,
                              double dx, double dy) {
    double o1 = orient2(ax, ay, bx, by, cx, cy);
    double o2 = orient2(ax, ay, bx, by, dx, dy);
    double o3 = orient2(cx, cy, dx, dy, ax, ay);
    double o4 = orient2(cx, cy, dx, dy, bx, by);
    double eps = 1e-12;
    if (((o1 > eps && o2 < -eps) || (o1 < -eps && o2 > eps))
            && ((o3 > eps && o4 < -eps)
                || (o3 < -eps && o4 > eps)))
        return 1;
    /* Collinear / endpoint contact: bounding-box overlap of
     * the projections on both axes. */
    if (fabs(o1) <= eps || fabs(o2) <= eps || fabs(o3) <= eps
            || fabs(o4) <= eps) {
        double mnx1 = ax < bx ? ax : bx, mxx1 = ax > bx ? ax : bx;
        double mnx2 = cx < dx ? cx : dx, mxx2 = cx > dx ? cx : dx;
        double mny1 = ay < by ? ay : by, mxy1 = ay > by ? ay : by;
        double mny2 = cy < dy ? cy : dy, mxy2 = cy > dy ? cy : dy;
        return mnx1 <= mxx2 + DIST_TOL && mnx2 <= mxx1 + DIST_TOL
            && mny1 <= mxy2 + DIST_TOL
            && mny2 <= mxy1 + DIST_TOL;
    }
    return 0;
}
static int point_in_tri2(double px, double py, double ax,
                         double ay, double bx, double by,
                         double cx, double cy) {
    double o1 = orient2(ax, ay, bx, by, px, py);
    double o2 = orient2(bx, by, cx, cy, px, py);
    double o3 = orient2(cx, cy, ax, ay, px, py);
    double eps = 1e-12;
    return (o1 >= -eps && o2 >= -eps && o3 >= -eps)
        || (o1 <= eps && o2 <= eps && o3 <= eps);
}

static int seg_tri_intersect(D3 p, D3 q, D3 a, D3 b, D3 c) {
    D3 ab = d3_sub(b, a), ac = d3_sub(c, a);
    D3 n = d3_cross(ab, ac);
    double nlen2 = d3_len2(n);
    if (nlen2 == 0.0) {
        /* Degenerate triangle: its three edges. */
        return seg_seg_dist2(p, q, a, b) <= DIST_TOL * DIST_TOL
            || seg_seg_dist2(p, q, b, c) <= DIST_TOL * DIST_TOL
            || seg_seg_dist2(p, q, c, a) <= DIST_TOL * DIST_TOL;
    }
    double nlen = sqrt(nlen2);
    double dp = d3_dot(n, d3_sub(p, a)) / nlen;
    double dq = d3_dot(n, d3_sub(q, a)) / nlen;
    if ((dp > DIST_TOL && dq > DIST_TOL)
            || (dp < -DIST_TOL && dq < -DIST_TOL))
        return 0;
    if (fabs(dp) <= DIST_TOL && fabs(dq) <= DIST_TOL) {
        /* Coplanar: 2D segment vs triangle. */
        double anx = fabs(n.x), any = fabs(n.y), anz = fabs(n.z);
        int drop = anx >= any && anx >= anz ? 0
                   : any >= anz             ? 1
                                            : 2;
        double pu, pv, qu, qv, au, av, bu, bv, cu, cv;
        project2(p, drop, &pu, &pv);
        project2(q, drop, &qu, &qv);
        project2(a, drop, &au, &av);
        project2(b, drop, &bu, &bv);
        project2(c, drop, &cu, &cv);
        return point_in_tri2(pu, pv, au, av, bu, bv, cu, cv)
            || point_in_tri2(qu, qv, au, av, bu, bv, cu, cv)
            || seg_seg_intersect2(pu, pv, qu, qv, au, av, bu, bv)
            || seg_seg_intersect2(pu, pv, qu, qv, bu, bv, cu, cv)
            || seg_seg_intersect2(pu, pv, qu, qv, cu, cv, au, av);
    }
    double t = dp / (dp - dq);
    if (t < 0.0) t = 0.0;
    if (t > 1.0) t = 1.0;
    D3 hit = d3_add_scaled(p, d3_sub(q, p), t);
    /* Barycentric inside test (Ericson 5.1.5 quantities). */
    D3 ap = d3_sub(hit, a);
    double d00 = d3_len2(ab), d01 = d3_dot(ab, ac);
    double d11 = d3_len2(ac);
    double d20 = d3_dot(ap, ab), d21 = d3_dot(ap, ac);
    double denom = d00 * d11 - d01 * d01;
    if (denom == 0.0)
        return 0;
    double v = (d11 * d20 - d01 * d21) / denom;
    double w = (d00 * d21 - d01 * d20) / denom;
    double eps = 1e-9;
    return v >= -eps && w >= -eps && v + w <= 1.0 + eps;
}

static int tri_tri_intersect(D3 a0, D3 a1, D3 a2, D3 b0, D3 b1,
                             D3 b2) {
    /* Any intersection segment has an endpoint on an edge of
     * one triangle inside the other (coplanar containment
     * included via the coplanar segment test). */
    return seg_tri_intersect(a0, a1, b0, b1, b2)
        || seg_tri_intersect(a1, a2, b0, b1, b2)
        || seg_tri_intersect(a2, a0, b0, b1, b2)
        || seg_tri_intersect(b0, b1, a0, a1, a2)
        || seg_tri_intersect(b1, b2, a0, a1, a2)
        || seg_tri_intersect(b2, b0, a0, a1, a2);
}

static double tri_tri_dist2(D3 a0, D3 a1, D3 a2, D3 b0, D3 b1,
                            D3 b2) {
    if (tri_tri_intersect(a0, a1, a2, b0, b1, b2))
        return 0.0;
    /* Disjoint triangles: the closest feature pair is
     * vertex-face or edge-edge. */
    double best = point_tri_dist2(a0, b0, b1, b2);
    double d;
    d = point_tri_dist2(a1, b0, b1, b2);
    if (d < best) best = d;
    d = point_tri_dist2(a2, b0, b1, b2);
    if (d < best) best = d;
    d = point_tri_dist2(b0, a0, a1, a2);
    if (d < best) best = d;
    d = point_tri_dist2(b1, a0, a1, a2);
    if (d < best) best = d;
    d = point_tri_dist2(b2, a0, a1, a2);
    if (d < best) best = d;
    const D3 ae[3][2] = {{a0, a1}, {a1, a2}, {a2, a0}};
    const D3 be[3][2] = {{b0, b1}, {b1, b2}, {b2, b0}};
    for (int i = 0; i < 3; i++)
        for (int j = 0; j < 3; j++) {
            d = seg_seg_dist2(ae[i][0], ae[i][1], be[j][0],
                              be[j][1]);
            if (d < best) best = d;
        }
    return best;
}

typedef struct {
    float mn[3], mx[3];
    int left, right; /* child node indices; left < 0 = leaf */
    int start, count; /* face range in order[] (leaf) */
} DistNode;

typedef struct {
    RtGeometry *g;
    int *order;   /* face indices, permuted by the build */
    float *cent;  /* 3 * fcount triangle centroids */
    DistNode *nodes;
    int nnodes, cap;
} DistBvh;

/* Build ordering key: centroid coordinate on the split axis,
 * face index as tie-break (a total order, so the tree shape is
 * deterministic). Median split by quickselect partition --
 * sorting every node range would cost O(n log^2 n). */
static int dist_face_less(const DistBvh *bvh, int axis, int a,
                          int b) {
    float ca = bvh->cent[3 * a + axis];
    float cb = bvh->cent[3 * b + axis];
    if (ca != cb) return ca < cb;
    return a < b;
}

static void dist_median_partition(DistBvh *bvh, int axis,
                                  int start, int count, int kth) {
    int lo = start, hi = start + count - 1;
    int target = start + kth;
    /* Median-of-three pivot quickselect; the iteration cap
     * falls back to a plain insertion sort of the remaining
     * range so a pathological pivot sequence stays bounded. */
    for (int iter = 0; lo < hi; iter++) {
        if (iter > 64) {
            for (int i = lo + 1; i <= hi; i++) {
                int v = bvh->order[i], j = i - 1;
                while (j >= lo
                       && dist_face_less(bvh, axis, v,
                                         bvh->order[j])) {
                    bvh->order[j + 1] = bvh->order[j];
                    j--;
                }
                bvh->order[j + 1] = v;
            }
            return;
        }
        int mid = lo + (hi - lo) / 2;
        int x = bvh->order[lo], y = bvh->order[mid],
            z = bvh->order[hi];
        int pivot = dist_face_less(bvh, axis, x, y)
            ? (dist_face_less(bvh, axis, y, z) ? y
               : dist_face_less(bvh, axis, x, z) ? z : x)
            : (dist_face_less(bvh, axis, x, z) ? x
               : dist_face_less(bvh, axis, y, z) ? z : y);
        int i = lo, j = hi;
        while (i <= j) {
            while (dist_face_less(bvh, axis, bvh->order[i], pivot))
                i++;
            while (dist_face_less(bvh, axis, pivot, bvh->order[j]))
                j--;
            if (i <= j) {
                int tmp = bvh->order[i];
                bvh->order[i] = bvh->order[j];
                bvh->order[j] = tmp;
                i++;
                j--;
            }
        }
        if (target <= j)
            hi = j;
        else if (target >= i)
            lo = i;
        else
            return;
    }
}

static int dist_bvh_build(DistBvh *bvh, int start, int count) {
    if (bvh->nnodes == bvh->cap) {
        bvh->cap = bvh->cap ? bvh->cap * 2 : 64;
        bvh->nodes = realloc(bvh->nodes,
                             sizeof(DistNode) * (size_t)bvh->cap);
    }
    int self = bvh->nnodes++;
    DistNode *node = &bvh->nodes[self];
    bounds_init(node->mn, node->mx);
    float cmn[3], cmx[3];
    bounds_init(cmn, cmx);
    for (int i = 0; i < count; i++) {
        int f = bvh->order[start + i];
        for (int k = 0; k < 3; k++) {
            const float *v = &bvh->g->verts[3 * bvh->g->faces[3 * f + k]];
            for (int axis = 0; axis < 3; axis++) {
                if (v[axis] < node->mn[axis])
                    node->mn[axis] = v[axis];
                if (v[axis] > node->mx[axis])
                    node->mx[axis] = v[axis];
            }
        }
        for (int axis = 0; axis < 3; axis++) {
            float c = bvh->cent[3 * f + axis];
            if (c < cmn[axis]) cmn[axis] = c;
            if (c > cmx[axis]) cmx[axis] = c;
        }
    }
    node->left = -1;
    node->right = -1;
    node->start = start;
    node->count = count;
    if (count <= 8)
        return self;
    int axis = 0;
    float extent = cmx[0] - cmn[0];
    for (int i = 1; i < 3; i++)
        if (cmx[i] - cmn[i] > extent) {
            extent = cmx[i] - cmn[i];
            axis = i;
        }
    if (extent <= 0.0f)
        return self;
    int half = count / 2;
    dist_median_partition(bvh, axis, start, count, half);
    int left = dist_bvh_build(bvh, start, half);
    int right = dist_bvh_build(bvh, start + half, count - half);
    /* nodes may have been reallocated by the recursion */
    bvh->nodes[self].left = left;
    bvh->nodes[self].right = right;
    return self;
}

static void dist_bvh_init(DistBvh *bvh, RtGeometry *g) {
    bvh->g = g;
    bvh->order = malloc(sizeof(int) * (size_t)g->fcount);
    bvh->cent = malloc(sizeof(float) * 3 * (size_t)g->fcount);
    bvh->nodes = NULL;
    bvh->nnodes = 0;
    bvh->cap = 0;
    for (int f = 0; f < g->fcount; f++) {
        bvh->order[f] = f;
        for (int axis = 0; axis < 3; axis++) {
            float s = 0.0f;
            for (int k = 0; k < 3; k++)
                s += g->verts[3 * g->faces[3 * f + k] + axis];
            bvh->cent[3 * f + axis] = s / 3.0f;
        }
    }
    dist_bvh_build(bvh, 0, g->fcount);
}

static void dist_bvh_free(DistBvh *bvh) {
    free(bvh->order);
    free(bvh->cent);
    free(bvh->nodes);
}

static double aabb_dist2(const DistNode *a, const DistNode *b) {
    double d2 = 0.0;
    for (int axis = 0; axis < 3; axis++) {
        double gap = 0.0;
        if (a->mx[axis] < b->mn[axis])
            gap = (double)b->mn[axis] - a->mx[axis];
        else if (b->mx[axis] < a->mn[axis])
            gap = (double)a->mn[axis] - b->mx[axis];
        d2 += gap * gap;
    }
    return d2;
}

typedef struct {
    DistBvh *a, *b;
    double best2;
    int intersects_only;
    int found;
} DistQuery;

/* Best-first dual traversal: node pairs are visited in order
 * of their AABB distance lower bound (binary heap, node-index
 * tie-break), so a near-optimal best is found early and the
 * search stops as soon as the smallest remaining lower bound
 * cannot beat it. A plain depth-first order keeps a loose
 * best for long and explores far more pairs (measured: two
 * 65k-face spheres 0.2 apart, 1.1 s depth-first). */
typedef struct {
    double lb2;
    int ia, ib;
} DistHeapItem;

typedef struct {
    DistHeapItem *items;
    int n, cap;
} DistHeap;

static int dist_heap_less(DistHeapItem x, DistHeapItem y) {
    if (x.lb2 != y.lb2) return x.lb2 < y.lb2;
    if (x.ia != y.ia) return x.ia < y.ia;
    return x.ib < y.ib;
}

static void dist_heap_push(DistHeap *h, DistHeapItem item) {
    if (h->n == h->cap) {
        h->cap = h->cap ? h->cap * 2 : 256;
        h->items = realloc(h->items,
                           sizeof(DistHeapItem) * (size_t)h->cap);
    }
    int i = h->n++;
    h->items[i] = item;
    while (i > 0) {
        int parent = (i - 1) / 2;
        if (!dist_heap_less(h->items[i], h->items[parent]))
            break;
        DistHeapItem tmp = h->items[i];
        h->items[i] = h->items[parent];
        h->items[parent] = tmp;
        i = parent;
    }
}

static DistHeapItem dist_heap_pop(DistHeap *h) {
    DistHeapItem top = h->items[0];
    h->items[0] = h->items[--h->n];
    int i = 0;
    for (;;) {
        int left = 2 * i + 1, right = left + 1, smallest = i;
        if (left < h->n
                && dist_heap_less(h->items[left], h->items[smallest]))
            smallest = left;
        if (right < h->n
                && dist_heap_less(h->items[right],
                                  h->items[smallest]))
            smallest = right;
        if (smallest == i)
            break;
        DistHeapItem tmp = h->items[i];
        h->items[i] = h->items[smallest];
        h->items[smallest] = tmp;
        i = smallest;
    }
    return top;
}

static void dist_query_run(DistQuery *q) {
    DistHeap heap = {NULL, 0, 0};
    DistHeapItem root = {aabb_dist2(&q->a->nodes[0],
                                    &q->b->nodes[0]),
                         0, 0};
    dist_heap_push(&heap, root);
    while (heap.n > 0 && !q->found && q->best2 > 0.0) {
        DistHeapItem item = dist_heap_pop(&heap);
        if (q->intersects_only) {
            if (item.lb2 > DIST_TOL * DIST_TOL)
                break;
        } else if (item.lb2 >= q->best2) {
            break;
        }
        const DistNode *na = &q->a->nodes[item.ia];
        const DistNode *nb = &q->b->nodes[item.ib];
        if (na->left < 0 && nb->left < 0) {
            for (int i = 0; i < na->count && !q->found; i++) {
                int fa = q->a->order[na->start + i];
                D3 a0 = tri_vert(q->a->g, fa, 0);
                D3 a1 = tri_vert(q->a->g, fa, 1);
                D3 a2 = tri_vert(q->a->g, fa, 2);
                for (int j = 0; j < nb->count; j++) {
                    int fb = q->b->order[nb->start + j];
                    D3 b0 = tri_vert(q->b->g, fb, 0);
                    D3 b1 = tri_vert(q->b->g, fb, 1);
                    D3 b2 = tri_vert(q->b->g, fb, 2);
                    if (q->intersects_only) {
                        if (tri_tri_intersect(a0, a1, a2, b0, b1,
                                              b2)) {
                            q->found = 1;
                            break;
                        }
                    } else {
                        double d2 = tri_tri_dist2(a0, a1, a2, b0,
                                                  b1, b2);
                        if (d2 < q->best2)
                            q->best2 = d2;
                    }
                }
            }
            continue;
        }
        /* Split the larger side (face count). */
        if (na->left >= 0
                && (nb->left < 0 || na->count >= nb->count)) {
            int children[2] = {na->left, na->right};
            for (int k = 0; k < 2; k++) {
                DistHeapItem child = {
                    aabb_dist2(&q->a->nodes[children[k]], nb),
                    children[k], item.ib};
                dist_heap_push(&heap, child);
            }
        } else {
            int children[2] = {nb->left, nb->right};
            for (int k = 0; k < 2; k++) {
                DistHeapItem child = {
                    aabb_dist2(na, &q->b->nodes[children[k]]),
                    item.ia, children[k]};
                dist_heap_push(&heap, child);
            }
        }
    }
    free(heap.items);
}

float rt_geometry_distance(RtGeometry *a, RtGeometry *b) {
    if (a->fcount == 0 || b->fcount == 0)
        return INFINITY;
    DistBvh ba, bb;
    dist_bvh_init(&ba, a);
    dist_bvh_init(&bb, b);
    DistQuery q = {&ba, &bb, INFINITY, 0, 0};
    dist_query_run(&q);
    dist_bvh_free(&ba);
    dist_bvh_free(&bb);
    return (float)sqrt(q.best2);
}

int rt_geometry_intersects(RtGeometry *a, RtGeometry *b) {
    if (a->fcount == 0 || b->fcount == 0)
        return 0;
    DistBvh ba, bb;
    dist_bvh_init(&ba, a);
    dist_bvh_init(&bb, b);
    DistQuery q = {&ba, &bb, INFINITY, 1, 0};
    dist_query_run(&q);
    dist_bvh_free(&ba);
    dist_bvh_free(&bb);
    return q.found;
}

/* ---- raycast placement queries (v1.24) ----
 *
 * Experiment 13's flower bed placed its flowers at a hand-picked
 * height over leaf mounds whose surface height varies with x/z,
 * so flowers floated (or sank) wherever the guess was off: the
 * authoring loop had bounds and distance queries but no way to
 * ask "where is the surface under this point". The raycast
 * family is that measurement:
 *
 *   geometry_raycast_distance(g, origin, dir) -> f32
 *   geometry_raycast_normal(g, origin, dir)   -> vec3
 *   geometry_raycast_path(g, origin, dir)     -> path
 *   instances_raycast_distance(parts, origin, dir) -> f32
 *   instances_raycast_normal(parts, origin, dir)   -> vec3
 *   instances_raycast_path(parts, origin, dir)     -> path
 *
 * One runtime call per query computes the nearest hit and fills
 * all three answers; each builtin reads the one it asked for
 * (the bounds_min/max pattern). Repeating a query recomputes
 * it -- deterministic, so the three answers always describe
 * the same hit -- and the lib/raycast idioms are written to
 * ask once per placement where they can.
 *
 * Semantics, fixed so placement asserts can rely on them:
 * - dir is normalized internally; distance is in world units
 *   along it, and the hit point is origin + dir_normalized *
 *   distance (derivable, so no point query). A zero or
 *   non-finite dir (or origin) is a miss, never NaN.
 * - Two-sided: back faces hit too, so a ray starting inside a
 *   solid reports the exit surface. The normal is the hit
 *   face's geometric normal as wound (for instances, the box
 *   face's outward normal), NOT flipped to face the ray: it is
 *   the surface's own orientation, like field_gradient's
 *   outward direction. A ray starting exactly on a surface
 *   hits it at distance 0; start placement rays with
 *   clearance above the surface.
 * - Miss: distance +inf (the geometry_distance convention),
 *   normal the zero vector, path the empty path "" (the one
 *   path value no literal can write; compare against a named
 *   path or check distance first). A geometry hit on a
 *   pathless face also reports ""; an instances hit reports
 *   the element's full name (provenance path + "/" + shape, or
 *   the bare shape name), the same identity the output lines
 *   carry.
 * - Ties (a ray through a shared edge, coplanar overlapping
 *   faces) keep the smallest face / element index, so results
 *   do not depend on traversal order.
 * - Instances are their unit boxes, as everywhere else: a
 *   prototype-bound shape raycasts as its box unless the
 *   author casts against instances_to_geometry(parts, table).
 *   Materials are ignored (a transparent pane still stops the
 *   ray; select a subset first to cast past it).
 *
 * Cost: geometry builds the distance BVH per query (O(n log n)
 * build, output-sensitive traversal -- select a subset with
 * geometry_filter_path first for many rays against one part);
 * instances scan linearly, 12 triangle tests per element
 * (filter first for large sets). All arithmetic is double over
 * the float inputs, so native and Wasm agree bit for bit. */

typedef struct {
    double t;      /* distance along the normalized dir */
    int index;     /* face / element index, tie-break */
    D3 normal;     /* unit geometric normal */
    const char *path;
} RayHit;

static int ray_setup(float ox, float oy, float oz, float dx,
                     float dy, float dz, D3 *origin, D3 *dir) {
    double o[3] = {ox, oy, oz};
    double d[3] = {dx, dy, dz};
    double len2 = 0.0;
    for (int i = 0; i < 3; i++) {
        if (rt_disnan(o[i]) || rt_disinf(o[i])
                || rt_disnan(d[i]) || rt_disinf(d[i]))
            return 0;
        len2 += d[i] * d[i];
    }
    if (!(len2 > 0.0) || rt_disinf(len2))
        return 0;
    double inv = 1.0 / sqrt(len2);
    *origin = d3_make(o[0], o[1], o[2]);
    *dir = d3_make(d[0] * inv, d[1] * inv, d[2] * inv);
    return 1;
}

/* Moeller-Trumbore, two-sided. Returns 1 and the distance t
 * (>= 0) on a hit; degenerate triangles never hit. The small
 * barycentric tolerance makes shared-edge rays hit both
 * neighbours, and the caller's index tie-break then picks one
 * deterministically instead of falling through the crack. */
static int ray_tri(D3 origin, D3 dir, D3 a, D3 b, D3 c,
                   double *t_out) {
    D3 e1 = d3_sub(b, a), e2 = d3_sub(c, a);
    D3 p = d3_cross(dir, e2);
    double det = d3_dot(e1, p);
    if (det == 0.0)
        return 0;
    double inv = 1.0 / det;
    D3 s = d3_sub(origin, a);
    double u = d3_dot(s, p) * inv;
    if (u < -1e-9 || u > 1.0 + 1e-9)
        return 0;
    D3 q = d3_cross(s, e1);
    double v = d3_dot(dir, q) * inv;
    if (v < -1e-9 || u + v > 1.0 + 1e-9)
        return 0;
    double t = d3_dot(e2, q) * inv;
    if (t < -1e-9)
        return 0;
    *t_out = t > 0.0 ? t : 0.0;
    return 1;
}

static int ray_hit_better(double t, int index, const RayHit *best) {
    return t < best->t || (t == best->t && index < best->index);
}

/* Slab test against a BVH node AABB. Returns 1 when the ray
 * reaches the box at tmin (clamped to >= 0). */
static int ray_aabb(D3 origin, D3 dir, const float *mn,
                    const float *mx, double *tmin_out) {
    double o[3] = {origin.x, origin.y, origin.z};
    double d[3] = {dir.x, dir.y, dir.z};
    double tmin = 0.0, tmax = INFINITY;
    for (int axis = 0; axis < 3; axis++) {
        if (d[axis] == 0.0) {
            if (o[axis] < mn[axis] || o[axis] > mx[axis])
                return 0;
        } else {
            double inv = 1.0 / d[axis];
            double t0 = ((double)mn[axis] - o[axis]) * inv;
            double t1 = ((double)mx[axis] - o[axis]) * inv;
            if (t0 > t1) {
                double tmp = t0;
                t0 = t1;
                t1 = tmp;
            }
            if (t0 > tmin) tmin = t0;
            if (t1 < tmax) tmax = t1;
            if (tmin > tmax)
                return 0;
        }
    }
    *tmin_out = tmin;
    return 1;
}

static void ray_bvh_walk(DistBvh *bvh, int node_index, D3 origin,
                         D3 dir, RayHit *best) {
    const DistNode *node = &bvh->nodes[node_index];
    double tmin;
    if (!ray_aabb(origin, dir, node->mn, node->mx, &tmin))
        return;
    /* Prune only strictly beyond the best hit: a node entered
     * exactly at best->t may hold the smaller-index tie. */
    if (tmin > best->t)
        return;
    if (node->left < 0) {
        for (int i = 0; i < node->count; i++) {
            int f = bvh->order[node->start + i];
            D3 a = tri_vert(bvh->g, f, 0);
            D3 b = tri_vert(bvh->g, f, 1);
            D3 c = tri_vert(bvh->g, f, 2);
            double t;
            if (!ray_tri(origin, dir, a, b, c, &t))
                continue;
            if (!ray_hit_better(t, f, best))
                continue;
            D3 n = d3_cross(d3_sub(b, a), d3_sub(c, a));
            double len = sqrt(d3_len2(n));
            if (!(len > 0.0))
                continue;
            best->t = t;
            best->index = f;
            best->normal =
                d3_make(n.x / len, n.y / len, n.z / len);
            int slot = bvh->g->face_path[f];
            best->path = slot >= 0 ? bvh->g->paths[slot] : "";
        }
        return;
    }
    /* Nearer child first (left on a tie); the index tie-break
     * in ray_hit_better makes the result order-independent. */
    double tl = 0.0, tr = 0.0;
    int hl = ray_aabb(origin, dir, bvh->nodes[node->left].mn,
                      bvh->nodes[node->left].mx, &tl);
    int hr = ray_aabb(origin, dir, bvh->nodes[node->right].mn,
                      bvh->nodes[node->right].mx, &tr);
    if (hl && hr && tr < tl) {
        ray_bvh_walk(bvh, node->right, origin, dir, best);
        ray_bvh_walk(bvh, node->left, origin, dir, best);
    } else {
        if (hl)
            ray_bvh_walk(bvh, node->left, origin, dir, best);
        if (hr)
            ray_bvh_walk(bvh, node->right, origin, dir, best);
    }
}

static void ray_report(const RayHit *best, float *dist_out,
                       float *normal_out, const char **path_out) {
    *dist_out = (float)best->t;
    normal_out[0] = (float)best->normal.x;
    normal_out[1] = (float)best->normal.y;
    normal_out[2] = (float)best->normal.z;
    *path_out = best->path;
}

void rt_geometry_raycast(RtGeometry *g, float ox, float oy,
                         float oz, float dx, float dy, float dz,
                         float *dist_out, float *normal_out,
                         const char **path_out) {
    RayHit best = {INFINITY, INT_MAX, {0.0, 0.0, 0.0}, ""};
    D3 origin, dir;
    if (g->fcount > 0
            && ray_setup(ox, oy, oz, dx, dy, dz, &origin, &dir)) {
        DistBvh bvh;
        dist_bvh_init(&bvh, g);
        ray_bvh_walk(&bvh, 0, origin, dir, &best);
        dist_bvh_free(&bvh);
    }
    ray_report(&best, dist_out, normal_out, path_out);
}

/* Unit-box triangles, outward winding, corner index bits are
 * (x, y, z) signs as in bounds_grow. */
static const int ray_box_tris[12][3] = {
    {0, 2, 6}, {0, 6, 4}, /* -x */
    {1, 5, 7}, {1, 7, 3}, /* +x */
    {0, 1, 5}, {0, 5, 4}, /* -y */
    {2, 6, 7}, {2, 7, 3}, /* +y */
    {0, 4, 6}, {0, 6, 2}, /* -z */
    {1, 3, 7}, {1, 7, 5}, /* +z */
};

void rt_instances_raycast(RtInstances *parts, float ox, float oy,
                          float oz, float dx, float dy, float dz,
                          float *dist_out, float *normal_out,
                          const char **path_out) {
    RayHit best = {INFINITY, INT_MAX, {0.0, 0.0, 0.0}, ""};
    D3 origin, dir;
    if (parts->count > 0
            && ray_setup(ox, oy, oz, dx, dy, dz, &origin, &dir)) {
        for (int i = 0; i < parts->count; i++) {
            const float *m = parts->items[i].m;
            D3 corner[8];
            for (int k = 0; k < 8; k++) {
                double p[3];
                for (int row = 0; row < 3; row++) {
                    double acc = m[12 + row];
                    for (int col = 0; col < 3; col++) {
                        double s = (k & (1 << col)) ? 0.5 : -0.5;
                        acc += (double)m[col * 4 + row] * s;
                    }
                    p[row] = acc;
                }
                corner[k] = d3_make(p[0], p[1], p[2]);
            }
            D3 center = d3_make(m[12], m[13], m[14]);
            for (int f = 0; f < 12; f++) {
                D3 a = corner[ray_box_tris[f][0]];
                D3 b = corner[ray_box_tris[f][1]];
                D3 c = corner[ray_box_tris[f][2]];
                double t;
                if (!ray_tri(origin, dir, a, b, c, &t))
                    continue;
                if (!ray_hit_better(t, i, &best))
                    continue;
                D3 n = d3_cross(d3_sub(b, a), d3_sub(c, a));
                double len = sqrt(d3_len2(n));
                if (!(len > 0.0))
                    continue;
                n = d3_make(n.x / len, n.y / len, n.z / len);
                /* Mirror transforms flip the winding; the box
                 * is convex, so orient the normal away from
                 * the element centre instead of trusting it. */
                D3 hit = d3_add_scaled(origin, dir, t);
                if (d3_dot(n, d3_sub(hit, center)) < 0.0)
                    n = d3_make(-n.x, -n.y, -n.z);
                best.t = t;
                best.index = i;
                best.normal = n;
                const char *path = parts->items[i].path;
                const char *shape = parts->items[i].shape;
                if (path) {
                    size_t plen = strlen(path);
                    size_t slen = strlen(shape);
                    char *full =
                        arena_alloc(plen + 1 + slen + 1);
                    memcpy(full, path, plen);
                    full[plen] = '/';
                    memcpy(full + plen + 1, shape, slen + 1);
                    best.path = full;
                } else {
                    best.path = shape;
                }
            }
        }
    }
    ray_report(&best, dist_out, normal_out, path_out);
}

/* Signed volume by the divergence theorem: sum over faces of
 * dot(a, cross(b, c)) / 6. Positive for outward winding; for a
 * closed mesh it is the enclosed volume. */
float rt_geometry_volume(RtGeometry *a) {
    double total = 0.0;
    for (int i = 0; i < a->fcount; i++) {
        const float *p = &a->verts[3 * a->faces[3 * i]];
        const float *q = &a->verts[3 * a->faces[3 * i + 1]];
        const float *r = &a->verts[3 * a->faces[3 * i + 2]];
        double cx = (double)q[1] * r[2] - (double)q[2] * r[1];
        double cy = (double)q[2] * r[0] - (double)q[0] * r[2];
        double cz = (double)q[0] * r[1] - (double)q[1] * r[0];
        total += (double)p[0] * cx + (double)p[1] * cy +
                 (double)p[2] * cz;
    }
    return (float)(total / 6.0);
}

static int edge_cmp(const void *pa, const void *pb) {
    const int *a = pa, *b = pb;
    if (a[0] != b[0]) return a[0] < b[0] ? -1 : 1;
    if (a[1] != b[1]) return a[1] < b[1] ? -1 : 1;
    return 0;
}

/* Watertight by index: every undirected edge is shared by exactly
 * two faces. Seams between merged pieces share positions but not
 * indices, so a collect-built lathe is closed only after welding.
 * The empty geometry is not closed (it encloses nothing). */
int rt_geometry_closed(RtGeometry *a) {
    if (a->fcount == 0) return 0;
    int n = 3 * a->fcount;
    int *edges = malloc(sizeof(int) * 2 * (size_t)n);
    for (int i = 0; i < a->fcount; i++)
        for (int k = 0; k < 3; k++) {
            int x = a->faces[3 * i + k];
            int y = a->faces[3 * i + (k + 1) % 3];
            edges[2 * (3 * i + k)] = x < y ? x : y;
            edges[2 * (3 * i + k) + 1] = x < y ? y : x;
        }
    qsort(edges, (size_t)n, sizeof(int) * 2, edge_cmp);
    int ok = 1;
    for (int i = 0; i < n;) {
        int j = i;
        while (j < n && edges[2 * j] == edges[2 * i] &&
               edges[2 * j + 1] == edges[2 * i + 1])
            j++;
        if (j - i != 2) ok = 0;
        i = j;
    }
    free(edges);
    return ok;
}

/* Open-mesh diagnostics (v1.10): geometry_closed alone does not
 * say where a mesh is open -- experiment 11 lost rounds to an
 * extraction box clipping a protruding part, with only the
 * whole-mesh boolean to go on. These queries localize it, on
 * the same index-edge terms as rt_geometry_closed (positions
 * that coincide without shared indices are still a seam):
 *
 *   geometry_component_count       face-connected components
 *                                  (faces joined by a shared
 *                                  edge; vertex-only contact
 *                                  does not join)
 *   geometry_open_component_count  components containing an
 *                                  edge shared by != 2 faces
 *   geometry_open_edge_count       edges shared by 1 face
 *                                  (boundary edges)
 *   geometry_nonmanifold_edge_count
 *                                  edges shared by > 2 faces
 *   geometry_open_bounds_min/max   AABB of the endpoints of
 *                                  edges shared by != 2 faces
 *                                  (empty = +inf / -inf, as
 *                                  geometry_bounds)
 *   geometry_open_axis_mask(g, min, max)
 *                                  bitmask of extraction-box
 *                                  faces the open edges touch:
 *                                  1 = min.x, 2 = max.x,
 *                                  4 = min.y, 8 = max.y,
 *                                  16 = min.z, 32 = max.z. A
 *                                  vertex counts as touching
 *                                  when it lies within 0.1% of
 *                                  the axis extent of the face
 *                                  (extraction boundary vertices
 *                                  lie on the plane; the slack
 *                                  absorbs float rounding, not
 *                                  a cell). 0 = the opening is
 *                                  not at the box (a seam, an
 *                                  open shell, a weld miss).
 *
 * Which named part is open is composition, as with the other
 * queries: geometry_open_component_count(geometry_filter_path
 * (world, "cave/cliff")). Each query rescans the edge table
 * (sort of 3 * fcount edges); there is no cached state. */
typedef struct {
    int lo, hi, face;
} DiagEdge;

static int diag_edge_cmp(const void *pa, const void *pb) {
    const DiagEdge *a = pa, *b = pb;
    if (a->lo != b->lo) return a->lo < b->lo ? -1 : 1;
    if (a->hi != b->hi) return a->hi < b->hi ? -1 : 1;
    if (a->face != b->face) return a->face < b->face ? -1 : 1;
    return 0;
}

static int diag_find(int *parent, int x) {
    while (parent[x] != x) {
        parent[x] = parent[parent[x]];
        x = parent[x];
    }
    return x;
}

typedef struct {
    long long components, open_components;
    long long open_edges, nonmanifold_edges;
    float bmn[3], bmx[3];
    int has_open;
} GeomDiag;

static void geometry_diag(RtGeometry *a, GeomDiag *d) {
    memset(d, 0, sizeof(*d));
    bounds_init(d->bmn, d->bmx);
    if (a->fcount == 0) return;
    int n = 3 * a->fcount;
    DiagEdge *edges = malloc(sizeof(DiagEdge) * (size_t)n);
    for (int i = 0; i < a->fcount; i++)
        for (int k = 0; k < 3; k++) {
            int x = a->faces[3 * i + k];
            int y = a->faces[3 * i + (k + 1) % 3];
            edges[3 * i + k].lo = x < y ? x : y;
            edges[3 * i + k].hi = x < y ? y : x;
            edges[3 * i + k].face = i;
        }
    qsort(edges, (size_t)n, sizeof(DiagEdge), diag_edge_cmp);
    int *parent = malloc(sizeof(int) * (size_t)a->fcount);
    char *face_open = calloc((size_t)a->fcount, 1);
    for (int i = 0; i < a->fcount; i++) parent[i] = i;
    for (int i = 0; i < n;) {
        int j = i;
        while (j < n && edges[j].lo == edges[i].lo
               && edges[j].hi == edges[i].hi)
            j++;
        int mult = j - i;
        for (int k = i + 1; k < j; k++) {
            int ra = diag_find(parent, edges[i].face);
            int rb = diag_find(parent, edges[k].face);
            if (ra != rb) parent[rb] = ra;
        }
        if (mult == 1) d->open_edges++;
        else if (mult > 2) d->nonmanifold_edges++;
        if (mult != 2) {
            d->has_open = 1;
            for (int k = i; k < j; k++)
                face_open[edges[k].face] = 1;
            int vs[2] = {edges[i].lo, edges[i].hi};
            for (int t = 0; t < 2; t++)
                for (int axis = 0; axis < 3; axis++) {
                    float v = a->verts[3 * vs[t] + axis];
                    if (v < d->bmn[axis]) d->bmn[axis] = v;
                    if (v > d->bmx[axis]) d->bmx[axis] = v;
                }
        }
        i = j;
    }
    char *root_seen = calloc((size_t)a->fcount, 1);
    char *root_open = calloc((size_t)a->fcount, 1);
    for (int i = 0; i < a->fcount; i++) {
        int r = diag_find(parent, i);
        if (!root_seen[r]) {
            root_seen[r] = 1;
            d->components++;
        }
        if (face_open[i] && !root_open[r]) {
            root_open[r] = 1;
            d->open_components++;
        }
    }
    free(edges);
    free(parent);
    free(face_open);
    free(root_seen);
    free(root_open);
}

float rt_geometry_component_count(RtGeometry *a) {
    GeomDiag d;
    geometry_diag(a, &d);
    return (float)d.components;
}

float rt_geometry_open_component_count(RtGeometry *a) {
    GeomDiag d;
    geometry_diag(a, &d);
    return (float)d.open_components;
}

float rt_geometry_open_edge_count(RtGeometry *a) {
    GeomDiag d;
    geometry_diag(a, &d);
    return (float)d.open_edges;
}

float rt_geometry_nonmanifold_edge_count(RtGeometry *a) {
    GeomDiag d;
    geometry_diag(a, &d);
    return (float)d.nonmanifold_edges;
}

void rt_geometry_open_bounds(RtGeometry *a, float *mn, float *mx) {
    GeomDiag d;
    geometry_diag(a, &d);
    for (int axis = 0; axis < 3; axis++) {
        mn[axis] = d.bmn[axis];
        mx[axis] = d.bmx[axis];
    }
}

float rt_geometry_open_axis_mask(RtGeometry *a,
                                 float mnx, float mny, float mnz,
                                 float mxx, float mxy, float mxz) {
    float mn[3] = {mnx, mny, mnz};
    float mx[3] = {mxx, mxy, mxz};
    GeomDiag d;
    geometry_diag(a, &d);
    if (!d.has_open) return 0.0f;
    /* The mask is read off the open-edge AABB: an open edge
     * touching a box face puts that face's coordinate at the
     * corresponding AABB extreme. (A boundary loop lying in a
     * box face but not reaching the AABB extreme on that axis
     * cannot happen -- the loop's vertices are on the face, so
     * they are the extreme.) */
    int mask = 0;
    for (int axis = 0; axis < 3; axis++) {
        float extent = fabsf(mx[axis] - mn[axis]);
        float eps = extent * 0.001f;
        if (fabsf(d.bmn[axis] - mn[axis]) <= eps)
            mask |= 1 << (2 * axis);
        if (fabsf(d.bmx[axis] - mx[axis]) <= eps)
            mask |= 2 << (2 * axis);
    }
    return (float)mask;
}

typedef struct {
    long long q[3];
    int idx;
} WeldKey;

static int weld_cmp(const void *pa, const void *pb) {
    const WeldKey *a = pa, *b = pb;
    for (int i = 0; i < 3; i++)
        if (a->q[i] != b->q[i]) return a->q[i] < b->q[i] ? -1 : 1;
    return a->idx < b->idx ? -1 : a->idx > b->idx;
}

/* Merge vertices whose quantized positions coincide (grid = eps),
 * remap faces, drop faces that degenerate. The kept position is
 * the first vertex of each group. This is what makes merged /
 * collect-built pieces watertight; it is a positional weld, not a
 * boolean -- intersecting solids stay intersecting. */
RtGeometry *rt_geometry_weld(RtGeometry *a, float eps) {
    if (eps < 1e-9f) eps = 1e-9f;
    WeldKey *keys = malloc(sizeof(WeldKey) * (size_t)(a->vcount ? a->vcount : 1));
    for (int i = 0; i < a->vcount; i++) {
        for (int axis = 0; axis < 3; axis++)
            keys[i].q[axis] = llround((double)a->verts[3 * i + axis] / eps);
        keys[i].idx = i;
    }
    qsort(keys, (size_t)a->vcount, sizeof(WeldKey), weld_cmp);
    int *remap = malloc(sizeof(int) * (size_t)(a->vcount ? a->vcount : 1));
    GeomBuilder b = {0};
    /* Source index of each kept vertex, for UV carry-over. */
    int *kept_src = malloc(sizeof(int) *
                           (size_t)(a->vcount ? a->vcount : 1));
    for (int i = 0; i < a->vcount;) {
        int j = i;
        int id = gb_vertex(&b, a->verts[3 * keys[i].idx],
                           a->verts[3 * keys[i].idx + 1],
                           a->verts[3 * keys[i].idx + 2]);
        kept_src[id] = keys[i].idx;
        while (j < a->vcount &&
               memcmp(keys[j].q, keys[i].q, sizeof(keys[i].q)) == 0) {
            remap[keys[j].idx] = id;
            j++;
        }
        i = j;
    }
    int *kept = malloc(sizeof(int) * (size_t)(a->fcount ? a->fcount : 1));
    int nkept = 0;
    for (int i = 0; i < a->fcount; i++) {
        int x = remap[a->faces[3 * i]];
        int y = remap[a->faces[3 * i + 1]];
        int z = remap[a->faces[3 * i + 2]];
        if (x != y && y != z && z != x) {
            gb_face(&b, x, y, z);
            kept[nkept++] = i;
        }
    }
    free(keys);
    free(remap);
    RtGeometry *g = gb_finish(&b);
    if (a->has_uv) {
        /* Positional weld: the kept vertex's UV wins (see the
         * RtGeometry comment). */
        g->has_uv = 1;
        g->uvs = g->vcount
                     ? arena_alloc(sizeof(float) * 2 *
                                   (size_t)g->vcount)
                     : NULL;
        for (int i = 0; i < g->vcount; i++) {
            g->uvs[2 * i] = a->uvs[2 * kept_src[i]];
            g->uvs[2 * i + 1] = a->uvs[2 * kept_src[i] + 1];
        }
    }
    free(kept_src);
    /* Face materials and paths ride along; degenerate faces
     * drop theirs. Welding is positional, so no arbitration
     * arises (unlike vertex colors, which weld would merge). */
    {
        int *mremap = geometry_copy_materials(g, a);
        int *premap = geometry_copy_paths(g, a);
        for (int i = 0; i < nkept; i++) {
            int old = a->face_mat[kept[i]];
            g->face_mat[i] =
                (mremap && old >= 0) ? mremap[old] : -1;
            int pold = a->face_path[kept[i]];
            g->face_path[i] =
                (premap && pold >= 0) ? premap[pold] : -1;
        }
        free(mremap);
        free(premap);
    }
    free(kept);
    return g;
}

/* ---- skinning (v0.31): linear blend skinning as a value ----
 * geometry_skin(g, weights, bones) deforms the bind-pose mesh g:
 * vertex i moves to sum_j weights[i * nbones + j] * (bones[j] * p_i).
 * The semantics are deliberately explicit, with no hidden steps:
 *  - weights is a flat f32[] of length vertex_count * bone_count,
 *    row-major per vertex. Every vertex is influenced by every
 *    bone (dense); a zero weight means no influence. There is no
 *    fixed influence cap and no sparse index list to keep in sync.
 *  - weights are used exactly as given: NOT normalized, NOT
 *    clamped. A row summing to 0.5 pulls the vertex halfway to
 *    the origin; that is the author's stated intent, not an error
 *    to repair silently. (The weights helper below does produce
 *    normalized rows -- that is its documented contract.)
 *  - bone matrices are transforms RELATIVE to the bind pose:
 *    identity for every bone reproduces g exactly. The runtime
 *    does not know or compute bind-pose inverses; an author who
 *    has absolute joint placements composes relative transforms
 *    explicitly, e.g. rotation about a joint point J is
 *    translation(J) * rotation * translation(-J).
 *  - faces are copied unchanged (same indices, same winding).
 *    Normals are derived from the deformed faces as usual, and
 *    volume/closed queries work on the result. A mirroring bone
 *    therefore flips the signed volume, exactly as stated.
 * Invalid shapes (no bones, weights length mismatch, NaN weight)
 * are runtime errors, never silent fallbacks -- same policy as
 * array indexing and keyframes. */

static void skin_error(const char *what, const char *msg) {
    fflush(stdout);
    fprintf(stderr, "error: %s: %s\n", what, msg);
    exit(1);
}

RtGeometry *rt_geometry_skin(RtGeometry *g, RtArray *weights,
                             RtArray *bones) {
    int nb = bones->count;
    if (nb < 1)
        skin_error("geometry_skin", "at least one bone is required");
    long want = (long)g->vcount * nb;
    if (weights->count != want) {
        fflush(stdout);
        fprintf(stderr,
                "error: geometry_skin: weights length %d != "
                "vertex count %d * bone count %d (= %ld)\n",
                weights->count, g->vcount, nb, want);
        exit(1);
    }
    RtGeometry *out = geometry_alloc_uv(g->vcount, g->fcount,
                                        g->has_uv);
    geometry_copy_uvs(out, 0, g);
    if (g->fcount)
        memcpy(out->faces, g->faces,
               sizeof(int) * 3 * (size_t)g->fcount);
    geometry_copy_face_slots(out, 0, g);
    for (int i = 0; i < g->vcount; i++) {
        const float *p = &g->verts[3 * i];
        double acc[3] = {0.0, 0.0, 0.0};
        for (int j = 0; j < nb; j++) {
            float w = weights->data[(size_t)i * nb + j];
            if (!(w == w)) {
                fflush(stdout);
                fprintf(stderr,
                        "error: geometry_skin: weights[%d] "
                        "(vertex %d, bone %d) is NaN\n",
                        i * nb + j, i, j);
                exit(1);
            }
            if (w == 0.0f)
                continue;
            const float *m = &bones->data[16 * (size_t)j];
            for (int row = 0; row < 3; row++) {
                double v = m[12 + row];
                for (int col = 0; col < 3; col++)
                    v += (double)m[col * 4 + row] * p[col];
                acc[row] += (double)w * v;
            }
        }
        for (int row = 0; row < 3; row++)
            out->verts[3 * i + row] = (float)acc[row];
    }
    return out;
}

/* geometry_skin_weights(g, anchors, radius) -> f32[]: generate
 * the dense weight array geometry_skin consumes, from one anchor
 * point per bone. Raw influence falls off smoothly with distance
 * to the anchor: q = 1 - (d/radius)^2, raw = q^2 for d < radius,
 * else 0 (zero slope at both the anchor and the rim). Each
 * vertex row is then NORMALIZED to sum to 1 -- normalization is
 * this helper's contract, stated here, not something skin does.
 * A vertex beyond every anchor's radius gets weight 1 on its
 * nearest anchor (ties: lowest index), so no vertex is left
 * unbound. radius must be positive and finite; at least one
 * anchor is required. */
RtArray *rt_geometry_skin_weights(RtGeometry *g, RtArray *anchors,
                                  float radius) {
    int nb = anchors->count;
    if (nb < 1)
        skin_error("geometry_skin_weights",
                   "at least one anchor is required");
    if (!(radius > 0.0f) || radius == INFINITY)
        skin_error("geometry_skin_weights",
                   "radius must be positive and finite");
    RtArray *out = array_alloc(g->vcount * nb, 1);
    double r2 = (double)radius * radius;
    for (int i = 0; i < g->vcount; i++) {
        const float *p = &g->verts[3 * i];
        float *row = &out->data[(size_t)i * nb];
        double sum = 0.0;
        int nearest = 0;
        double nearest_d2 = 0.0;
        for (int j = 0; j < nb; j++) {
            const float *a = &anchors->data[3 * (size_t)j];
            double dx = (double)p[0] - a[0];
            double dy = (double)p[1] - a[1];
            double dz = (double)p[2] - a[2];
            double d2 = dx * dx + dy * dy + dz * dz;
            if (j == 0 || d2 < nearest_d2) {
                nearest = j;
                nearest_d2 = d2;
            }
            double raw = 0.0;
            if (d2 < r2) {
                double q = 1.0 - d2 / r2;
                raw = q * q;
            }
            row[j] = (float)raw;
            sum += raw;
        }
        if (sum > 0.0) {
            for (int j = 0; j < nb; j++)
                row[j] = (float)(row[j] / sum);
        } else {
            row[nearest] = 1.0f;
        }
    }
    return out;
}

/* ---- generation operations ----
 * Ring parametrization: angle a, point (r cos a, y, r sin a).
 * Band quad (bottom_i, top_i, top_{i+1}, bottom_{i+1}) faces
 * outward under this parametrization (checked by volume tests).
 * A cap fan (center, ring_{i+1}, ring_i) faces +Y; reversed, -Y. */

static int gb_ring(GeomBuilder *b, float r, float y, int seg) {
    int first = b->vcount;
    for (int i = 0; i < seg; i++) {
        float a = 6.283185307179586f * (float)i / (float)seg;
        gb_vertex(b, r * rt_cosf(a), y, r * rt_sinf(a));
    }
    return first;
}

static void gb_band(GeomBuilder *b, int bottom, int top, int seg) {
    for (int i = 0; i < seg; i++) {
        int j = (i + 1) % seg;
        gb_quad(b, bottom + i, top + i, top + j, bottom + j);
    }
}

static void gb_cap(GeomBuilder *b, int center, int ring, int seg,
                   int up) {
    for (int i = 0; i < seg; i++) {
        int j = (i + 1) % seg;
        if (up)
            gb_face(b, center, ring + j, ring + i);
        else
            gb_face(b, center, ring + i, ring + j);
    }
}

RtGeometry *rt_geometry_box(float sx, float sy, float sz) {
    GeomBuilder b = {0};
    /* corner index bits: x*4 + y*2 + z (0 = -half, 1 = +half) */
    for (int i = 0; i < 8; i++)
        gb_vertex(&b, (i & 4) ? sx * 0.5f : -sx * 0.5f,
                  (i & 2) ? sy * 0.5f : -sy * 0.5f,
                  (i & 1) ? sz * 0.5f : -sz * 0.5f);
    static const int faces[6][4] = {
        {0, 1, 3, 2}, {4, 6, 7, 5}, {0, 4, 5, 1},
        {2, 3, 7, 6}, {0, 2, 6, 4}, {1, 5, 7, 3},
    };
    for (int i = 0; i < 6; i++)
        gb_quad(&b, faces[i][0], faces[i][1], faces[i][2], faces[i][3]);
    return gb_finish(&b);
}

/* Rounded box (v0.69): the Minkowski sum of the inner box
 * (half extents h - r) with a sphere of radius r, tessellated by
 * projecting a subdivided cube surface onto it: each grid point p
 * on the sharp box maps to clamp(p, -(h-r), h-r) + r * normalize(
 * p - clamp(p)). Flat face interiors stay flat, edges become
 * quarter-cylinders, corners become sphere octants. `segments`
 * is the subdivision count per quarter arc (rounded, clamped to
 * [1, 32]); the flat span of each axis is a single segment, so
 * the face count is 12 * (2*segments + 1)^2 at most (less when
 * the radius reaches half the smallest extent and an axis's flat
 * span vanishes) -- segments 4 gives 972 faces, 8 gives 3468.
 * Radius is clamped to [0, min(size)/2]; radius 0 degenerates
 * to the sharp box (8 vertices, 12 faces). Vertices are
 * deduplicated by position so the mesh is watertight by index,
 * like geometry_box. Centered at the origin, extents = size. */
static int gb_vertex_dedup(GeomBuilder *b, float x, float y, float z) {
    for (int i = 0; i < b->vcount; i++) {
        float dx = b->verts[3 * i] - x;
        float dy = b->verts[3 * i + 1] - y;
        float dz = b->verts[3 * i + 2] - z;
        if (dx * dx + dy * dy + dz * dz < 1e-12f) return i;
    }
    return gb_vertex(b, x, y, z);
}

RtGeometry *rt_geometry_rounded_box(float sx, float sy, float sz,
                                    float radius, float segments) {
    float size[3] = {sx, sy, sz};
    float half[3], inner[3];
    float r = radius;
    for (int i = 0; i < 3; i++) {
        half[i] = fabsf(size[i]) * 0.5f;
        if (r > half[i]) r = half[i];
    }
    if (!(r > 0.0f)) r = 0.0f; /* also catches NaN */
    int seg = seg_count(segments, 1);
    if (seg > 32) seg = 32;
    for (int i = 0; i < 3; i++) inner[i] = half[i] - r;

    /* Grid coordinates along each axis: arc samples from -half
     * to -inner, the flat span as one step to +inner, arc samples
     * to +half. Consecutive duplicates (radius 0, or inner == 0)
     * are dropped, which is what makes those cases degenerate
     * cleanly instead of emitting zero-area faces. */
    float grid[3][2 * 32 + 2];
    int gn[3];
    for (int axis = 0; axis < 3; axis++) {
        int n = 0;
        for (int k = 0; k <= seg; k++) {
            float a = 1.5707963267948966f * (float)k / (float)seg;
            grid[axis][n++] = -inner[axis] - r * rt_cosf(a);
        }
        grid[axis][n++] = inner[axis];
        for (int k = 1; k <= seg; k++) {
            float a = 1.5707963267948966f * (float)k / (float)seg;
            grid[axis][n++] = inner[axis] + r * rt_sinf(a);
        }
        int m = 0;
        for (int k = 0; k < n; k++) {
            /* eps scales with r: the arc endpoint -inner - r*cos(pi/2)
             * differs from -inner by ~r*4e-8 in float, which must
             * still dedupe when inner == 0 */
            if (m > 0 &&
                fabsf(grid[axis][k] - grid[axis][m - 1]) < 1e-6f * r + 1e-12f)
                continue;
            grid[axis][m++] = grid[axis][k];
        }
        gn[axis] = m;
    }

    /* Faces: (normal axis, sign, u axis, v axis) with u x v
     * pointing along the outward normal, so grid quads ordered
     * (i,j) (i+1,j) (i+1,j+1) (i,j+1) face outward. */
    static const int face_def[6][4] = {
        {0, 1, 1, 2},  {0, -1, 2, 1}, /* +X (YxZ), -X (ZxY) */
        {1, 1, 2, 0},  {1, -1, 0, 2}, /* +Y (ZxX), -Y (XxZ) */
        {2, 1, 0, 1},  {2, -1, 1, 0}, /* +Z (XxY), -Z (YxX) */
    };
    GeomBuilder b = {0};
    for (int f = 0; f < 6; f++) {
        int na = face_def[f][0], sign = face_def[f][1];
        int ua = face_def[f][2], va = face_def[f][3];
        int nu = gn[ua], nv = gn[va];
        int *idx = malloc(sizeof(int) * (size_t)nu * (size_t)nv);
        for (int j = 0; j < nv; j++) {
            for (int i = 0; i < nu; i++) {
                float p[3], q[3], d[3];
                p[na] = sign * half[na];
                p[ua] = grid[ua][i];
                p[va] = grid[va][j];
                float len2 = 0.0f;
                for (int axis = 0; axis < 3; axis++) {
                    q[axis] = p[axis] < -inner[axis] ? -inner[axis]
                              : p[axis] > inner[axis] ? inner[axis]
                                                       : p[axis];
                    d[axis] = p[axis] - q[axis];
                    len2 += d[axis] * d[axis];
                }
                float len = sqrtf(len2);
                float out[3];
                for (int axis = 0; axis < 3; axis++)
                    out[axis] = len > 0.0f
                                    ? q[axis] + r * d[axis] / len
                                    : p[axis];
                idx[j * nu + i] =
                    gb_vertex_dedup(&b, out[0], out[1], out[2]);
            }
        }
        for (int j = 0; j + 1 < nv; j++)
            for (int i = 0; i + 1 < nu; i++)
                gb_quad(&b, idx[j * nu + i], idx[j * nu + i + 1],
                        idx[(j + 1) * nu + i + 1], idx[(j + 1) * nu + i]);
        free(idx);
    }
    return gb_finish(&b);
}

/* ---- prototypes values (v0.94) ---- */

/* A prototypes value is an immutable shape-name -> geometry
 * binding table: the minimal form of prototype binding. The
 * binding lives in a value the author builds and passes to
 * instances_to_geometry(parts, table), never in a global
 * registry, so a shape name's meaning stays local to the
 * conversion site (the same "leg" can bake to a turned leg in
 * one scene and stay a box in another, and two tables can be
 * applied to the same part set for variants). Binding a shape
 * that is already bound replaces the earlier entry -- the
 * chain reads in order, last wins, like an explicit override
 * application; the input table is unchanged (value semantics).
 * A binding for a shape no element carries is a no-op at bake
 * time, like instances_filter on a missing name. */
typedef struct {
    const char *shape;
    RtGeometry *geom;
    /* Partial paint (v1.02): when non-NULL, an element's
     * explicit material overrides only the prototype faces
     * whose internal provenance path is under this path
     * (segment-boundary prefix, as in geometry_filter_path);
     * the other faces keep the prototype's own materials.
     * NULL is the v0.94 full override. The paint region is
     * part of the binding value, fixed per shape, so the
     * shared-export variant key stays (prototype x element
     * material) -- partial paint adds no variants. */
    const char *paint_path;
} RtPrototype;

typedef struct {
    int count;
    RtPrototype *items;
} RtPrototypes;

static RtPrototypes *prototypes_alloc(int count) {
    RtPrototypes *r = arena_alloc(sizeof(RtPrototypes));
    r->count = count;
    r->items = count
        ? arena_alloc(sizeof(RtPrototype) * (size_t)count) : NULL;
    return r;
}

RtPrototypes *rt_prototypes_empty(void) {
    return prototypes_alloc(0);
}

static int prototypes_find(RtPrototypes *t, const char *shape) {
    if (!t)
        return -1;
    for (int i = 0; i < t->count; i++)
        if (strcmp(t->items[i].shape, shape) == 0)
            return i;
    return -1;
}

static RtPrototypes *prototypes_bind_impl(RtPrototypes *t,
                                          const char *shape,
                                          RtGeometry *geom,
                                          const char *paint_path) {
    int at = prototypes_find(t, shape);
    RtPrototypes *r =
        prototypes_alloc(t->count + (at < 0 ? 1 : 0));
    if (t->count)
        memcpy(r->items, t->items,
               sizeof(RtPrototype) * (size_t)t->count);
    if (at < 0)
        at = t->count;
    r->items[at].shape = shape;
    r->items[at].geom = geom;
    r->items[at].paint_path = paint_path;
    return r;
}

RtPrototypes *rt_prototypes_bind(RtPrototypes *t,
                                 const char *shape,
                                 RtGeometry *geom) {
    return prototypes_bind_impl(t, shape, geom, NULL);
}

/* prototypes_bind_paint(table, shape, proto, "cover") (v1.02):
 * like prototypes_bind, but the element's explicit material
 * paints only the prototype faces under the internal path
 * "cover" (segment-boundary prefix); the rest keep the
 * prototype's own face materials. This is the book case from
 * experiment 10: the cover colour varies per element while
 * the pages stay the prototype's cream. Grouping several
 * regions under one paint prefix ("paint/cover",
 * "paint/band", paint path "paint") paints them together;
 * two independently varying colours would need the element
 * to carry two materials, which it does not. A paint path
 * matching no face paints nothing (the element material is
 * simply unused, as with a binding no element carries);
 * faces with no internal path are never painted. Rebinding
 * replaces the paint path along with the geometry. */
RtPrototypes *rt_prototypes_bind_paint(RtPrototypes *t,
                                       const char *shape,
                                       RtGeometry *geom,
                                       const char *paint_path) {
    return prototypes_bind_impl(t, shape, geom, paint_path);
}

float rt_prototypes_count(RtPrototypes *t) {
    return (float)t->count;
}

int rt_prototypes_has(RtPrototypes *t, const char *shape) {
    return prototypes_find(t, shape) >= 0;
}

/* instances_to_geometry(a) -> geometry (v0.59): bake a part set
 * into a mesh. Each element is the unit box (-0.5..0.5) under its
 * transform -- the same box instances_bounds / the views use --
 * emitted as 8 vertices / 12 faces in element order, with the
 * geometry_box corner/face convention. Mirror transforms
 * (negative determinant) flip the winding, as in
 * rt_geometry_transform, so outward stays outward and the signed
 * volume is the sum of |det| over elements. Explicit element
 * materials become per-face slots over the deduplicated material
 * table (emissive included); unmaterialed elements get slot -1.
 * Identity survives as face-group provenance (v0.75): each
 * element's full name (path + shape kind, or the shape kind
 * alone) becomes the path of its 12 faces, so the baked mesh
 * stays selectable / interference-checkable per part. An
 * unmaterialed part still loses its shape-name palette colour
 * in the views (the name is now a group path, not a colour
 * key); assert material coverage before converting when that
 * matters (instances_unmaterialed_count). This is the
 * one-way bridge that lets box parts merge with mesh parts
 * (sphere / lathe / ...) into a single geometry value that one
 * set of queries (bounds / volume / closed / material coverage)
 * and one export cover; there is no geometry -> instances.
 *
 * instances_to_geometry(a, prototypes) (v0.94): an element whose
 * shape name is bound in the table bakes its prototype geometry
 * under the element transform instead of the unit box; unbound
 * shapes stay boxes. The prototype is modelled in unit-box
 * space (-0.5..0.5, the space the box occupies), so the element
 * transform -- placement and dimensions together, exactly as
 * for the box -- shapes it: a leg element scaled (0.04, 0.45,
 * 0.04) stretches a unit-height turned leg to that leg. Nothing
 * clamps the prototype to the cube; staying inside is the
 * author's modelling convention, and instances-side bounds /
 * interference remain the box proxy either way (the baked
 * geometry's bounds are the exact ones). An explicit element
 * material overrides every prototype face (paint-by-shape
 * keeps working), or only the faces under the binding's
 * paint path when bound with prototypes_bind_paint (v1.02);
 * an unmaterialed element keeps the prototype's own face
 * materials either way. The element's full name is
 * the face-group path, with the prototype's internal paths
 * nested under it ("room/chair1/leg/outer"). UVs are carried
 * through; if any used prototype has UVs the result has the
 * attribute and box elements fill (0, 0), as in merge. An empty
 * prototype geometry suppresses the element entirely. Element
 * order and, within an element, prototype face order are
 * preserved; vertices are duplicated per element (no sharing),
 * so face count is the plain sum the author can budget. */
static RtGeometry *instances_bake(RtInstances *a,
                                  RtPrototypes *table) {
    static const int faces[6][4] = {
        {0, 1, 3, 2}, {4, 6, 7, 5}, {0, 4, 5, 1},
        {2, 3, 7, 6}, {0, 2, 6, 4}, {1, 5, 7, 3},
    };
    int vtotal = 0, ftotal = 0, has_uv = 0;
    for (int e = 0; e < a->count; e++) {
        int at = prototypes_find(table, a->items[e].shape);
        if (at >= 0) {
            RtGeometry *proto = table->items[at].geom;
            vtotal += proto->vcount;
            ftotal += proto->fcount;
            has_uv = has_uv || proto->has_uv;
        } else {
            vtotal += 8;
            ftotal += 12;
        }
    }
    RtGeometry *g = geometry_alloc_uv(vtotal, ftotal, has_uv);
    int vbase = 0, fbase = 0;
    for (int e = 0; e < a->count; e++) {
        const RtInst *it = &a->items[e];
        const float *m = it->m;
        float det =
            m[0] * (m[5] * m[10] - m[9] * m[6]) -
            m[4] * (m[1] * m[10] - m[9] * m[2]) +
            m[8] * (m[1] * m[6] - m[5] * m[2]);
        const char *full = it->path
            ? path_join(it->path, it->shape) : it->shape;
        int slot = -1;
        if (it->has_material)
            slot = geometry_add_material(
                g, material_make(it->color[0], it->color[1],
                                 it->color[2], it->opacity,
                                 it->roughness, it->emissive[0],
                                 it->emissive[1], it->emissive[2]));
        int at = prototypes_find(table, it->shape);
        if (at < 0) {
            float *verts = &g->verts[3 * vbase];
            /* corner index bits: x*4 + y*2 + z, as in
             * rt_geometry_box */
            for (int i = 0; i < 8; i++) {
                float p[3] = {(i & 4) ? 0.5f : -0.5f,
                              (i & 2) ? 0.5f : -0.5f,
                              (i & 1) ? 0.5f : -0.5f};
                for (int row = 0; row < 3; row++) {
                    float acc = m[12 + row];
                    for (int col = 0; col < 3; col++)
                        acc += m[col * 4 + row] * p[col];
                    verts[3 * i + row] = acc;
                }
            }
            int pslot = geometry_add_path(g, full);
            int *out_faces = &g->faces[3 * fbase];
            for (int i = 0; i < 6; i++) {
                int quad[4] = {vbase + faces[i][0],
                               vbase + faces[i][1],
                               vbase + faces[i][2],
                               vbase + faces[i][3]};
                /* triangles (0,1,2) and (0,2,3), as gb_quad;
                 * mirror flips each triangle's winding */
                int tri[2][3] = {{quad[0], quad[1], quad[2]},
                                 {quad[0], quad[2], quad[3]}};
                for (int t = 0; t < 2; t++) {
                    int f = 2 * i + t;
                    out_faces[3 * f] = tri[t][0];
                    out_faces[3 * f + 1] =
                        det < 0 ? tri[t][2] : tri[t][1];
                    out_faces[3 * f + 2] =
                        det < 0 ? tri[t][1] : tri[t][2];
                    g->face_mat[fbase + f] = slot;
                    g->face_path[fbase + f] = pslot;
                }
            }
            vbase += 8;
            fbase += 12;
        } else {
            RtGeometry *proto = table->items[at].geom;
            for (int i = 0; i < proto->vcount; i++) {
                const float *p = &proto->verts[3 * i];
                float *q = &g->verts[3 * (vbase + i)];
                for (int row = 0; row < 3; row++) {
                    float acc = m[12 + row];
                    for (int col = 0; col < 3; col++)
                        acc += m[col * 4 + row] * p[col];
                    q[row] = acc;
                }
            }
            geometry_copy_uvs(g, vbase, proto);
            for (int i = 0; i < proto->fcount; i++) {
                int x = proto->faces[3 * i];
                int y = proto->faces[3 * i + 1];
                int z = proto->faces[3 * i + 2];
                g->faces[3 * (fbase + i)] = vbase + x;
                g->faces[3 * (fbase + i) + 1] =
                    vbase + (det < 0 ? z : y);
                g->faces[3 * (fbase + i) + 2] =
                    vbase + (det < 0 ? y : z);
                const char *paint = table->items[at].paint_path;
                if (it->has_material &&
                    (!paint ||
                     geometry_path_matches(
                         proto->face_path[i] >= 0
                             ? proto->paths[proto->face_path[i]]
                             : NULL,
                         paint))) {
                    g->face_mat[fbase + i] = slot;
                } else if (proto->face_mat[i] >= 0) {
                    g->face_mat[fbase + i] = geometry_add_material(
                        g, proto->materials[proto->face_mat[i]]);
                }
                const char *inner = proto->face_path[i] >= 0
                    ? proto->paths[proto->face_path[i]] : NULL;
                g->face_path[fbase + i] = geometry_add_path(
                    g, inner ? path_join(full, inner) : full);
            }
            vbase += proto->vcount;
            fbase += proto->fcount;
        }
    }
    return g;
}

RtGeometry *rt_instances_to_geometry(RtInstances *a) {
    return instances_bake(a, NULL);
}

RtGeometry *rt_instances_to_geometry_bound(RtInstances *a,
                                           RtPrototypes *table) {
    return instances_bake(a, table);
}

RtGeometry *rt_geometry_sphere(float radius, float segments, float rings) {
    int seg = seg_count(segments, 3);
    int rng = seg_count(rings, 2);
    GeomBuilder b = {0};
    int bottom_pole = gb_vertex(&b, 0.0f, -radius, 0.0f);
    int first_ring = -1, prev_ring = -1;
    for (int j = 1; j < rng; j++) {
        float phi = -1.5707963267948966f +
                    3.141592653589793f * (float)j / (float)rng;
        int ring = gb_ring(&b, radius * rt_cosf(phi), radius * rt_sinf(phi), seg);
        if (first_ring < 0) first_ring = ring;
        if (prev_ring >= 0) gb_band(&b, prev_ring, ring, seg);
        prev_ring = ring;
    }
    int top_pole = gb_vertex(&b, 0.0f, radius, 0.0f);
    if (first_ring >= 0) {
        gb_cap(&b, bottom_pole, first_ring, seg, 0);
        gb_cap(&b, top_pole, prev_ring, seg, 1);
    } else {
        /* rings == 2 would leave no interior ring; seg_count clamps
         * rings to >= 2, so j = 1 exists unless rng == 2 gives one
         * equator ring. (first_ring is set in that case.) */
        gb_cap(&b, bottom_pole, prev_ring, seg, 0);
        gb_cap(&b, top_pole, prev_ring, seg, 1);
    }
    return gb_finish(&b);
}

RtGeometry *rt_geometry_cylinder(float radius, float height,
                                 float segments) {
    int seg = seg_count(segments, 3);
    GeomBuilder b = {0};
    int bottom = gb_ring(&b, radius, -height * 0.5f, seg);
    int top = gb_ring(&b, radius, height * 0.5f, seg);
    gb_band(&b, bottom, top, seg);
    int bc = gb_vertex(&b, 0.0f, -height * 0.5f, 0.0f);
    int tc = gb_vertex(&b, 0.0f, height * 0.5f, 0.0f);
    gb_cap(&b, bc, bottom, seg, 0);
    gb_cap(&b, tc, top, seg, 1);
    return gb_finish(&b);
}

/* Open frustum band around Y: the lathe building block. Stack with
 * collect over a profile, add disc caps, weld the seams. */
RtGeometry *rt_geometry_lathe_band(float r_bottom, float r_top,
                                   float y_bottom, float y_top,
                                   float segments) {
    int seg = seg_count(segments, 3);
    GeomBuilder b = {0};
    int bottom = gb_ring(&b, r_bottom, y_bottom, seg);
    int top = gb_ring(&b, r_top, y_top, seg);
    gb_band(&b, bottom, top, seg);
    return gb_finish(&b);
}

/* Fan in the XZ plane at y = 0, facing +Y. */
RtGeometry *rt_geometry_disc(float radius, float segments) {
    int seg = seg_count(segments, 3);
    GeomBuilder b = {0};
    int ring = gb_ring(&b, radius, 0.0f, seg);
    int center = gb_vertex(&b, 0.0f, 0.0f, 0.0f);
    gb_cap(&b, center, ring, seg, 1);
    return gb_finish(&b);
}

RtGeometry *rt_geometry_torus(float path_radius, float tube_radius,
                              float segments, float tube_segments) {
    int seg = seg_count(segments, 3);
    int tube = seg_count(tube_segments, 3);
    GeomBuilder b = {0};
    for (int i = 0; i < seg; i++) {
        float u = 6.283185307179586f * (float)i / (float)seg;
        for (int j = 0; j < tube; j++) {
            float v = 6.283185307179586f * (float)j / (float)tube;
            float rr = path_radius + tube_radius * rt_cosf(v);
            gb_vertex(&b, rr * rt_cosf(u), tube_radius * rt_sinf(v),
                      rr * rt_sinf(u));
        }
    }
    for (int i = 0; i < seg; i++) {
        int i2 = (i + 1) % seg;
        for (int j = 0; j < tube; j++) {
            int j2 = (j + 1) % tube;
            gb_quad(&b, i * tube + j, i * tube + j2,
                    i2 * tube + j2, i2 * tube + j);
        }
    }
    return gb_finish(&b);
}

/* Capped tube swept along a helix around Y: center
 * (path_radius cos t, height * t / (turns*tau), path_radius sin t),
 * t in [0, turns*tau], base at y = 0. Frame: radial N, tangent T,
 * B = T x N. turns may be negative (left-handed). */
RtGeometry *rt_geometry_helix_tube(float path_radius, float tube_radius,
                                   float height, float turns,
                                   float segments, float sides) {
    int seg = seg_count(segments, 1);
    int sd = seg_count(sides, 3);
    GeomBuilder b = {0};
    float total = 6.283185307179586f * turns;
    int first_ring = -1, prev_ring = -1;
    float start_center[3] = {0}, end_center[3] = {0};
    for (int i = 0; i <= seg; i++) {
        float t = total * (float)i / (float)seg;
        float y = height * (float)i / (float)seg;
        float ct = rt_cosf(t), st = rt_sinf(t);
        float center[3] = {path_radius * ct, y, path_radius * st};
        /* derivative wrt t: (-Rp sin t, height/(turns*tau), Rp cos t);
         * when turns == 0 the path is a vertical line segment. */
        float dy = turns != 0.0f ? height / total : 1.0f;
        float tang[3] = {-path_radius * st, dy, path_radius * ct};
        if (turns == 0.0f) {
            tang[0] = 0.0f; tang[1] = 1.0f; tang[2] = 0.0f;
            center[0] = path_radius; center[2] = 0.0f;
        }
        float tl = sqrtf(tang[0] * tang[0] + tang[1] * tang[1] +
                         tang[2] * tang[2]);
        if (tl > 0) { tang[0] /= tl; tang[1] /= tl; tang[2] /= tl; }
        float nrm[3] = {ct, 0.0f, st};
        if (turns == 0.0f) { nrm[0] = 1.0f; nrm[2] = 0.0f; }
        float bin[3] = {tang[1] * nrm[2] - tang[2] * nrm[1],
                        tang[2] * nrm[0] - tang[0] * nrm[2],
                        tang[0] * nrm[1] - tang[1] * nrm[0]};
        int ring = b.vcount;
        for (int j = 0; j < sd; j++) {
            float phi = 6.283185307179586f * (float)j / (float)sd;
            float cp = rt_cosf(phi), sp = rt_sinf(phi);
            gb_vertex(&b,
                      center[0] + tube_radius * (cp * nrm[0] + sp * bin[0]),
                      center[1] + tube_radius * (cp * nrm[1] + sp * bin[1]),
                      center[2] + tube_radius * (cp * nrm[2] + sp * bin[2]));
        }
        if (first_ring < 0) {
            first_ring = ring;
            memcpy(start_center, center, sizeof(center));
        }
        if (prev_ring >= 0) {
            for (int j = 0; j < sd; j++) {
                int j2 = (j + 1) % sd;
                gb_quad(&b, prev_ring + j, prev_ring + j2,
                        ring + j2, ring + j);
            }
        }
        prev_ring = ring;
        memcpy(end_center, center, sizeof(center));
    }
    int sc = gb_vertex(&b, start_center[0], start_center[1],
                       start_center[2]);
    int ec = gb_vertex(&b, end_center[0], end_center[1], end_center[2]);
    for (int j = 0; j < sd; j++) {
        int j2 = (j + 1) % sd;
        gb_face(&b, sc, first_ring + j2, first_ring + j);
        gb_face(&b, ec, prev_ring + j, prev_ring + j2);
    }
    return gb_finish(&b);
}

/* Capped prism over a profile polygon in the XZ plane (points in
 * ring parametrization order), spanning y in [-height/2, height/2].
 * The profile must be star-shaped w.r.t. the origin for the cap
 * fans to be valid (regular polygon and star both are). */
static RtGeometry *extrude_profile(const float *radii, int n,
                                   float height) {
    GeomBuilder b = {0};
    int bottom = b.vcount;
    for (int i = 0; i < n; i++) {
        float a = 6.283185307179586f * (float)i / (float)n;
        gb_vertex(&b, radii[i] * rt_cosf(a), -height * 0.5f,
                  radii[i] * rt_sinf(a));
    }
    int top = b.vcount;
    for (int i = 0; i < n; i++) {
        float a = 6.283185307179586f * (float)i / (float)n;
        gb_vertex(&b, radii[i] * rt_cosf(a), height * 0.5f,
                  radii[i] * rt_sinf(a));
    }
    gb_band(&b, bottom, top, n);
    int bc = gb_vertex(&b, 0.0f, -height * 0.5f, 0.0f);
    int tc = gb_vertex(&b, 0.0f, height * 0.5f, 0.0f);
    gb_cap(&b, bc, bottom, n, 0);
    gb_cap(&b, tc, top, n, 1);
    return gb_finish(&b);
}

RtGeometry *rt_geometry_extrude_polygon(float sides, float radius,
                                        float height) {
    int n = seg_count(sides, 3);
    float *radii = malloc(sizeof(float) * (size_t)n);
    for (int i = 0; i < n; i++) radii[i] = radius;
    RtGeometry *g = extrude_profile(radii, n, height);
    free(radii);
    return g;
}

RtGeometry *rt_geometry_extrude_star(float points, float outer_radius,
                                     float inner_radius, float height) {
    int p = seg_count(points, 3);
    int n = 2 * p;
    float *radii = malloc(sizeof(float) * (size_t)n);
    for (int i = 0; i < n; i++)
        radii[i] = (i % 2 == 0) ? outer_radius : inner_radius;
    RtGeometry *g = extrude_profile(radii, n, height);
    free(radii);
    return g;
}


/* ---- generation from point lists (v0.27) ----
 * The operations that needed an array type: an arbitrary polygon
 * profile extruded, a profile point list lathed, and a tube swept
 * along a polyline path. Points arrive as a vec3 array. */

/* Ear-clipping triangulation of a simple polygon in the XZ plane.
 * idx holds vertex indices into pts (x = pts[3i], z = pts[3i+2]) in
 * canonical order (signed area < 0 in the (x, z) plane, so polygon
 * order triangles face +Y). Emits cap triangles through emit(i, j,
 * k) with indices into the caller's vertex array (base + idx). */
static float cross2_xz(const float *pts, int a, int b, int c) {
    float abx = pts[3 * b] - pts[3 * a];
    float abz = pts[3 * b + 2] - pts[3 * a + 2];
    float acx = pts[3 * c] - pts[3 * a];
    float acz = pts[3 * c + 2] - pts[3 * a + 2];
    return abx * acz - abz * acx;
}

static int point_in_tri_xz(const float *pts, int p, int a, int b,
                           int c) {
    /* Inside (or on) triangle a-b-c of canonical orientation iff
     * all three edge crosses are <= 0. */
    return cross2_xz(pts, a, b, p) <= 0.0f &&
           cross2_xz(pts, b, c, p) <= 0.0f &&
           cross2_xz(pts, c, a, p) <= 0.0f;
}

/* Capped prism over an arbitrary simple polygon profile (concave
 * allowed): points are vec3 with the profile plane in .x/.z (.y
 * ignored), extruded along Y spanning [-height/2, height/2]. The
 * profile may be given in either winding; it is normalized. Caps
 * are ear-clipped and share vertices with the walls, so the mesh
 * is closed. Fewer than 3 points (or a degenerate zero-area
 * profile) yields the empty geometry. */
RtGeometry *rt_geometry_extrude_profile(RtArray *points,
                                        float height) {
    int n = points->count;
    if (n < 3) return geometry_alloc(0, 0);
    const float *pts = points->data;
    float area2 = 0.0f;
    for (int i = 0; i < n; i++) {
        int j = (i + 1) % n;
        area2 += pts[3 * i] * pts[3 * j + 2] -
                 pts[3 * j] * pts[3 * i + 2];
    }
    if (area2 == 0.0f) return geometry_alloc(0, 0);
    int *order = malloc(sizeof(int) * (size_t)n);
    for (int i = 0; i < n; i++)
        order[i] = area2 < 0.0f ? i : n - 1 - i;
    GeomBuilder b = {0};
    int bottom = b.vcount;
    for (int i = 0; i < n; i++)
        gb_vertex(&b, pts[3 * order[i]], -height * 0.5f,
                  pts[3 * order[i] + 2]);
    int top = b.vcount;
    for (int i = 0; i < n; i++)
        gb_vertex(&b, pts[3 * order[i]], height * 0.5f,
                  pts[3 * order[i] + 2]);
    for (int i = 0; i < n; i++) {
        int j = (i + 1) % n;
        gb_quad(&b, bottom + i, bottom + j, top + j, top + i);
    }
    /* Ear clipping on the canonical order; the same triangles serve
     * the top cap as-is (+Y) and the bottom cap reversed (-Y). */
    int *idx = malloc(sizeof(int) * (size_t)n);
    for (int i = 0; i < n; i++) idx[i] = i;
    int m = n;
    int guard = 0;
    while (m > 3 && guard++ < 4 * n * n) {
        int clipped = 0;
        for (int i = 0; i < m; i++) {
            int ia = idx[(i + m - 1) % m];
            int ib = idx[i];
            int ic = idx[(i + 1) % m];
            if (cross2_xz(pts, order[ia], order[ib], order[ic]) >=
                0.0f)
                continue; /* reflex or collinear: not an ear tip */
            int blocked = 0;
            for (int k = 0; k < m; k++) {
                int ip = idx[k];
                if (ip == ia || ip == ib || ip == ic) continue;
                if (point_in_tri_xz(pts, order[ip], order[ia],
                                    order[ib], order[ic])) {
                    blocked = 1;
                    break;
                }
            }
            if (blocked) continue;
            gb_face(&b, top + ia, top + ib, top + ic);
            gb_face(&b, bottom + ia, bottom + ic, bottom + ib);
            memmove(idx + i, idx + i + 1,
                    sizeof(int) * (size_t)(m - i - 1));
            m--;
            clipped = 1;
            break;
        }
        if (!clipped) break; /* degenerate input; leave caps open */
    }
    if (m == 3) {
        gb_face(&b, top + idx[0], top + idx[1], top + idx[2]);
        gb_face(&b, bottom + idx[0], bottom + idx[2],
                bottom + idx[1]);
    }
    free(order);
    free(idx);
    return gb_finish(&b);
}

/* Lathe over a profile point list: points are vec3 with radius in
 * .x (>= 0) and height in .y (.z ignored), ordered bottom to top,
 * revolved around the Y axis. Rings are shared between bands (no
 * weld needed). An end radius > 0 is capped with a fan to the axis;
 * radius 0 becomes a pole vertex. The mesh is closed. Fewer than
 * 2 points yields the empty geometry. */
RtGeometry *rt_geometry_lathe_profile(RtArray *points,
                                      float segments) {
    int n = points->count;
    if (n < 2) return geometry_alloc(0, 0);
    int seg = seg_count(segments, 3);
    const float *pts = points->data;
    GeomBuilder b = {0};
    int *ring = malloc(sizeof(int) * (size_t)n);
    int *is_pole = malloc(sizeof(int) * (size_t)n);
    for (int i = 0; i < n; i++) {
        float r = pts[3 * i];
        float y = pts[3 * i + 1];
        is_pole[i] = r <= 1e-6f;
        ring[i] = is_pole[i] ? gb_vertex(&b, 0.0f, y, 0.0f)
                             : gb_ring(&b, r, y, seg);
    }
    for (int i = 0; i + 1 < n; i++) {
        if (is_pole[i] && is_pole[i + 1]) continue;
        if (is_pole[i])
            gb_cap(&b, ring[i], ring[i + 1], seg, 0);
        else if (is_pole[i + 1])
            gb_cap(&b, ring[i + 1], ring[i], seg, 1);
        else
            gb_band(&b, ring[i], ring[i + 1], seg);
    }
    if (!is_pole[0]) {
        int c = gb_vertex(&b, 0.0f, pts[1], 0.0f);
        gb_cap(&b, c, ring[0], seg, 0);
    }
    if (!is_pole[n - 1]) {
        int c = gb_vertex(&b, 0.0f, pts[3 * (n - 1) + 1], 0.0f);
        gb_cap(&b, c, ring[n - 1], seg, 1);
    }
    free(ring);
    free(is_pole);
    return gb_finish(&b);
}

/* One lathe surface over profile points (radii/ys, n points):
 * rings (or pole vertices at radius ~0) shared between bands,
 * no end caps. flip reverses every winding (the inner surface
 * of a shell). Ring base indices and pole flags are returned
 * through ring_out / pole_out (caller-allocated, n each) so
 * the caller can stitch rims. */
static void lathe_surface(GeomBuilder *b, const float *radii,
                          const float *ys, int n, int seg, int flip,
                          int *ring_out, int *pole_out) {
    for (int i = 0; i < n; i++) {
        pole_out[i] = radii[i] <= 1e-6f;
        ring_out[i] = pole_out[i]
                          ? gb_vertex(b, 0.0f, ys[i], 0.0f)
                          : gb_ring(b, radii[i], ys[i], seg);
    }
    for (int i = 0; i + 1 < n; i++) {
        if (pole_out[i] && pole_out[i + 1]) continue;
        if (pole_out[i])
            gb_cap(b, ring_out[i], ring_out[i + 1], seg, flip);
        else if (pole_out[i + 1])
            gb_cap(b, ring_out[i + 1], ring_out[i], seg, !flip);
        else if (flip)
            gb_band(b, ring_out[i + 1], ring_out[i], seg);
        else
            gb_band(b, ring_out[i], ring_out[i + 1], seg);
    }
}

/* Rim strip joining the outer and inner end rings of a shell.
 * at_start selects the profile-start end (rim faces against the
 * profile direction) vs the profile-end. A pole on one side
 * degenerates the strip to a fan; poles on both sides need no
 * rim (the two surfaces already close at their poles). */
static void lathe_rim(GeomBuilder *b, int outer, int outer_pole,
                      int inner, int inner_pole, int seg,
                      int at_start) {
    if (outer_pole && inner_pole) return;
    if (inner_pole) {
        gb_cap(b, inner, outer, seg, !at_start);
        return;
    }
    if (outer_pole) {
        gb_cap(b, outer, inner, seg, at_start);
        return;
    }
    for (int i = 0; i < seg; i++) {
        int j = (i + 1) % seg;
        if (at_start)
            gb_quad(b, outer + i, outer + j, inner + j, inner + i);
        else
            gb_quad(b, outer + j, outer + i, inner + i, inner + j);
    }
}

/* Open lathe shell over a profile point list (v0.85): like
 * rt_geometry_lathe_profile but the ends are NOT capped to the
 * axis -- a lampshade / bowl / umbrella profile stays open.
 * thickness <= 0 (or NaN) gives the single open surface (not
 * closed unless both ends are poles). thickness > 0 offsets
 * the profile inward along its plane normal (outward normal
 * (dy, -dr) for a bottom-to-top profile; miter-scaled at
 * corners, inner radius clamped at 0) and adds the reversed
 * inner surface plus rim strips at both ends, so the shell is
 * a closed solid of (approximately) that wall thickness; the
 * signed volume is the material volume. Thickness larger than
 * the local radius / curvature radius self-intersects -- the
 * author's budget, like segment counts. Faces carry provenance
 * paths "outer" / "inner" / "rim" for per-part painting.
 * Fewer than 2 points yields the empty geometry. */
RtGeometry *rt_geometry_lathe_shell(RtArray *points,
                                    float segments,
                                    float thickness) {
    int n = points->count;
    if (n < 2) return geometry_alloc(0, 0);
    int seg = seg_count(segments, 3);
    const float *pts = points->data;
    float *radii = malloc(sizeof(float) * (size_t)n);
    float *ys = malloc(sizeof(float) * (size_t)n);
    for (int i = 0; i < n; i++) {
        radii[i] = pts[3 * i];
        ys[i] = pts[3 * i + 1];
    }
    GeomBuilder b = {0};
    int *ring = malloc(sizeof(int) * (size_t)n);
    int *is_pole = malloc(sizeof(int) * (size_t)n);
    lathe_surface(&b, radii, ys, n, seg, 0, ring, is_pole);
    int outer_faces = b.fcount;
    int inner_faces = 0;
    if (thickness > 0.0f) {
        /* segment outward normals in the profile plane */
        float *snr = malloc(sizeof(float) * (size_t)(n - 1));
        float *sny = malloc(sizeof(float) * (size_t)(n - 1));
        for (int i = 0; i + 1 < n; i++) {
            float dr = radii[i + 1] - radii[i];
            float dy = ys[i + 1] - ys[i];
            float len = sqrtf(dr * dr + dy * dy);
            if (len <= 1e-9f) {
                snr[i] = 1.0f;
                sny[i] = 0.0f;
            } else {
                snr[i] = dy / len;
                sny[i] = -dr / len;
            }
        }
        float *ir = malloc(sizeof(float) * (size_t)n);
        float *iy = malloc(sizeof(float) * (size_t)n);
        for (int i = 0; i < n; i++) {
            float nr, ny, scale = 1.0f;
            if (i == 0) {
                nr = snr[0];
                ny = sny[0];
            } else if (i == n - 1) {
                nr = snr[n - 2];
                ny = sny[n - 2];
            } else {
                nr = snr[i - 1] + snr[i];
                ny = sny[i - 1] + sny[i];
                float len = sqrtf(nr * nr + ny * ny);
                if (len <= 1e-9f) {
                    nr = snr[i - 1];
                    ny = sny[i - 1];
                } else {
                    nr /= len;
                    ny /= len;
                    float dot = nr * snr[i - 1] + ny * sny[i - 1];
                    if (dot < 0.5f) dot = 0.5f;
                    scale = 1.0f / dot;
                }
            }
            ir[i] = radii[i] - thickness * scale * nr;
            if (ir[i] < 0.0f) ir[i] = 0.0f;
            iy[i] = ys[i] - thickness * scale * ny;
        }
        int *iring = malloc(sizeof(int) * (size_t)n);
        int *ipole = malloc(sizeof(int) * (size_t)n);
        lathe_surface(&b, ir, iy, n, seg, 1, iring, ipole);
        inner_faces = b.fcount - outer_faces;
        lathe_rim(&b, ring[0], is_pole[0], iring[0], ipole[0],
                  seg, 1);
        lathe_rim(&b, ring[n - 1], is_pole[n - 1], iring[n - 1],
                  ipole[n - 1], seg, 0);
        free(snr);
        free(sny);
        free(ir);
        free(iy);
        free(iring);
        free(ipole);
    }
    free(radii);
    free(ys);
    free(ring);
    free(is_pole);
    RtGeometry *g = gb_finish(&b);
    /* Face-group provenance (v0.75 paths): outer / inner / rim
     * are semantic parts only the generator can tell apart, and
     * authors routinely paint them differently (a shade's inner
     * surface glows). geometry_prefix composes on top
     * ("shade/outer"); a thickness-0 shell is all "outer". */
    int outer_slot = geometry_add_path(g, "outer");
    for (int i = 0; i < outer_faces; i++)
        g->face_path[i] = outer_slot;
    if (inner_faces > 0) {
        int inner_slot = geometry_add_path(g, "inner");
        for (int i = 0; i < inner_faces; i++)
            g->face_path[outer_faces + i] = inner_slot;
    }
    if (g->fcount > outer_faces + inner_faces) {
        int rim_slot = geometry_add_path(g, "rim");
        for (int i = outer_faces + inner_faces; i < g->fcount; i++)
            g->face_path[i] = rim_slot;
    }
    return g;
}

/* Capped tube swept along a polyline path (vec3 points) with
 * parallel-transport frames (the normal is projected onto the plane
 * perpendicular to each segment tangent, so the frame does not
 * twist beyond what the path forces). Duplicate consecutive points
 * reuse the previous tangent. Fewer than 2 points yields the empty
 * geometry. */
RtGeometry *rt_geometry_sweep_tube(RtArray *path, float radius,
                                   float sides) {
    int n = path->count;
    if (n < 2) return geometry_alloc(0, 0);
    int sd = seg_count(sides, 3);
    const float *pts = path->data;
    GeomBuilder b = {0};
    float tang[3] = {0.0f, 1.0f, 0.0f};
    float nrm[3] = {1.0f, 0.0f, 0.0f};
    int first_ring = -1, prev_ring = -1;
    for (int i = 0; i < n; i++) {
        /* segment tangent: forward difference, backward at the end */
        const float *p = pts + 3 * i;
        const float *q = pts + 3 * (i + 1 < n ? i + 1 : i - 1);
        float d[3] = {q[0] - p[0], q[1] - p[1], q[2] - p[2]};
        if (i + 1 >= n) { d[0] = -d[0]; d[1] = -d[1]; d[2] = -d[2]; }
        float dl = sqrtf(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]);
        if (dl > 1e-9f) {
            tang[0] = d[0] / dl;
            tang[1] = d[1] / dl;
            tang[2] = d[2] / dl;
        }
        /* parallel transport: project the previous normal */
        float dot = nrm[0] * tang[0] + nrm[1] * tang[1] +
                    nrm[2] * tang[2];
        nrm[0] -= dot * tang[0];
        nrm[1] -= dot * tang[1];
        nrm[2] -= dot * tang[2];
        float nl = sqrtf(nrm[0] * nrm[0] + nrm[1] * nrm[1] +
                         nrm[2] * nrm[2]);
        if (nl < 1e-6f) {
            float helper[3] = {0.0f, 1.0f, 0.0f};
            if (fabsf(tang[1]) > 0.9f) {
                helper[0] = 1.0f;
                helper[1] = 0.0f;
            }
            nrm[0] = helper[1] * tang[2] - helper[2] * tang[1];
            nrm[1] = helper[2] * tang[0] - helper[0] * tang[2];
            nrm[2] = helper[0] * tang[1] - helper[1] * tang[0];
            nl = sqrtf(nrm[0] * nrm[0] + nrm[1] * nrm[1] +
                       nrm[2] * nrm[2]);
        }
        nrm[0] /= nl; nrm[1] /= nl; nrm[2] /= nl;
        float bin[3] = {tang[1] * nrm[2] - tang[2] * nrm[1],
                        tang[2] * nrm[0] - tang[0] * nrm[2],
                        tang[0] * nrm[1] - tang[1] * nrm[0]};
        int ring = b.vcount;
        for (int j = 0; j < sd; j++) {
            float phi = 6.283185307179586f * (float)j / (float)sd;
            float cp = rt_cosf(phi), sp = rt_sinf(phi);
            gb_vertex(&b,
                      p[0] + radius * (cp * nrm[0] + sp * bin[0]),
                      p[1] + radius * (cp * nrm[1] + sp * bin[1]),
                      p[2] + radius * (cp * nrm[2] + sp * bin[2]));
        }
        if (first_ring < 0) first_ring = ring;
        if (prev_ring >= 0) {
            for (int j = 0; j < sd; j++) {
                int j2 = (j + 1) % sd;
                gb_quad(&b, prev_ring + j, prev_ring + j2,
                        ring + j2, ring + j);
            }
        }
        prev_ring = ring;
    }
    int sc = gb_vertex(&b, pts[0], pts[1], pts[2]);
    int ec = gb_vertex(&b, pts[3 * (n - 1)], pts[3 * (n - 1) + 1],
                       pts[3 * (n - 1) + 2]);
    for (int j = 0; j < sd; j++) {
        int j2 = (j + 1) % sd;
        gb_face(&b, sc, first_ring + j2, first_ring + j);
        gb_face(&b, ec, prev_ring + j, prev_ring + j2);
    }
    return gb_finish(&b);
}

/* Grid surface from a row-major position list (v0.44): positions
 * has rows*cols entries, index = row*cols + col, and each cell
 * becomes triangles (i, i+cols, i+1) and (i+1, i+cols, i+cols+1).
 * With x increasing along columns and y decreasing along rows
 * (a hanging cloth, row 0 at the top) the winding faces +Z.
 * This is the one generation op whose vertices the author
 * computes -- cloth and heightfield surfaces whose positions come
 * out of a fold -- so the shape is still a value built from data,
 * not a raw vertex list written by hand. Open surface: not
 * closed, no caps. A length mismatch or a grid smaller than 2x2
 * is a runtime error, never a silent clamp. */
RtGeometry *rt_geometry_grid(RtArray *positions, int cols, int rows) {
    if (cols < 2 || rows < 2 || positions->count != cols * rows) {
        fflush(stdout);
        fprintf(stderr,
                "error: geometry_grid needs cols >= 2, rows >= 2 and "
                "cols*rows positions, got cols %d, rows %d, %d "
                "positions\n",
                cols, rows, positions->count);
        exit(1);
    }
    GeomBuilder b = {0};
    const float *pts = positions->data;
    for (int i = 0; i < positions->count; i++)
        gb_vertex(&b, pts[3 * i], pts[3 * i + 1], pts[3 * i + 2]);
    for (int r = 0; r + 1 < rows; r++)
        for (int c = 0; c + 1 < cols; c++) {
            int i = r * cols + c;
            gb_face(&b, i, i + cols, i + 1);
            gb_face(&b, i + 1, i + cols, i + cols + 1);
        }
    return gb_finish(&b);
}

/* Emitted-geometry record (for --summary): totals + bounds, plus
 * the face-budget breakdown (v0.78): one record per emitted
 * geometry (name / verts / faces, emission order) and face counts
 * aggregated by provenance path across all emitted geometries
 * (first-appearance order), so a scene whose face count blew up
 * says which piece or group is heavy instead of only the total.
 * Names and paths point into arena strings / string globals and
 * are read before the frame reset, like the instance records. */
static int emitted_geometries = 0;
static long long emitted_geometry_verts = 0;
static long long emitted_geometry_faces = 0;
static float geometry_mn[3], geometry_mx[3];

typedef struct {
    const char *name; /* NULL unnamed */
    long long verts;
    long long faces;
} EmittedGeometry;

static EmittedGeometry *emitted_geometry_list = NULL;
static int emitted_geometry_list_cap = 0;

typedef struct {
    const char *path;
    long long faces;
} EmittedGeometryPath;

static EmittedGeometryPath *emitted_geometry_paths = NULL;
static int emitted_geometry_path_count = 0;
static int emitted_geometry_path_cap = 0;
static long long emitted_geometry_unpathed_faces = 0;

static void record_emitted_geometry(RtGeometry *a, const char *name) {
    if (emitted_geometries == emitted_geometry_list_cap) {
        emitted_geometry_list_cap =
            emitted_geometry_list_cap ? emitted_geometry_list_cap * 2 : 16;
        emitted_geometry_list = realloc(
            emitted_geometry_list,
            sizeof(EmittedGeometry) * (size_t)emitted_geometry_list_cap);
    }
    emitted_geometry_list[emitted_geometries].name = name;
    emitted_geometry_list[emitted_geometries].verts = a->vcount;
    emitted_geometry_list[emitted_geometries].faces = a->fcount;
    if (a->pcount > 0) {
        /* count per slot first, then merge slots into the global
         * path table: O(faces + slots * paths), not O(faces *
         * paths) */
        long long *slot_faces =
            calloc((size_t)a->pcount, sizeof(long long));
        for (int i = 0; i < a->fcount; i++) {
            int slot = a->face_path[i];
            if (slot >= 0)
                slot_faces[slot]++;
            else
                emitted_geometry_unpathed_faces++;
        }
        for (int s = 0; s < a->pcount; s++) {
            if (slot_faces[s] == 0) continue;
            int j;
            for (j = 0; j < emitted_geometry_path_count; j++)
                if (strcmp(emitted_geometry_paths[j].path,
                           a->paths[s]) == 0)
                    break;
            if (j == emitted_geometry_path_count) {
                if (emitted_geometry_path_count ==
                    emitted_geometry_path_cap) {
                    emitted_geometry_path_cap =
                        emitted_geometry_path_cap
                            ? emitted_geometry_path_cap * 2
                            : 16;
                    emitted_geometry_paths = realloc(
                        emitted_geometry_paths,
                        sizeof(EmittedGeometryPath) *
                            (size_t)emitted_geometry_path_cap);
                }
                emitted_geometry_paths[j].path = a->paths[s];
                emitted_geometry_paths[j].faces = 0;
                emitted_geometry_path_count++;
            }
            emitted_geometry_paths[j].faces += slot_faces[s];
        }
        free(slot_faces);
    } else {
        emitted_geometry_unpathed_faces += a->fcount;
    }
}

/* Geometry block body (material table, path table, vertices,
 * faces), shared by rt_geometry_emit and the prototype blocks of
 * rt_instanced_emit (v0.98). The keyword prefix differs
 * ("geometry" vs "prototype") so a parser that does not know
 * instanced blocks cannot mistake prototype vertices/faces for
 * the previous geometry's; the element instance lines inside an
 * instanced block stay plain "instance" lines, so older tools
 * still see every element at box granularity. */
static void print_geometry_body(RtGeometry *a, const char *prefix) {
    if (values_only) return;
    char kw[32];
    for (int i = 0; i < a->mcount; i++) {
        RtMaterial *m = &a->materials[i];
        snprintf(kw, sizeof kw, "%s_material", prefix);
        print_material_line(kw, m->color, m->opacity, m->roughness,
                            m->emissive);
    }
    for (int i = 0; i < a->pcount; i++)
        printf("%s_path %s\n", prefix, a->paths[i]);
    const char *vk = strcmp(prefix, "geometry") == 0
        ? "vertex" : "prototype_vertex";
    for (int i = 0; i < a->vcount; i++)
        if (a->has_uv)
            printf("%s %.9g %.9g %.9g %.9g %.9g\n", vk,
                   (double)a->verts[3 * i],
                   (double)a->verts[3 * i + 1],
                   (double)a->verts[3 * i + 2],
                   (double)a->uvs[2 * i],
                   (double)a->uvs[2 * i + 1]);
        else
            printf("%s %.9g %.9g %.9g\n", vk,
                   (double)a->verts[3 * i],
                   (double)a->verts[3 * i + 1],
                   (double)a->verts[3 * i + 2]);
    for (int i = 0; i < a->fcount; i++) {
        const char *fk = strcmp(prefix, "geometry") == 0
            ? "face" : "prototype_face";
        if (a->pcount)
            printf("%s %d %d %d %d %d\n", fk, a->faces[3 * i],
                   a->faces[3 * i + 1], a->faces[3 * i + 2],
                   a->face_mat[i], a->face_path[i]);
        else if (a->mcount)
            printf("%s %d %d %d %d\n", fk, a->faces[3 * i],
                   a->faces[3 * i + 1], a->faces[3 * i + 2],
                   a->face_mat[i]);
        else
            printf("%s %d %d %d\n", fk, a->faces[3 * i],
                   a->faces[3 * i + 1], a->faces[3 * i + 2]);
    }
}

#ifdef DCC_DIRECT_V1
_Static_assert(sizeof(RtMaterial) == 8 * sizeof(float), "materials v1 layout");
__attribute__((import_module("env"), import_name("dcc_geometry_v1")))
void host_geometry(const char *name, int nv, const float *xyz, const float *uv,
                   int nf, const int *indices, int nm, const RtMaterial *materials,
                   const int *face_mat, int np, const char **paths,
                   const int *face_path, int prototype, const char *paint);

static void direct_geometry(RtGeometry *g, const char *name, int prototype,
                            const char *paint) {
    host_geometry(name, g->vcount, g->verts, g->has_uv ? g->uvs : NULL,
                  g->fcount, g->faces, g->mcount, g->materials, g->face_mat,
                  g->pcount, g->paths, g->face_path, prototype, paint);
}
#endif

void rt_geometry_emit(RtGeometry *a, const char *name) {
#ifdef DCC_DIRECT_V1
    if (direct_output) {
        direct_geometry(a, name, 0, NULL);
        return;
    }
#endif
    if (!values_only)
        printf("geometry %s %d %d\n", name ? name : "(none)",
               a->vcount, a->fcount);
    print_geometry_body(a, "geometry");
    if (a->vcount) {
        float mn[3], mx[3];
        rt_geometry_bounds(a, mn, mx);
        if (emitted_geometries == 0)
            bounds_init(geometry_mn, geometry_mx);
        for (int axis = 0; axis < 3; axis++) {
            if (mn[axis] < geometry_mn[axis]) geometry_mn[axis] = mn[axis];
            if (mx[axis] > geometry_mx[axis]) geometry_mx[axis] = mx[axis];
        }
    }
    record_emitted_geometry(a, name);
    emitted_geometries++;
    emitted_geometry_verts += a->vcount;
    emitted_geometry_faces += a->fcount;
}

/* Instanced emission (v0.98): `instanced parts with table;`
 * writes the part set and its prototypes table as one block so
 * an exit can share one prototype geometry per shape kind
 * instead of baking a copy per element (the exit-side
 * counterpart of instances_to_geometry(parts, table), with the
 * same locality: the binding means something only inside this
 * block). Format:
 *   instanced <prototype_count> <element_count>
 *   prototype <shape> <verts> <faces>   (per used binding,
 *     table order; an optional prototype_paint <path> line
 *     follows for a partial-paint binding (v1.02), then body
 *     lines prototype_material/_path/_vertex/_face, same
 *     layout as a geometry block)
 *   instance <path/shape> <16 floats>   (per element, order
 *     preserved; material line follows as usual)
 * Semantics mirror the bake: an unbound shape stays a unit box,
 * an empty-geometry binding suppresses its elements (they are
 * not emitted), a binding no element carries is not emitted,
 * an element's explicit material overrides the whole prototype
 * (or only the faces under the binding's paint path, v1.02),
 * and prototype-internal provenance paths nest under the element
 * name at the exit. Element identity (full provenance name) and
 * the general mat4 (shear included) cross over unchanged --
 * the two things TRS-array instancing forms (USD PointInstancer,
 * glTF EXT_mesh_gpu_instancing) would drop; see DESIGN v0.98. */
void rt_instanced_emit(RtInstances *a, RtPrototypes *table) {
    /* used bindings: some element carries the shape and the
     * prototype is non-empty (empty suppresses, as in the bake) */
    int nproto = 0, nelem = 0;
    for (int i = 0; i < table->count; i++) {
        if (table->items[i].geom->fcount == 0) continue;
        for (int e = 0; e < a->count; e++)
            if (a->items[e].shape &&
                strcmp(a->items[e].shape, table->items[i].shape) == 0) {
                nproto++;
                break;
            }
    }
    for (int e = 0; e < a->count; e++) {
        int at = a->items[e].shape
            ? prototypes_find(table, a->items[e].shape) : -1;
        if (at >= 0 && table->items[at].geom->fcount == 0)
            continue; /* suppressed by empty binding */
        nelem++;
    }
#ifdef DCC_DIRECT_V1
    if (direct_output) {
        if (!nelem) return;
        /* Keep table scope local to this one callback. Compact only
         * when empty bindings suppress some of the input elements. */
        for (int i = 0; i < table->count; i++) {
            RtGeometry *g = table->items[i].geom;
            if (!g->fcount) continue;
            for (int j = 0; j < a->count; j++) {
                const char *shape = a->items[j].shape;
                if (shape && strcmp(shape, table->items[i].shape) == 0) {
                    direct_geometry(g, shape, 1, table->items[i].paint_path);
                    break;
                }
            }
        }
        RtInst *items = a->items;
        if (nelem != a->count) {
            items = arena_alloc(sizeof(RtInst) * (size_t)nelem);
            int j = 0;
            for (int i = 0; i < a->count; i++) {
                const char *shape = a->items[i].shape;
                int at = shape ? prototypes_find(table, shape) : -1;
                if (at < 0 || table->items[at].geom->fcount)
                    items[j++] = a->items[i];
            }
        }
        host_instances(items, nelem, sizeof(RtInst));
        return;
    }
#endif
    if (!values_only) printf("instanced %d %d\n", nproto, nelem);
    for (int i = 0; i < table->count; i++) {
        RtGeometry *g = table->items[i].geom;
        if (g->fcount == 0) continue;
        int used = 0;
        for (int e = 0; e < a->count; e++)
            if (a->items[e].shape &&
                strcmp(a->items[e].shape, table->items[i].shape) == 0) {
                used = 1;
                break;
            }
        if (!used) continue;
        if (!values_only) {
            printf("prototype %s %d %d\n", table->items[i].shape,
                   g->vcount, g->fcount);
            if (table->items[i].paint_path)
                printf("prototype_paint %s\n",
                       table->items[i].paint_path);
        }
        print_geometry_body(g, "prototype");
        emitted_instanced_prototypes++;
    }
    for (int e = 0; e < a->count; e++) {
        const RtInst *it = &a->items[e];
        int at = it->shape ? prototypes_find(table, it->shape) : -1;
        long long faces = 12; /* unbound: unit box */
        if (at >= 0) {
            if (table->items[at].geom->fcount == 0)
                continue; /* suppressed */
            faces = table->items[at].geom->fcount;
        }
        if (!it->path) {
            emit_instance_faces(it->shape, it->m, faces);
        } else {
            size_t n = strlen(it->path) + 1 + strlen(it->shape) + 1;
            char *full = arena_alloc(n);
            snprintf(full, n, "%s/%s", it->path, it->shape);
            emit_instance_faces(full, it->m, faces);
        }
        if (it->has_material)
            print_material_line("material", it->color, it->opacity,
                                it->roughness, it->emissive);
    }
}

/* ---- field values (v0.13): signed distance fields ----
 *
 * A field value is an immutable expression tree for a signed
 * distance function: point -> distance to the surface (negative
 * inside). This is the volume/metaball answer to "mesh construction
 * is a different beast from transform hierarchies": the author
 * writes the shape as a field expression -- primitives combined
 * with CSG (union / intersect / subtract), smooth blends
 * (metaballs), domain repetition and transforms -- and topology
 * management (seams, welding, closedness) never appears in the
 * authoring text. field_to_geometry extracts a mesh by sampling
 * the field on a grid and running marching tetrahedra; the result
 * is an ordinary geometry value, so bounds / volume / closed
 * queries and the OBJ/USD exporters apply unchanged.
 *
 * Why an expression tree as the value (not a compound-as-function):
 * the language has no function values, so a compound cannot be
 * passed to an extractor. A tree is a plain immutable value like
 * instances/splats/geometry: compounds return fields, collect
 * unions them (collect merge for fields is union; the empty field
 * is +inf everywhere, the union identity), mat4 * field transforms
 * the domain. Evaluation is a tree walk per sample point; the
 * compound boundaries that built the tree are already erased by
 * inlining, and the tree itself is data, not code.
 *
 * Distance exactness: primitives are exact SDFs. CSG min/max and
 * smooth-min are the standard approximations (sign is exact for
 * hard CSG; smooth union bulges by up to k/4 at the blend, which
 * is the metaball look). Repeat is exact only when the shape fits
 * in one cell. Transform evaluates the child at the inverse-mapped
 * point and scales the distance by the smallest column length of
 * the matrix: exact for rigid + uniform scale, a conservative
 * underestimate otherwise (sign stays exact, which is what mesh
 * extraction mostly needs; interpolation accuracy degrades under
 * strong non-uniform scale). Domain warps (v1.06: twist / bend /
 * mirror) evaluate the child at the warped point with no distance
 * rescaling: the sign is exact, the magnitude is distorted by the
 * warp Jacobian (mirror is an exact SDF; twist shears by up to
 * sqrt(1 + (rate * r)^2) at radius r; bend stretches tangentially
 * by rho / R at distance rho from the center of curvature). The
 * gradient is the exact derivative of the value as defined, so
 * its length exposes the distortion.
 *
 * The Mandelbulb primitive (v1.07) is the one escape-time node:
 * its value is the standard distance estimate
 * 0.5 * log(r) * r / dr from the spherical-power iteration
 * z <- z^power + c, not an exact SDF. The sign is the useful
 * part (negative where the orbit has not escaped within the
 * iteration budget, up to the estimator's usual fuzz at the
 * boundary), and the magnitude is an estimate whose gradient
 * length is generally not 1. It exists as a parameterized
 * primitive rather than an author-defined distance function
 * because the language has no function values: a compound
 * cannot be handed to the extractor, and closures would break
 * the value semantics every other field node has. Other
 * escape-time families (Mandelbox and friends) would be
 * further primitives of the same shape if demand appears.
 *
 * Extraction bounds are explicit (field_to_geometry takes min/max
 * corners): a field may be infinite (plane, repeat), so there is
 * no field_bounds query. If the surface crosses the extraction
 * box the mesh is open there; authors leave a margin and assert
 * geometry_closed.
 */

enum {
    FIELD_EMPTY, FIELD_SPHERE, FIELD_BOX, FIELD_TORUS, FIELD_CAPSULE,
    FIELD_CYLINDER, FIELD_PLANE, FIELD_UNION, FIELD_INTERSECT,
    FIELD_SUBTRACT, FIELD_SMOOTH_UNION, FIELD_SMOOTH_SUBTRACT,
    FIELD_SMOOTH_INTERSECT, FIELD_OFFSET, FIELD_REPEAT,
    FIELD_TRANSFORM, FIELD_TWIST, FIELD_BEND, FIELD_MIRROR,
    FIELD_MANDELBULB
};

typedef struct RtField {
    int kind;
    float p[8];            /* per-kind parameters (see constructors) */
    float inv[16];         /* FIELD_TRANSFORM: inverse matrix */
    struct RtField *a, *b; /* children; b only for binary ops */
    /* Acceleration metadata (v0.73), computed bottom-up by
     * field_finish at construction: an axis-aligned box that
     * contains the solid {f < 0} (empty box mn > mx for the empty
     * field, infinite box when no finite bound is known), and a
     * lower-bound factor with the invariant
     *     p outside the box  =>  f(p) >= lb_factor * dist(p, box)
     * (lb_factor in [0, 1]; 0 when only f(p) >= 0 is known).
     * Evaluation propagates a clamp window [lo, hi] and prunes a
     * subtree when its lower bound reaches hi, which is exact:
     * the returned value is always clamp(f(p), lo, hi), bit for
     * bit the unpruned value whenever it lands inside the window.
     * See field_eval_clip. */
    float bmn[3], bmx[3];
    float lb_factor;
    void *accel;      /* FieldAccel* for large unions, or NULL */
    int accel_state;  /* 0 = unbuilt, 1 = built, 2 = unavailable */
    int accel_evals;  /* evaluations seen before building */
    int node_count;       /* subtree size, for the exact-walk
                           * heuristic in field_eval */
    int union_leaves;     /* flattened leaf count if UNION */
    int max_union_leaves; /* largest union in the subtree */
} RtField;

static RtField *field_node(int kind, RtField *a, RtField *b) {
    RtField *f = arena_alloc_zero(sizeof(RtField));
    f->kind = kind;
    f->a = a;
    f->b = b;
    f->node_count = 1 + (a ? a->node_count : 0)
        + (b ? b->node_count : 0);
    if (kind == FIELD_UNION)
        f->union_leaves =
            (a->kind == FIELD_UNION ? a->union_leaves : 1)
            + (b->kind == FIELD_UNION ? b->union_leaves : 1);
    f->max_union_leaves = f->union_leaves;
    if (a && a->max_union_leaves > f->max_union_leaves)
        f->max_union_leaves = a->max_union_leaves;
    if (b && b->max_union_leaves > f->max_union_leaves)
        f->max_union_leaves = b->max_union_leaves;
    return f;
}

static float field_smin(float a, float b, float k) {
    if (k <= 0.0f) return a < b ? a : b;
    float h = 0.5f + 0.5f * (b - a) / k;
    /* Dominance is exact (v0.73): once |a - b| >= k the blend is
     * the smaller input itself. The previous form evaluated
     * b + (a - b) * 1 there, which rounds away from a by an ulp
     * when b >> a -- and made the value depend on the losing
     * input's magnitude, which accelerated evaluation (it caps
     * the losing subtree) cannot reproduce. Returning the
     * smaller input directly is both the mathematical smin and
     * what makes pruning bit-exact. It also makes smooth union
     * with the empty field (+inf) the identity instead of NaN. */
    if (h <= 0.0f) return b;
    if (h >= 1.0f) return a;
    return b + (a - b) * h - k * h * (1.0f - h);
}

/* Smooth maximum (v1.05): the dual of field_smin, for smooth
 * intersect. smax(a, b, k) >= max(a, b), overshooting by up to
 * k/4 where a == b, so a smooth intersection rounds the edge
 * inward (material removed, the fillet look) where smooth union
 * bulges outward. Dominance is exact like field_smin: once
 * |a - b| >= k the result is the larger input itself. */
static float field_smax(float a, float b, float k) {
    if (k <= 0.0f) return a > b ? a : b;
    return -field_smin(-a, -b, k);
}

/* Domain warps (v1.06): twist / bend / mirror evaluate the child
 * at q = phi(p), where phi is the inverse of the shape-space
 * deformation, so the solid is the deformed child solid and the
 * sign is exact. No distance rescaling (see the header comment
 * for the distortion each warp introduces).
 *
 * twist(rate): rotation about Y whose angle grows with height.
 * The cross-section at height y is the child cross-section
 * rotated by mat4_rotation_y(rate * y), so phi rotates p back
 * by that angle. Radius and height are preserved.
 * bend(rate): the X axis bends toward +Y for rate > 0 (toward
 * -Y for rate < 0), arc-length preserving on the axis itself:
 * the child point (x, 0, z) lands at angle rate * x on the
 * circle of radius 1 / |rate| tangent to the X axis at the
 * origin. phi recovers (angle / rate, signed radial offset).
 * The center of curvature (0, 1 / rate, z) is singular: phi
 * maps it to (0, 1 / rate, z) by convention and the gradient
 * there is zero. rate == 0 is the identity.
 * mirror(normal): fold across the plane through the origin
 * with the given normal (stored normalized). The effective
 * solid is the child solid's kept half (dot(p, n) >= 0) plus
 * its reflection; child material in the folded half is never
 * sampled. Authors build a half shape in the kept half. */
static void field_warp_point(const RtField *f, float x, float y,
                             float z, float q[3]) {
    switch (f->kind) {
    case FIELD_TWIST: {
        float theta = f->p[0] * y;
        float c = rt_cosf(theta), s = rt_sinf(theta);
        q[0] = c * x - s * z;
        q[1] = y;
        q[2] = s * x + c * z;
        return;
    }
    case FIELD_BEND: {
        float k = f->p[0];
        if (k == 0.0f) {
            q[0] = x; q[1] = y; q[2] = z;
            return;
        }
        float u = k * x, v = 1.0f - k * y;
        float rt = sqrtf(u * u + v * v);
        if (!(rt > 0.0f)) {
            q[0] = 0.0f; q[1] = 1.0f / k; q[2] = z;
            return;
        }
        q[0] = rt_atan2f(u, v) / k;
        q[1] = (1.0f - rt) / k;
        q[2] = z;
        return;
    }
    case FIELD_MIRROR: {
        float d = f->p[0] * x + f->p[1] * y + f->p[2] * z;
        if (d < 0.0f) {
            q[0] = x - 2.0f * d * f->p[0];
            q[1] = y - 2.0f * d * f->p[1];
            q[2] = z - 2.0f * d * f->p[2];
        } else {
            q[0] = x; q[1] = y; q[2] = z;
        }
        return;
    }
    default:
        q[0] = x; q[1] = y; q[2] = z;
        return;
    }
}

/* Mandelbulb distance estimate (v1.07): the escape-time
 * iteration z <- z^power + c in spherical coordinates, with
 * the derivative accumulator dr for the standard estimate
 * 0.5 * log(r) * r / dr. The polar axis is -Y in author
 * coordinates (the iteration runs on c = (x, -y, z)), so the
 * bulb's long axis extends toward +Y, up in a Y-up scene; the
 * shape is rotationally symmetric about Y either way. Bailout
 * radius 2: for power >= 2 an orbit with |z| > 2 and |c| <= 2
 * grows without bound, and |c| > 2 escapes immediately, which
 * is what makes the solid box [-2, 2]^3 in field_finish sound.
 *
 * Arithmetic is double with the runtime's own rt_d* libm, so
 * native and Wasm agree bit for bit (v0.83). When grad is
 * non-NULL the gradient of the estimate as defined is also
 * returned, by differentiating the iteration itself (forward
 * automatic differentiation: dz/dc as a 3x3 Jacobian through
 * the spherical power, whose Jacobian in the orthonormal
 * spherical basis is diag(a, a, a * sin(power*theta)/sin(theta))
 * with a = power * r^(power-1), plus the dr recurrence). The
 * estimate is only piecewise smooth -- the escape iteration
 * count changes across the boundary and the spherical power
 * is not differentiable on the polar axis -- so at those
 * points this is the derivative of the branch taken, a
 * deterministic subgradient in the same spirit as the CSG
 * kinks. The exact center is a convention: value -1 (inside),
 * gradient zero, like the sphere center. */
static float field_mandelbulb_eval(const RtField *f, float x,
                                   float y, float z,
                                   double grad[3]) {
    double power = f->p[0];
    int iterations = (int)f->p[1];
    double c[3] = {x, -(double)y, z};
    double zz[3] = {c[0], c[1], c[2]};
    double jac[3][3] = {{1.0, 0.0, 0.0},
                        {0.0, 1.0, 0.0},
                        {0.0, 0.0, 1.0}};
    double dr = 1.0;
    double gdr[3] = {0.0, 0.0, 0.0};
    double r = 0.0;
    for (int i = 0; i < iterations; i++) {
        r = sqrt(zz[0] * zz[0] + zz[1] * zz[1] + zz[2] * zz[2]);
        if (r > 2.0) break;
        if (r < 1e-12) {
            /* z^power and its derivative both vanish here
             * (power >= 2), so the orbit restarts from c. */
            zz[0] = c[0]; zz[1] = c[1]; zz[2] = c[2];
            for (int a = 0; a < 3; a++)
                for (int b = 0; b < 3; b++)
                    jac[a][b] = a == b ? 1.0 : 0.0;
            dr = 1.0;
            gdr[0] = gdr[1] = gdr[2] = 0.0;
            continue;
        }
        double rho = sqrt(zz[0] * zz[0] + zz[2] * zz[2]);
        double theta = rt_datan2(rho, zz[1]);
        double phi = rt_datan2(zz[2], zz[0]);
        double zr = rt_dpow(r, power);
        double a = power * rt_dpow(r, power - 1.0);
        if (grad) {
            double st = rt_dsin(theta), ct = rt_dcos(theta);
            double sp = rt_dsin(phi), cp = rt_dcos(phi);
            double snt = rt_dsin(power * theta);
            double cnt = rt_dcos(power * theta);
            double snp = rt_dsin(power * phi);
            double cnp = rt_dcos(power * phi);
            double er[3] = {st * cp, ct, st * sp};
            double et[3] = {ct * cp, -st, ct * sp};
            double ep[3] = {-sp, 0.0, cp};
            double er2[3] = {snt * cnp, cnt, snt * snp};
            double et2[3] = {cnt * cnp, -snt, cnt * snp};
            double ep2[3] = {-snp, 0.0, cnp};
            double ratio;
            if (rt_dabs(st) > 1e-12)
                ratio = snt / st;
            else if (theta < 1.5707963267948966)
                ratio = power;
            else
                ratio = -power * rt_dcos(power * 3.141592653589793);
            double jf[3][3] = {{0.0, 0.0, 0.0},
                               {0.0, 0.0, 0.0},
                               {0.0, 0.0, 0.0}};
            const double *outs[3] = {er2, et2, ep2};
            const double *ins[3] = {er, et, ep};
            double scales[3] = {1.0, 1.0, ratio};
            for (int t = 0; t < 3; t++)
                for (int u = 0; u < 3; u++)
                    for (int v = 0; v < 3; v++)
                        jf[u][v] += a * scales[t]
                            * outs[t][u] * ins[t][v];
            double coef = power * (power - 1.0)
                * rt_dpow(r, power - 2.0) * dr;
            double ngdr[3];
            for (int v = 0; v < 3; v++) {
                double erj = er[0] * jac[0][v]
                    + er[1] * jac[1][v] + er[2] * jac[2][v];
                ngdr[v] = coef * erj + a * gdr[v];
            }
            gdr[0] = ngdr[0]; gdr[1] = ngdr[1]; gdr[2] = ngdr[2];
            double njac[3][3];
            for (int u = 0; u < 3; u++)
                for (int v = 0; v < 3; v++) {
                    double s = u == v ? 1.0 : 0.0;
                    for (int w = 0; w < 3; w++)
                        s += jf[u][w] * jac[w][v];
                    njac[u][v] = s;
                }
            for (int u = 0; u < 3; u++)
                for (int v = 0; v < 3; v++)
                    jac[u][v] = njac[u][v];
        }
        dr = a * dr + 1.0;
        double snt = rt_dsin(power * theta);
        zz[0] = zr * snt * rt_dcos(power * phi) + c[0];
        zz[1] = zr * rt_dcos(power * theta) + c[1];
        zz[2] = zr * snt * rt_dsin(power * phi) + c[2];
        r = sqrt(zz[0] * zz[0] + zz[1] * zz[1] + zz[2] * zz[2]);
    }
    if (r == 0.0) {
        if (grad) grad[0] = grad[1] = grad[2] = 0.0;
        return -1.0f;
    }
    double h = 0.5 * r * rt_dlog(r);
    if (grad) {
        double hp = 0.5 * (rt_dlog(r) + 1.0);
        double g[3];
        for (int v = 0; v < 3; v++) {
            double erj = (zz[0] * jac[0][v] + zz[1] * jac[1][v]
                          + zz[2] * jac[2][v]) / r;
            g[v] = (hp * erj * dr - h * gdr[v]) / (dr * dr);
        }
        grad[0] = g[0];
        grad[1] = -g[1];
        grad[2] = g[2];
    }
    return (float)(h / dr);
}

static float field_eval_exact(const RtField *f, float x, float y,
                              float z) {
    switch (f->kind) {
    case FIELD_EMPTY:
        return INFINITY;
    case FIELD_SPHERE:
        return sqrtf(x * x + y * y + z * z) - f->p[0];
    case FIELD_BOX: {
        float qx = fabsf(x) - f->p[0];
        float qy = fabsf(y) - f->p[1];
        float qz = fabsf(z) - f->p[2];
        float ox = qx > 0.0f ? qx : 0.0f;
        float oy = qy > 0.0f ? qy : 0.0f;
        float oz = qz > 0.0f ? qz : 0.0f;
        float outside = sqrtf(ox * ox + oy * oy + oz * oz);
        float m = qx > qy ? qx : qy;
        m = m > qz ? m : qz;
        return outside + (m < 0.0f ? m : 0.0f);
    }
    case FIELD_TORUS: {
        float qx = sqrtf(x * x + z * z) - f->p[0];
        return sqrtf(qx * qx + y * y) - f->p[1];
    }
    case FIELD_CAPSULE: {
        float pax = x - f->p[0], pay = y - f->p[1], paz = z - f->p[2];
        float bax = f->p[3] - f->p[0], bay = f->p[4] - f->p[1];
        float baz = f->p[5] - f->p[2];
        float bb = bax * bax + bay * bay + baz * baz;
        float h = bb > 0.0f
            ? (pax * bax + pay * bay + paz * baz) / bb : 0.0f;
        h = h < 0.0f ? 0.0f : (h > 1.0f ? 1.0f : h);
        float dx = pax - bax * h, dy = pay - bay * h, dz = paz - baz * h;
        return sqrtf(dx * dx + dy * dy + dz * dz) - f->p[6];
    }
    case FIELD_CYLINDER: {
        float dx = sqrtf(x * x + z * z) - f->p[0];
        float dy = fabsf(y) - f->p[1];
        float ox = dx > 0.0f ? dx : 0.0f;
        float oy = dy > 0.0f ? dy : 0.0f;
        float m = dx > dy ? dx : dy;
        return sqrtf(ox * ox + oy * oy) + (m < 0.0f ? m : 0.0f);
    }
    case FIELD_PLANE:
        return f->p[0] * x + f->p[1] * y + f->p[2] * z - f->p[3];
    case FIELD_MANDELBULB:
        return field_mandelbulb_eval(f, x, y, z, NULL);
    case FIELD_UNION: {
        float da = field_eval_exact(f->a, x, y, z);
        float db = field_eval_exact(f->b, x, y, z);
        return da < db ? da : db;
    }
    case FIELD_INTERSECT: {
        float da = field_eval_exact(f->a, x, y, z);
        float db = field_eval_exact(f->b, x, y, z);
        return da > db ? da : db;
    }
    case FIELD_SUBTRACT: {
        float da = field_eval_exact(f->a, x, y, z);
        float db = -field_eval_exact(f->b, x, y, z);
        return da > db ? da : db;
    }
    case FIELD_SMOOTH_UNION:
        return field_smin(field_eval_exact(f->a, x, y, z),
                          field_eval_exact(f->b, x, y, z), f->p[0]);
    case FIELD_SMOOTH_SUBTRACT:
        return -field_smin(-field_eval_exact(f->a, x, y, z),
                           field_eval_exact(f->b, x, y, z), f->p[0]);
    case FIELD_SMOOTH_INTERSECT:
        return field_smax(field_eval_exact(f->a, x, y, z),
                          field_eval_exact(f->b, x, y, z), f->p[0]);
    case FIELD_OFFSET:
        return field_eval_exact(f->a, x, y, z) - f->p[0];
    case FIELD_REPEAT: {
        float q[3] = {x, y, z};
        for (int axis = 0; axis < 3; axis++) {
            float c = f->p[axis];
            if (c > 0.0f) {
                float m = rt_fmodf(q[axis] + 0.5f * c, c);
                if (m < 0.0f) m += c;
                q[axis] = m - 0.5f * c;
            }
        }
        return field_eval_exact(f->a, q[0], q[1], q[2]);
    }
    case FIELD_TRANSFORM: {
        const float *m = f->inv;
        float qx = m[0] * x + m[4] * y + m[8] * z + m[12];
        float qy = m[1] * x + m[5] * y + m[9] * z + m[13];
        float qz = m[2] * x + m[6] * y + m[10] * z + m[14];
        return field_eval_exact(f->a, qx, qy, qz) * f->p[0];
    }
    case FIELD_TWIST:
    case FIELD_BEND:
    case FIELD_MIRROR: {
        float q[3];
        field_warp_point(f, x, y, z, q);
        return field_eval_exact(f->a, q[0], q[1], q[2]);
    }
    }
    return INFINITY;
}


/* ---- field acceleration metadata (v0.73) ----
 *
 * field_finish computes each node's solid box and lower-bound
 * factor from its children (see the RtField comment for the
 * invariant). The per-kind factors:
 *   primitives      1 (exact SDFs; degenerate parameters such as
 *                   a negative radius get an infinite box, i.e.
 *                   no pruning, rather than a wrong bound)
 *   union           min of children (each child value is at
 *                   least its factor times the distance to its
 *                   own box, which is at least the distance to
 *                   the union box)
 *   intersect       min / sqrt(2) with the intersection box:
 *                   the excess over the intersection box splits
 *                   between the two children by axis, so one
 *                   child accounts for at least half the squared
 *                   excess. Disjoint boxes fall back to the
 *                   union box with factor min (max of the two
 *                   values dominates either child's bound).
 *   subtract        the left child's (max(a, -b) >= a)
 *   smooth union    min of children, box expanded by
 *                   k / (4 * min factor): smin >= min - k/4, and
 *                   the expansion absorbs the k/4 bulge.
 *   smooth subtract the left child's (smax(a, -b) >= a)
 *   smooth intersect the intersect bound (smax(a, b) >=
 *                   max(a, b), and the solid is inside both
 *                   children's solids)
 *   offset r > 0    the child's, box expanded by r / factor
 *   repeat / plane  infinite box (the solid is unbounded)
 *   mandelbulb      box [-2, 2]^3, factor 1/4: outside the box
 *                   |c| > 2, so the orbit escapes immediately
 *                   and the estimate is 0.5 * r * log r with
 *                   r = |c| > 2, which is at least
 *                   0.5 * log 2 * r > r / 4 >= dist(p, box) / 4
 *                   (the origin is in the box, so dist <= r)
 *   twist           child factor: phi preserves radius and
 *                   height, the solid box is the cylinder hull
 *                   of the child box, and dist(phi(p), child
 *                   box) >= dist(p, hull) outside it
 *   mirror          child factor: phi is a fold isometry and
 *                   the solid box covers the child box and its
 *                   reflection, so the same distance argument
 *                   as twist applies
 *   bend            child factor * kappa, kappa < 1 from the
 *                   forward bend's Lipschitz constant (see the
 *                   FIELD_BEND case): the tangential stretch
 *                   |1 - rate * y| is unbounded on the inside
 *                   of the bend, so no factor-1 bound exists
 *   transform       child factor * scale / ||M||_F: the distance
 *                   scale already stored in p[0] is the smallest
 *                   column length, and the Frobenius norm bounds
 *                   the largest singular value, so distances in
 *                   the child domain shrink by at most that ratio.
 * Boxes are padded by a relative epsilon and factors shrunk by
 * (1 - 1e-6) so float rounding in the box arithmetic cannot make
 * a bound exceed the true value and prune a subtree whose exact
 * value would have landed inside the clamp window.
 */

static int field_bbox_empty(const RtField *f) {
    return f->bmn[0] > f->bmx[0] || f->bmn[1] > f->bmx[1]
        || f->bmn[2] > f->bmx[2];
}

static int field_bbox_finite(const RtField *f) {
    for (int axis = 0; axis < 3; axis++)
        if (!isfinite(f->bmn[axis]) || !isfinite(f->bmx[axis]))
            return 0;
    return 1;
}

static int field_bbox_nan(const RtField *f) {
    for (int axis = 0; axis < 3; axis++)
        if (isnan(f->bmn[axis]) || isnan(f->bmx[axis])) return 1;
    return isnan(f->lb_factor);
}

static void field_bbox_infinite(RtField *f) {
    for (int axis = 0; axis < 3; axis++) {
        f->bmn[axis] = -INFINITY;
        f->bmx[axis] = INFINITY;
    }
    f->lb_factor = 0.0f;
}

static void field_bbox_set_empty(RtField *f) {
    for (int axis = 0; axis < 3; axis++) {
        f->bmn[axis] = INFINITY;
        f->bmx[axis] = -INFINITY;
    }
    f->lb_factor = 1.0f;
}

static void field_bbox_set(RtField *f, const float *mn,
                           const float *mx, float factor) {
    float extent = 0.0f;
    for (int axis = 0; axis < 3; axis++) {
        float a = fabsf(mn[axis]), b = fabsf(mx[axis]);
        if (a > extent) extent = a;
        if (b > extent) extent = b;
    }
    float pad = extent * 1e-6f + 1e-7f;
    for (int axis = 0; axis < 3; axis++) {
        f->bmn[axis] = mn[axis] - pad;
        f->bmx[axis] = mx[axis] + pad;
    }
    if (factor > 1.0f) factor = 1.0f;
    if (factor < 0.0f) factor = 0.0f;
    f->lb_factor = factor * 0.999999f;
}

static void field_bbox_copy(RtField *f, const RtField *src) {
    for (int axis = 0; axis < 3; axis++) {
        f->bmn[axis] = src->bmn[axis];
        f->bmx[axis] = src->bmx[axis];
    }
    f->lb_factor = src->lb_factor;
}

/* Range of sin and cos over [lo, hi] (radians, lo <= hi), for
 * the bend solid box. Double arithmetic; the caller pads. */
static void field_sin_cos_range(double lo, double hi,
                                double *slo, double *shi,
                                double *clo, double *chi) {
    const double pi = 3.14159265358979323846;
    if (!(hi - lo < 2.0 * pi)) {
        *slo = *clo = -1.0;
        *shi = *chi = 1.0;
        return;
    }
    *slo = *shi = rt_dsin(lo);
    *clo = *chi = rt_dcos(lo);
    double s = rt_dsin(hi), c = rt_dcos(hi);
    if (s < *slo) *slo = s;
    if (s > *shi) *shi = s;
    if (c < *clo) *clo = c;
    if (c > *chi) *chi = c;
    /* Interior extrema at pi/2 + n*pi (sin) and n*pi (cos). */
    double bases[4] = {0.5 * pi, 1.5 * pi, 0.0, pi};
    for (int i = 0; i < 4; i++) {
        double n = ceil((lo - bases[i]) / (2.0 * pi));
        if (bases[i] + 2.0 * pi * n <= hi) {
            if (i == 0) *shi = 1.0;
            else if (i == 1) *slo = -1.0;
            else if (i == 2) *chi = 1.0;
            else *clo = -1.0;
        }
    }
}

/* m is the forward matrix for FIELD_TRANSFORM, else NULL. */
static void field_finish(RtField *f, const float *m) {
    const RtField *a = f->a, *b = f->b;
    float mn[3], mx[3];
    switch (f->kind) {
    case FIELD_EMPTY:
        field_bbox_set_empty(f);
        return;
    case FIELD_SPHERE: {
        float r = f->p[0];
        if (!(r >= 0.0f) || !isfinite(r)) break;
        for (int axis = 0; axis < 3; axis++) {
            mn[axis] = -r;
            mx[axis] = r;
        }
        field_bbox_set(f, mn, mx, 1.0f);
        return;
    }
    case FIELD_BOX:
        for (int axis = 0; axis < 3; axis++) {
            if (!(f->p[axis] >= 0.0f) || !isfinite(f->p[axis]))
                goto infinite;
            mn[axis] = -f->p[axis];
            mx[axis] = f->p[axis];
        }
        field_bbox_set(f, mn, mx, 1.0f);
        return;
    case FIELD_TORUS: {
        float big = f->p[0], tube = f->p[1];
        if (!(big >= 0.0f) || !(tube >= 0.0f)
            || !isfinite(big + tube))
            break;
        mn[0] = mn[2] = -(big + tube);
        mx[0] = mx[2] = big + tube;
        mn[1] = -tube;
        mx[1] = tube;
        field_bbox_set(f, mn, mx, 1.0f);
        return;
    }
    case FIELD_CAPSULE: {
        float r = f->p[6];
        if (!(r >= 0.0f) || !isfinite(r)) break;
        for (int axis = 0; axis < 3; axis++) {
            float u = f->p[axis], v = f->p[axis + 3];
            if (!isfinite(u) || !isfinite(v)) goto infinite;
            mn[axis] = (u < v ? u : v) - r;
            mx[axis] = (u > v ? u : v) + r;
        }
        field_bbox_set(f, mn, mx, 1.0f);
        return;
    }
    case FIELD_CYLINDER: {
        float r = f->p[0], hh = f->p[1];
        if (!(r >= 0.0f) || !(hh >= 0.0f)
            || !isfinite(r) || !isfinite(hh))
            break;
        mn[0] = mn[2] = -r;
        mx[0] = mx[2] = r;
        mn[1] = -hh;
        mx[1] = hh;
        field_bbox_set(f, mn, mx, 1.0f);
        return;
    }
    case FIELD_PLANE:
        break;
    case FIELD_MANDELBULB:
        /* Parameters are sanitized by the constructor, so the
         * bailout argument in the header comment always holds. */
        for (int axis = 0; axis < 3; axis++) {
            mn[axis] = -2.0f;
            mx[axis] = 2.0f;
        }
        field_bbox_set(f, mn, mx, 0.25f);
        return;
    case FIELD_UNION:
        if (field_bbox_nan(a) || field_bbox_nan(b)) break;
        if (field_bbox_empty(a)) { field_bbox_copy(f, b); return; }
        if (field_bbox_empty(b)) { field_bbox_copy(f, a); return; }
        for (int axis = 0; axis < 3; axis++) {
            mn[axis] = a->bmn[axis] < b->bmn[axis]
                ? a->bmn[axis] : b->bmn[axis];
            mx[axis] = a->bmx[axis] > b->bmx[axis]
                ? a->bmx[axis] : b->bmx[axis];
        }
        field_bbox_set(f, mn, mx,
                       a->lb_factor < b->lb_factor
                           ? a->lb_factor : b->lb_factor);
        return;
    case FIELD_INTERSECT:
        if (field_bbox_nan(a) || field_bbox_nan(b)) break;
        if (field_bbox_empty(a) || field_bbox_empty(b)) {
            field_bbox_set_empty(f);
            return;
        }
        for (int axis = 0; axis < 3; axis++) {
            mn[axis] = a->bmn[axis] > b->bmn[axis]
                ? a->bmn[axis] : b->bmn[axis];
            mx[axis] = a->bmx[axis] < b->bmx[axis]
                ? a->bmx[axis] : b->bmx[axis];
        }
        if (mn[0] <= mx[0] && mn[1] <= mx[1] && mn[2] <= mx[2]) {
            float c = a->lb_factor < b->lb_factor
                ? a->lb_factor : b->lb_factor;
            field_bbox_set(f, mn, mx, c * 0.70710678f);
        } else {
            for (int axis = 0; axis < 3; axis++) {
                mn[axis] = a->bmn[axis] < b->bmn[axis]
                    ? a->bmn[axis] : b->bmn[axis];
                mx[axis] = a->bmx[axis] > b->bmx[axis]
                    ? a->bmx[axis] : b->bmx[axis];
            }
            field_bbox_set(f, mn, mx,
                           a->lb_factor < b->lb_factor
                               ? a->lb_factor : b->lb_factor);
        }
        return;
    case FIELD_SUBTRACT:
        if (field_bbox_nan(a)) break;
        field_bbox_copy(f, a);
        return;
    case FIELD_SMOOTH_UNION: {
        float k = f->p[0];
        if (field_bbox_nan(a) || field_bbox_nan(b)) break;
        if (k <= 0.0f) { /* smin is min: union bound */
            if (field_bbox_empty(a)) { field_bbox_copy(f, b); return; }
            if (field_bbox_empty(b)) { field_bbox_copy(f, a); return; }
            for (int axis = 0; axis < 3; axis++) {
                mn[axis] = a->bmn[axis] < b->bmn[axis]
                    ? a->bmn[axis] : b->bmn[axis];
                mx[axis] = a->bmx[axis] > b->bmx[axis]
                    ? a->bmx[axis] : b->bmx[axis];
            }
            field_bbox_set(f, mn, mx,
                           a->lb_factor < b->lb_factor
                               ? a->lb_factor : b->lb_factor);
            return;
        }
        /* smin(inf, b) is NaN in the exact evaluator; keep the
         * bound useless so pruning never hides that. */
        if (!isfinite(k) || field_bbox_empty(a)
            || field_bbox_empty(b)
            || !field_bbox_finite(a) || !field_bbox_finite(b))
            break;
        float c = a->lb_factor < b->lb_factor
            ? a->lb_factor : b->lb_factor;
        if (!(c > 0.0f)) break;
        float expand = k / (4.0f * c);
        for (int axis = 0; axis < 3; axis++) {
            mn[axis] = (a->bmn[axis] < b->bmn[axis]
                ? a->bmn[axis] : b->bmn[axis]) - expand;
            mx[axis] = (a->bmx[axis] > b->bmx[axis]
                ? a->bmx[axis] : b->bmx[axis]) + expand;
        }
        field_bbox_set(f, mn, mx, c);
        return;
    }
    case FIELD_SMOOTH_SUBTRACT: {
        float k = f->p[0];
        if (field_bbox_nan(a)) break;
        if (k > 0.0f && (field_bbox_empty(a)
                         || field_bbox_empty(b)
                         || !isfinite(k)))
            break; /* exact evaluator yields NaN there */
        field_bbox_copy(f, a);
        return;
    }
    case FIELD_SMOOTH_INTERSECT: {
        float k = f->p[0];
        if (field_bbox_nan(a) || field_bbox_nan(b)) break;
        if (k > 0.0f && (field_bbox_empty(a)
                         || field_bbox_empty(b)
                         || !isfinite(k)))
            break; /* keep the bound useless where the exact
                    * evaluator can yield NaN (empty x empty) */
        if (field_bbox_empty(a) || field_bbox_empty(b)) {
            field_bbox_set_empty(f);
            return;
        }
        for (int axis = 0; axis < 3; axis++) {
            mn[axis] = a->bmn[axis] > b->bmn[axis]
                ? a->bmn[axis] : b->bmn[axis];
            mx[axis] = a->bmx[axis] < b->bmx[axis]
                ? a->bmx[axis] : b->bmx[axis];
        }
        if (mn[0] <= mx[0] && mn[1] <= mx[1] && mn[2] <= mx[2]) {
            float c = a->lb_factor < b->lb_factor
                ? a->lb_factor : b->lb_factor;
            field_bbox_set(f, mn, mx, c * 0.70710678f);
        } else {
            for (int axis = 0; axis < 3; axis++) {
                mn[axis] = a->bmn[axis] < b->bmn[axis]
                    ? a->bmn[axis] : b->bmn[axis];
                mx[axis] = a->bmx[axis] > b->bmx[axis]
                    ? a->bmx[axis] : b->bmx[axis];
            }
            field_bbox_set(f, mn, mx,
                           a->lb_factor < b->lb_factor
                               ? a->lb_factor : b->lb_factor);
        }
        return;
    }
    case FIELD_OFFSET: {
        float r = f->p[0];
        if (field_bbox_nan(a) || !isfinite(r)) break;
        if (field_bbox_empty(a)) { field_bbox_set_empty(f); return; }
        if (r > 0.0f) {
            if (!field_bbox_finite(a) || !(a->lb_factor > 0.0f))
                break;
            float expand = r / a->lb_factor;
            for (int axis = 0; axis < 3; axis++) {
                mn[axis] = a->bmn[axis] - expand;
                mx[axis] = a->bmx[axis] + expand;
            }
            field_bbox_set(f, mn, mx, a->lb_factor);
            return;
        }
        field_bbox_copy(f, a);
        return;
    }
    case FIELD_REPEAT:
        if (field_bbox_nan(a)) break;
        if (field_bbox_empty(a)) { field_bbox_set_empty(f); return; }
        for (int axis = 0; axis < 3; axis++)
            if (!(f->p[axis] <= 0.0f)) goto infinite;
        field_bbox_copy(f, a);
        return;
    case FIELD_TWIST: {
        if (field_bbox_nan(a) || !isfinite(f->p[0])) break;
        if (field_bbox_empty(a)) { field_bbox_set_empty(f); return; }
        if (!field_bbox_finite(a)) break;
        /* phi preserves radius and height, so the solid lies in
         * the cylinder hull of the child box. The factor is the
         * child's: outside the hull, dist(phi(p), child box)
         * >= dist(p, hull), because phi(p) has the same radius
         * and height as p and every child-box point has radius
         * at most R (the xz excess of p over the hull is at most
         * the radial excess r - R). */
        float ex = fabsf(a->bmn[0]) > fabsf(a->bmx[0])
            ? fabsf(a->bmn[0]) : fabsf(a->bmx[0]);
        float ez = fabsf(a->bmn[2]) > fabsf(a->bmx[2])
            ? fabsf(a->bmn[2]) : fabsf(a->bmx[2]);
        float r = sqrtf(ex * ex + ez * ez);
        mn[0] = -r; mx[0] = r;
        mn[1] = a->bmn[1]; mx[1] = a->bmx[1];
        mn[2] = -r; mx[2] = r;
        float bx[3] = {mx[0], mx[1], mx[2]};
        field_bbox_set(f, mn, bx, a->lb_factor);
        return;
    }
    case FIELD_MIRROR: {
        if (field_bbox_nan(a)) break;
        if (field_bbox_empty(a)) { field_bbox_set_empty(f); return; }
        if (!field_bbox_finite(a)) break;
        /* Solid box covers the child box and its reflection.
         * The factor is the child's: phi(p) is p or its
         * reflection, so dist(phi(p), child box) is one of
         * dist(p, child box) / dist(p, reflected box), both at
         * least dist(p, solid box). */
        for (int axis = 0; axis < 3; axis++) {
            mn[axis] = INFINITY;
            mx[axis] = -INFINITY;
        }
        for (int corner = 0; corner < 8; corner++) {
            float q[3];
            for (int axis = 0; axis < 3; axis++)
                q[axis] = (corner & (1 << axis))
                    ? a->bmx[axis] : a->bmn[axis];
            float d = f->p[0] * q[0] + f->p[1] * q[1]
                + f->p[2] * q[2];
            for (int axis = 0; axis < 3; axis++) {
                float refl = q[axis] - 2.0f * d * f->p[axis];
                float lo = q[axis] < refl ? q[axis] : refl;
                float hi = q[axis] > refl ? q[axis] : refl;
                if (lo < mn[axis]) mn[axis] = lo;
                if (hi > mx[axis]) mx[axis] = hi;
            }
        }
        field_bbox_set(f, mn, mx, a->lb_factor);
        return;
    }
    case FIELD_BEND: {
        float k = f->p[0];
        if (field_bbox_nan(a) || !isfinite(k)) break;
        if (field_bbox_empty(a)) { field_bbox_set_empty(f); return; }
        if (k == 0.0f) { field_bbox_copy(f, a); return; }
        if (!field_bbox_finite(a)) break;
        /* Solid box: the forward bend maps (x, y) to
         * ((1 - k y) sin(k x) / k, (1 - (1 - k y) cos(k x)) / k),
         * so with a = 1 - k y ranging over an interval and
         * sin / cos over the angle interval, interval products
         * give a conservative box (z is unchanged).
         *
         * Lower-bound factor kappa < 1: writing q = phi(p) and
         * b for the nearest child-box point to q, dist(p, box)
         * <= |p - F(b)| <= Lip(F on segment q-b) * dist(q,
         * child box), where F is the forward bend with singular
         * values |1 - k y| (tangential), 1, 1. In the flipped
         * coordinates y~ = sign(k) y (bend toward +y~), with
         * kk = |k|: if q.y~ >= y0~ the segment stays at
         * y~ >= y0~ and q.y~ <= 1/kk, so Lip <= max(1,
         * |1 - kk y0~|, |1 - kk y1~|). If q.y~ < y0~ then p is
         * at distance rho > 1/kk - y0~ from the center of
         * curvature, Lip <= max(1, |1 - kk y1~|, kk rho), and
         * dist(q, child box) >= rho - (1/kk - y0~) while
         * dist(p, box) <= rho + dist(center, box); kappa is
         * the better of the two ratio bounds at their crossing.
         * A 0.9 shrink absorbs float rounding in the box and
         * factor arithmetic (field_bbox_set shrinks further). */
        double kd = k;
        double th_lo = kd * a->bmn[0], th_hi = kd * a->bmx[0];
        if (th_lo > th_hi) { double t = th_lo; th_lo = th_hi; th_hi = t; }
        double slo, shi, clo, chi;
        field_sin_cos_range(th_lo, th_hi, &slo, &shi, &clo, &chi);
        double a_lo = 1.0 - kd * a->bmx[1];
        double a_hi = 1.0 - kd * a->bmn[1];
        if (a_lo > a_hi) { double t = a_lo; a_lo = a_hi; a_hi = t; }
        double prod[4] = {a_lo * slo, a_lo * shi,
                          a_hi * slo, a_hi * shi};
        double p_lo = prod[0], p_hi = prod[0];
        for (int i = 1; i < 4; i++) {
            if (prod[i] < p_lo) p_lo = prod[i];
            if (prod[i] > p_hi) p_hi = prod[i];
        }
        double x_lo = p_lo / kd, x_hi = p_hi / kd;
        if (x_lo > x_hi) { double t = x_lo; x_lo = x_hi; x_hi = t; }
        prod[0] = a_lo * clo; prod[1] = a_lo * chi;
        prod[2] = a_hi * clo; prod[3] = a_hi * chi;
        p_lo = p_hi = prod[0];
        for (int i = 1; i < 4; i++) {
            if (prod[i] < p_lo) p_lo = prod[i];
            if (prod[i] > p_hi) p_hi = prod[i];
        }
        double y_lo = (1.0 - p_hi) / kd, y_hi = (1.0 - p_lo) / kd;
        if (y_lo > y_hi) { double t = y_lo; y_lo = y_hi; y_hi = t; }
        mn[0] = (float)x_lo; mx[0] = (float)x_hi;
        mn[1] = (float)y_lo; mx[1] = (float)y_hi;
        mn[2] = a->bmn[2];   mx[2] = a->bmx[2];
        double kk = fabs(kd);
        double sgn = kd > 0.0 ? 1.0 : -1.0;
        double y0t = sgn > 0.0 ? a->bmn[1] : -a->bmx[1];
        double y1t = sgn > 0.0 ? a->bmx[1] : -a->bmn[1];
        double wy0t = sgn > 0.0 ? y_lo : -y_hi;
        double wy1t = sgn > 0.0 ? y_hi : -y_lo;
        /* dist(center (0, 1/kk, 0), solid box) in flipped space */
        double cdx = x_lo > 0.0 ? x_lo : (x_hi < 0.0 ? -x_hi : 0.0);
        double cdy = wy0t > 1.0 / kk ? wy0t - 1.0 / kk
            : (wy1t < 1.0 / kk ? 1.0 / kk - wy1t : 0.0);
        double cdz = mn[2] > 0.0f ? mn[2]
            : (mx[2] < 0.0f ? -mx[2] : 0.0);
        double c2 = sqrt(cdx * cdx + cdy * cdy + cdz * cdz);
        double lip1 = fabs(1.0 - kk * y1t);
        if (lip1 < 1.0) lip1 = 1.0;
        double kappa = 1.0;
        if (y0t <= 1.0 / kk) {
            double lip0 = fabs(1.0 - kk * y0t);
            if (lip0 < lip1) lip0 = lip1;
            kappa = 1.0 / lip0;
        }
        double big_a = 1.0 / kk - y0t;
        double rho = ((kk * big_a + 1.0)
            + sqrt((kk * big_a + 1.0) * (kk * big_a + 1.0)
                   + 4.0 * kk * c2)) / (2.0 * kk);
        double f_bound = 1.0 / (lip1 > kk * rho ? lip1 : kk * rho);
        double g_bound = (rho - big_a) / (rho + c2);
        double kappa_b = f_bound < g_bound ? f_bound : g_bound;
        if (kappa_b < kappa) kappa = kappa_b;
        if (!(kappa > 0.0) || !isfinite(kappa)) kappa = 0.0;
        field_bbox_set(f, mn, mx,
                       (float)(a->lb_factor * kappa * 0.9));
        return;
    }
    case FIELD_TRANSFORM: {
        float scale = f->p[0];
        if (field_bbox_nan(a)) break;
        if (field_bbox_empty(a)) {
            if (scale > 0.0f && isfinite(scale))
                field_bbox_set_empty(f);
            else
                field_bbox_infinite(f);
            return;
        }
        if (!m || !field_bbox_finite(a)
            || !(scale > 0.0f) || !isfinite(scale))
            break;
        double frob2 = 0.0;
        for (int col = 0; col < 3; col++)
            for (int row = 0; row < 3; row++) {
                double v = m[col * 4 + row];
                frob2 += v * v;
            }
        double frob = sqrt(frob2);
        if (!(frob > 0.0) || !isfinite(frob)) break;
        for (int axis = 0; axis < 3; axis++) {
            mn[axis] = INFINITY;
            mx[axis] = -INFINITY;
        }
        for (int corner = 0; corner < 8; corner++) {
            float q[3];
            for (int axis = 0; axis < 3; axis++)
                q[axis] = (corner & (1 << axis))
                    ? a->bmx[axis] : a->bmn[axis];
            for (int row = 0; row < 3; row++) {
                float v = m[row] * q[0] + m[4 + row] * q[1]
                    + m[8 + row] * q[2] + m[12 + row];
                if (!isfinite(v)) goto infinite;
                if (v < mn[row]) mn[row] = v;
                if (v > mx[row]) mx[row] = v;
            }
        }
        field_bbox_set(f, mn, mx,
                       (float)(a->lb_factor * scale / frob));
        return;
    }
    }
infinite:
    field_bbox_infinite(f);
}

/* Lower bound on f(p): -inf inside the solid box (no
 * information), lb_factor * dist(p, box) outside it, +inf for
 * the empty field. */
static float field_lower_bound(const RtField *f,
                               float x, float y, float z) {
    if (field_bbox_empty(f)) return INFINITY;
    float p[3] = {x, y, z};
    float d2 = 0.0f;
    for (int axis = 0; axis < 3; axis++) {
        float d = 0.0f;
        if (p[axis] < f->bmn[axis]) d = f->bmn[axis] - p[axis];
        else if (p[axis] > f->bmx[axis]) d = p[axis] - f->bmx[axis];
        d2 += d * d;
    }
    if (d2 == 0.0f) return -INFINITY;
    return f->lb_factor * sqrtf(d2);
}

RtField *rt_field_empty(void) {
    RtField *f = field_node(FIELD_EMPTY, NULL, NULL);
    field_finish(f, NULL);
    return f;
}

/* collect merge and the + operator: union (min of distances). */
RtField *rt_field_merge(RtField *a, RtField *b) {
    RtField *f = field_node(FIELD_UNION, a, b);
    field_finish(f, NULL);
    return f;
}

RtField *rt_field_sphere(float radius) {
    RtField *f = field_node(FIELD_SPHERE, NULL, NULL);
    f->p[0] = radius;
    field_finish(f, NULL);
    return f;
}

/* size is the full extent, matching geometry_box. */
RtField *rt_field_box(float sx, float sy, float sz) {
    RtField *f = field_node(FIELD_BOX, NULL, NULL);
    f->p[0] = 0.5f * sx;
    f->p[1] = 0.5f * sy;
    f->p[2] = 0.5f * sz;
    field_finish(f, NULL);
    return f;
}

/* Axis Y, matching geometry_torus. */
RtField *rt_field_torus(float path_radius, float tube_radius) {
    RtField *f = field_node(FIELD_TORUS, NULL, NULL);
    f->p[0] = path_radius;
    f->p[1] = tube_radius;
    field_finish(f, NULL);
    return f;
}

RtField *rt_field_capsule(float ax, float ay, float az,
                          float bx, float by, float bz, float radius) {
    RtField *f = field_node(FIELD_CAPSULE, NULL, NULL);
    f->p[0] = ax; f->p[1] = ay; f->p[2] = az;
    f->p[3] = bx; f->p[4] = by; f->p[5] = bz;
    f->p[6] = radius;
    field_finish(f, NULL);
    return f;
}

/* Capped cylinder, axis Y, y in [-height/2, height/2]. */
RtField *rt_field_cylinder(float radius, float height) {
    RtField *f = field_node(FIELD_CYLINDER, NULL, NULL);
    f->p[0] = radius;
    f->p[1] = 0.5f * height;
    field_finish(f, NULL);
    return f;
}

/* Half-space: inside where dot(normal, p) < offset. The normal is
 * normalized here so the value is a true distance; a zero normal
 * falls back to +Y. */
RtField *rt_field_plane(float nx, float ny, float nz, float offset) {
    float len = sqrtf(nx * nx + ny * ny + nz * nz);
    RtField *f = field_node(FIELD_PLANE, NULL, NULL);
    if (len > 0.0f) {
        f->p[0] = nx / len; f->p[1] = ny / len; f->p[2] = nz / len;
    } else {
        f->p[1] = 1.0f;
    }
    f->p[3] = offset;
    field_finish(f, NULL);
    return f;
}

/* Mandelbulb (v1.07): escape-time distance estimate, unit
 * scale (the solid fits in [-2, 2]^3; transform to place and
 * scale it). Power is clamped to [2, 16] and iterations
 * rounded and clamped to [1, 64]; non-finite arguments fall
 * back to the classic power 8 / 12 iterations. Sanitizing here
 * is what makes the solid-box lower bound unconditional. */
RtField *rt_field_mandelbulb(float power, float iterations) {
    RtField *f = field_node(FIELD_MANDELBULB, NULL, NULL);
    if (!isfinite(power)) power = 8.0f;
    if (power < 2.0f) power = 2.0f;
    if (power > 16.0f) power = 16.0f;
    if (!isfinite(iterations)) iterations = 12.0f;
    iterations = floorf(iterations + 0.5f);
    if (iterations < 1.0f) iterations = 1.0f;
    if (iterations > 64.0f) iterations = 64.0f;
    f->p[0] = power;
    f->p[1] = iterations;
    field_finish(f, NULL);
    return f;
}

RtField *rt_field_union(RtField *a, RtField *b) {
    RtField *f = field_node(FIELD_UNION, a, b);
    field_finish(f, NULL);
    return f;
}

RtField *rt_field_intersect(RtField *a, RtField *b) {
    RtField *f = field_node(FIELD_INTERSECT, a, b);
    field_finish(f, NULL);
    return f;
}

RtField *rt_field_subtract(RtField *a, RtField *b) {
    RtField *f = field_node(FIELD_SUBTRACT, a, b);
    field_finish(f, NULL);
    return f;
}

RtField *rt_field_smooth_union(RtField *a, RtField *b, float k) {
    RtField *f = field_node(FIELD_SMOOTH_UNION, a, b);
    f->p[0] = k;
    field_finish(f, NULL);
    return f;
}

RtField *rt_field_smooth_subtract(RtField *a, RtField *b, float k) {
    RtField *f = field_node(FIELD_SMOOTH_SUBTRACT, a, b);
    f->p[0] = k;
    field_finish(f, NULL);
    return f;
}

RtField *rt_field_smooth_intersect(RtField *a, RtField *b, float k) {
    RtField *f = field_node(FIELD_SMOOTH_INTERSECT, a, b);
    f->p[0] = k;
    field_finish(f, NULL);
    return f;
}

/* Grow (r > 0) or shrink the shape by r; also rounds convex edges
 * of a box into a rounded box. */
RtField *rt_field_offset(RtField *a, float r) {
    RtField *f = field_node(FIELD_OFFSET, a, NULL);
    f->p[0] = r;
    field_finish(f, NULL);
    return f;
}

/* Domain repetition: period component <= 0 means no repeat on
 * that axis. Exact only when the shape fits within one cell. */
RtField *rt_field_repeat(RtField *a, float px, float py, float pz) {
    RtField *f = field_node(FIELD_REPEAT, a, NULL);
    f->p[0] = px; f->p[1] = py; f->p[2] = pz;
    field_finish(f, NULL);
    return f;
}

/* Twist about Y: cross-section at height y rotated by
 * mat4_rotation_y(rate * y) relative to the child. */
RtField *rt_field_twist(RtField *a, float rate) {
    RtField *f = field_node(FIELD_TWIST, a, NULL);
    f->p[0] = rate;
    field_finish(f, NULL);
    return f;
}

/* Bend the X axis toward +Y (rate > 0) or -Y (rate < 0),
 * arc-length preserving on the axis; rate == 0 is identity. */
RtField *rt_field_bend(RtField *a, float rate) {
    RtField *f = field_node(FIELD_BEND, a, NULL);
    f->p[0] = rate;
    field_finish(f, NULL);
    return f;
}

/* Mirror fold across the plane through the origin with the
 * given normal (normalized here; a zero normal falls back to
 * +X, the common symmetry plane). The kept half is
 * dot(p, n) >= 0. */
RtField *rt_field_mirror(RtField *a, float nx, float ny, float nz) {
    float len = sqrtf(nx * nx + ny * ny + nz * nz);
    RtField *f = field_node(FIELD_MIRROR, a, NULL);
    if (len > 0.0f) {
        f->p[0] = nx / len; f->p[1] = ny / len; f->p[2] = nz / len;
    } else {
        f->p[0] = 1.0f;
    }
    field_finish(f, NULL);
    return f;
}

/* mat4 * field: the child field is evaluated at the inverse-mapped
 * point. The inverse is computed here (double cofactors); a
 * singular matrix falls back to identity (degenerate transform,
 * documented as undefined authoring). Distance scale is the
 * smallest column length of the upper 3x3 (see header comment). */
RtField *rt_field_transform(const float *m, RtField *a) {
    RtField *f = field_node(FIELD_TRANSFORM, a, NULL);
    /* cofactor expansion (double); m is column-major */
    double mm[4][4], inv[4][4];
    for (int col = 0; col < 4; col++)
        for (int row = 0; row < 4; row++)
            mm[row][col] = m[col * 4 + row];
    double det = 0.0;
    double cof[4][4];
    for (int row = 0; row < 4; row++) {
        for (int col = 0; col < 4; col++) {
            double minor[3][3];
            int mi = 0;
            for (int r = 0; r < 4; r++) {
                if (r == row) continue;
                int mj = 0;
                for (int c = 0; c < 4; c++) {
                    if (c == col) continue;
                    minor[mi][mj++] = mm[r][c];
                }
                mi++;
            }
            double md =
                minor[0][0] * (minor[1][1] * minor[2][2]
                             - minor[1][2] * minor[2][1])
              - minor[0][1] * (minor[1][0] * minor[2][2]
                             - minor[1][2] * minor[2][0])
              + minor[0][2] * (minor[1][0] * minor[2][1]
                             - minor[1][1] * minor[2][0]);
            cof[row][col] = ((row + col) % 2 ? -md : md);
        }
    }
    for (int col = 0; col < 4; col++) det += mm[0][col] * cof[0][col];
    if (det == 0.0) {
        f->inv[0] = f->inv[5] = f->inv[10] = f->inv[15] = 1.0f;
        f->p[0] = 1.0f;
        /* evaluation falls back to the identity mapping, which
         * the forward matrix does not describe: no bound */
        field_finish(f, NULL);
        return f;
    }
    for (int row = 0; row < 4; row++)
        for (int col = 0; col < 4; col++)
            inv[row][col] = cof[col][row] / det;
    for (int col = 0; col < 4; col++)
        for (int row = 0; row < 4; row++)
            f->inv[col * 4 + row] = (float)inv[row][col];
    float scale = INFINITY;
    for (int col = 0; col < 3; col++) {
        float len = sqrtf(m[col * 4] * m[col * 4]
                        + m[col * 4 + 1] * m[col * 4 + 1]
                        + m[col * 4 + 2] * m[col * 4 + 2]);
        if (len < scale) scale = len;
    }
    f->p[0] = scale;
    field_finish(f, m);
    return f;
}

/* ---- accelerated evaluation: clamp-window propagation (v0.73) ----
 *
 * field_eval_clip(f, p, lo, hi) returns clamp(f(p), lo, hi) --
 * exactly the unpruned value whenever it lands inside the
 * window, the window edge when it provably lands outside. Each
 * operator propagates a window to its children that is wide
 * enough to reconstruct the clamped result:
 *   union      min(clamp(a), clamp(b)) with b's hi tightened to
 *              a's result once known (the running minimum)
 *   intersect  max(clamp(a), clamp(b)), lo tightened likewise
 *   subtract   max(clamp(a), -clamp(b, -hi, -a))
 *   smooth     children get hi + k (union) / lo - k (subtract
 *              and intersect): smin can undershoot min by k/4
 *              and only reaches the smaller input once the other
 *              exceeds it by k, so a child capped at hi + k
 *              cannot change the clamped result (likewise smax
 *              at lo - k)
 *   offset / transform / repeat: window shifted / scaled / kept
 * A subtree is pruned when its lower bound (solid box + factor,
 * see field_finish) reaches hi: its value is then >= hi and the
 * clamped result is hi regardless of the exact value. This is
 * what makes subtract-of-union cheap: at a point inside the
 * remaining solid with value a < 0, the tunnel union is evaluated
 * with hi = -a, and every tunnel whose box is farther than that
 * is skipped without evaluating its transform and box.
 *
 * Large unions additionally get a BVH over their flattened
 * leaves (collect builds left-deep union chains; the Menger
 * sponge's third generation is a 1200-leaf union). The BVH is
 * built lazily on the fourth evaluation of the union node --
 * a field evaluated once should not pay for sorting -- cached
 * on the node, and freed at the frame boundary (frame_malloc).
 * Traversal prunes by the same lower bound and tightens hi with
 * each leaf result, so the returned clamp is identical to the
 * binary-tree walk; only the visit order differs.
 */

/* Clamp-window result: v is clamp(f(p), lo, hi); capped is -1
 * when f(p) <= lo, +1 when f(p) >= hi, 0 when v is the exact
 * value inside the window. Parents decide dominance cases from
 * the flag, never from sentinel arithmetic. */
typedef struct {
    float v;
    int capped;
} FieldClip;

static FieldClip field_eval_clip(const RtField *f, float x, float y,
                                 float z, float lo, float hi);

typedef struct {
    float mn[3], mx[3];
    float c;          /* min lower-bound factor of the subtree */
    int left, right;  /* child node indices, -1 for a leaf range */
    int start, count; /* leaf range when left < 0 */
} FieldBvhNode;

typedef struct {
    FieldBvhNode *nodes;
    int node_count;
    RtField **leaves;
    int leaf_count;
} FieldAccel;

#define FIELD_BVH_MIN_LEAVES 24
#define FIELD_BVH_LEAF_SIZE 8
#define FIELD_BVH_BUILD_AFTER 4

static int field_bvh_axis;

static int field_bvh_cmp(const void *pa, const void *pb) {
    const RtField *a = *(RtField *const *)pa;
    const RtField *b = *(RtField *const *)pb;
    float ca = 0.5f * (a->bmn[field_bvh_axis]
                       + a->bmx[field_bvh_axis]);
    float cb = 0.5f * (b->bmn[field_bvh_axis]
                       + b->bmx[field_bvh_axis]);
    if (ca != cb) return ca < cb ? -1 : 1;
    for (int axis = 0; axis < 3; axis++) {
        if (a->bmn[axis] != b->bmn[axis])
            return a->bmn[axis] < b->bmn[axis] ? -1 : 1;
        if (a->bmx[axis] != b->bmx[axis])
            return a->bmx[axis] < b->bmx[axis] ? -1 : 1;
    }
    return 0;
}

static int field_bvh_build(FieldAccel *acc, int start, int end) {
    int idx = acc->node_count++;
    float mn[3], mx[3], cmn[3], cmx[3];
    float c = INFINITY;
    for (int axis = 0; axis < 3; axis++) {
        mn[axis] = cmn[axis] = INFINITY;
        mx[axis] = cmx[axis] = -INFINITY;
    }
    for (int i = start; i < end; i++) {
        const RtField *leaf = acc->leaves[i];
        if (leaf->lb_factor < c) c = leaf->lb_factor;
        for (int axis = 0; axis < 3; axis++) {
            if (leaf->bmn[axis] < mn[axis]) mn[axis] = leaf->bmn[axis];
            if (leaf->bmx[axis] > mx[axis]) mx[axis] = leaf->bmx[axis];
            float centroid = 0.5f * (leaf->bmn[axis]
                                     + leaf->bmx[axis]);
            if (centroid < cmn[axis]) cmn[axis] = centroid;
            if (centroid > cmx[axis]) cmx[axis] = centroid;
        }
    }
    int axis = 0;
    for (int i = 1; i < 3; i++)
        if (cmx[i] - cmn[i] > cmx[axis] - cmn[axis]) axis = i;
    if (end - start <= FIELD_BVH_LEAF_SIZE
        || !(cmx[axis] > cmn[axis])) {
        FieldBvhNode *node = &acc->nodes[idx];
        for (int i = 0; i < 3; i++) {
            node->mn[i] = mn[i];
            node->mx[i] = mx[i];
        }
        node->c = c;
        node->left = node->right = -1;
        node->start = start;
        node->count = end - start;
        return idx;
    }
    field_bvh_axis = axis;
    qsort(acc->leaves + start, (size_t)(end - start),
          sizeof(RtField *), field_bvh_cmp);
    int mid = start + (end - start) / 2;
    int left = field_bvh_build(acc, start, mid);
    int right = field_bvh_build(acc, mid, end);
    FieldBvhNode *node = &acc->nodes[idx];
    for (int i = 0; i < 3; i++) {
        node->mn[i] = mn[i];
        node->mx[i] = mx[i];
    }
    node->c = c;
    node->left = left;
    node->right = right;
    node->start = start;
    node->count = 0;
    return idx;
}

/* Flatten a union subtree into leaves and build its BVH.
 * Returns 1 on success. Empty leaves (value +inf, the union
 * identity) are dropped; a leaf without a finite solid box
 * makes the whole union ineligible. Descendant union nodes are
 * marked unavailable so a chain does not build a BVH per link. */
static int field_accel_build(RtField *root) {
    int cap = 64, count = 0, stack_cap = 64, stack_count = 0;
    RtField **leaves = malloc(sizeof(RtField *) * (size_t)cap);
    RtField **stack = malloc(sizeof(RtField *) * (size_t)stack_cap);
    stack[stack_count++] = root;
    int ok = 1;
    while (stack_count > 0) {
        RtField *f = stack[--stack_count];
        if (f->kind == FIELD_UNION) {
            if (f != root) f->accel_state = 2;
            if (stack_count + 2 > stack_cap) {
                stack_cap *= 2;
                stack = realloc(stack,
                                sizeof(RtField *) * (size_t)stack_cap);
            }
            stack[stack_count++] = f->a;
            stack[stack_count++] = f->b;
            continue;
        }
        if (field_bbox_empty(f)) continue;
        if (!field_bbox_finite(f)) { ok = 0; break; }
        if (count == cap) {
            cap *= 2;
            leaves = realloc(leaves,
                             sizeof(RtField *) * (size_t)cap);
        }
        leaves[count++] = f;
    }
    free(stack);
    if (!ok || count < FIELD_BVH_MIN_LEAVES) {
        free(leaves);
        root->accel_state = 2;
        return 0;
    }
    FieldAccel *acc = frame_malloc(sizeof(FieldAccel));
    acc->leaves = frame_malloc(sizeof(RtField *) * (size_t)count);
    memcpy(acc->leaves, leaves, sizeof(RtField *) * (size_t)count);
    free(leaves);
    acc->leaf_count = count;
    acc->nodes = frame_malloc(sizeof(FieldBvhNode)
                              * (size_t)(2 * count));
    acc->node_count = 0;
    field_bvh_build(acc, 0, count);
    root->accel = acc;
    root->accel_state = 1;
    return 1;
}

static float field_bvh_lower_bound(const FieldBvhNode *node,
                                   float x, float y, float z) {
    float p[3] = {x, y, z};
    float d2 = 0.0f;
    for (int axis = 0; axis < 3; axis++) {
        float d = 0.0f;
        if (p[axis] < node->mn[axis]) d = node->mn[axis] - p[axis];
        else if (p[axis] > node->mx[axis])
            d = p[axis] - node->mx[axis];
        d2 += d * d;
    }
    if (d2 == 0.0f) return -INFINITY;
    return node->c * sqrtf(d2);
}

static FieldClip field_union_bvh_eval(FieldAccel *acc, float x,
                                      float y, float z,
                                      float lo, float hi) {
    /* Median splits keep the depth logarithmic; 128 slots cover
     * any leaf count that fits in memory. */
    int stack[128];
    int sp = 0;
    float best = hi;
    stack[sp++] = 0;
    while (sp > 0) {
        const FieldBvhNode *node = &acc->nodes[stack[--sp]];
        if (field_bvh_lower_bound(node, x, y, z) >= best) continue;
        if (node->left < 0) {
            for (int i = node->start;
                 i < node->start + node->count; i++) {
                FieldClip r = field_eval_clip(acc->leaves[i],
                                              x, y, z, lo, best);
                if (r.capped < 0) return r;
                if (r.capped == 0 && r.v < best) best = r.v;
            }
        } else {
            /* Visit the nearer child first so best tightens early. */
            float lb_left = field_bvh_lower_bound(
                &acc->nodes[node->left], x, y, z);
            float lb_right = field_bvh_lower_bound(
                &acc->nodes[node->right], x, y, z);
            if (lb_left < lb_right) {
                if (lb_right < best) stack[sp++] = node->right;
                if (lb_left < best) stack[sp++] = node->left;
            } else {
                if (lb_left < best) stack[sp++] = node->left;
                if (lb_right < best) stack[sp++] = node->right;
            }
        }
    }
    if (best < hi) return (FieldClip){best, 0};
    return (FieldClip){hi, 1};
}

static FieldClip field_clip_exact(float v, float lo, float hi) {
    if (v <= lo) return (FieldClip){lo, -1};
    if (v >= hi) return (FieldClip){hi, 1};
    return (FieldClip){v, 0};
}

static FieldClip field_eval_clip(const RtField *f, float x, float y,
                                 float z, float lo, float hi) {
    if (hi != INFINITY && field_lower_bound(f, x, y, z) >= hi)
        return (FieldClip){hi, 1};
    switch (f->kind) {
    case FIELD_EMPTY:
    case FIELD_SPHERE:
    case FIELD_BOX:
    case FIELD_TORUS:
    case FIELD_CAPSULE:
    case FIELD_CYLINDER:
    case FIELD_PLANE:
    case FIELD_MANDELBULB:
        return field_clip_exact(field_eval_exact(f, x, y, z),
                                lo, hi);
    case FIELD_UNION: {
        RtField *mut = (RtField *)f;
        if (mut->accel_state == 0
            && ++mut->accel_evals >= FIELD_BVH_BUILD_AFTER)
            field_accel_build(mut);
        if (mut->accel_state == 1)
            return field_union_bvh_eval((FieldAccel *)mut->accel,
                                        x, y, z, lo, hi);
        FieldClip ra = field_eval_clip(f->a, x, y, z, lo, hi);
        if (ra.capped < 0) return ra;
        FieldClip rb = field_eval_clip(f->b, x, y, z, lo, ra.v);
        if (rb.capped > 0) return ra;
        return rb;
    }
    case FIELD_INTERSECT: {
        FieldClip ra = field_eval_clip(f->a, x, y, z, lo, hi);
        if (ra.capped > 0) return ra;
        FieldClip rb = field_eval_clip(f->b, x, y, z, ra.v, hi);
        if (rb.capped < 0) return ra;
        return rb;
    }
    case FIELD_SUBTRACT: {
        FieldClip ra = field_eval_clip(f->a, x, y, z, lo, hi);
        if (ra.capped > 0) return ra;
        FieldClip rb = field_eval_clip(f->b, x, y, z, -hi, -ra.v);
        if (rb.capped < 0) return (FieldClip){hi, 1};
        if (rb.capped > 0) return ra;
        float nb = -rb.v;
        if (ra.capped < 0) return (FieldClip){nb, 0};
        return (FieldClip){ra.v > nb ? ra.v : nb, 0};
    }
    case FIELD_SMOOTH_UNION: {
        float k = f->p[0];
        if (!(k > 0.0f)) { /* smin is min (or NaN k: exact) */
            if (isnan(k))
                return field_clip_exact(
                    field_eval_exact(f, x, y, z), lo, hi);
            FieldClip ra = field_eval_clip(f->a, x, y, z, lo, hi);
            if (ra.capped < 0) return ra;
            FieldClip rb = field_eval_clip(f->b, x, y, z, lo, ra.v);
            if (rb.capped > 0) return ra;
            return rb;
        }
        FieldClip ra = field_eval_clip(f->a, x, y, z, lo, hi + k);
        if (ra.capped < 0) return (FieldClip){lo, -1};
        float bhi = hi + k < ra.v + k ? hi + k : ra.v + k;
        FieldClip rb = field_eval_clip(f->b, x, y, z, lo, bhi);
        if (rb.capped < 0) return (FieldClip){lo, -1};
        /* Dominance shortcuts: when one input exceeds the other
         * by k, smin is the smaller input exactly (field_smin
         * returns it directly), so a capped losing subtree --
         * whose exact value is unknown -- cannot perturb the
         * result. The capped flags, not the sentinel values,
         * decide these cases; sentinel arithmetic would round
         * differently from the exact evaluator by an ulp. */
        if (rb.capped > 0 && bhi <= ra.v + k && ra.capped == 0)
            return field_clip_exact(ra.v, lo, hi);
        if (ra.capped > 0) /* a >= hi + k */
            return rb.capped > 0 || rb.v > hi
                ? (FieldClip){hi, 1} : rb;
        if (rb.capped > 0) /* b >= hi + k, a exact */
            return ra.v > hi ? (FieldClip){hi, 1}
                             : (FieldClip){ra.v, 0};
        if (rb.v >= ra.v + k) return field_clip_exact(ra.v, lo, hi);
        if (ra.v >= rb.v + k) return field_clip_exact(rb.v, lo, hi);
        return field_clip_exact(field_smin(ra.v, rb.v, k), lo, hi);
    }
    case FIELD_SMOOTH_SUBTRACT: {
        float k = f->p[0];
        if (!(k > 0.0f)) {
            if (isnan(k))
                return field_clip_exact(
                    field_eval_exact(f, x, y, z), lo, hi);
            FieldClip ra = field_eval_clip(f->a, x, y, z, lo, hi);
            if (ra.capped > 0) return ra;
            FieldClip rb = field_eval_clip(f->b, x, y, z,
                                           -hi, -ra.v);
            if (rb.capped < 0) return (FieldClip){hi, 1};
            if (rb.capped > 0) return ra;
            float nb = -rb.v;
            if (ra.capped < 0) return (FieldClip){nb, 0};
            return (FieldClip){ra.v > nb ? ra.v : nb, 0};
        }
        FieldClip ra = field_eval_clip(f->a, x, y, z, lo - k, hi);
        if (ra.capped > 0) return (FieldClip){hi, 1};
        FieldClip rb = field_eval_clip(f->b, x, y, z,
                                       -hi, -ra.v + k);
        if (rb.capped < 0) return (FieldClip){hi, 1};
        if (rb.capped > 0) /* b >= -a + k: result is a */
            return field_clip_exact(ra.v, lo, hi);
        if (-rb.v >= ra.v + k && ra.capped == 0)
            return field_clip_exact(-rb.v, lo, hi);
        if (ra.capped < 0) /* a <= lo - k, b exact */
            return rb.v >= -lo ? (FieldClip){lo, -1}
                               : (FieldClip){-rb.v, 0};
        return field_clip_exact(-field_smin(-ra.v, rb.v, k),
                                lo, hi);
    }
    case FIELD_SMOOTH_INTERSECT: {
        /* Dual of FIELD_SMOOTH_UNION: smax(a, b) = -smin(-a, -b),
         * so the window mirrors (lo - k on the children, capped
         * flags flip). Dominance shortcuts mirror too: a child
         * capped below lo - k cannot perturb a result that the
         * other child already decides, because smax overshoots
         * max by k(1 - |a-b|/k)^2/4, which vanishes as the gap
         * approaches k. */
        float k = f->p[0];
        if (!(k > 0.0f)) { /* smax is max (or NaN k: exact) */
            if (isnan(k))
                return field_clip_exact(
                    field_eval_exact(f, x, y, z), lo, hi);
            FieldClip ra = field_eval_clip(f->a, x, y, z, lo, hi);
            if (ra.capped > 0) return ra;
            FieldClip rb = field_eval_clip(f->b, x, y, z, ra.v, hi);
            if (rb.capped < 0) return ra;
            return rb;
        }
        FieldClip ra = field_eval_clip(f->a, x, y, z, lo - k, hi);
        if (ra.capped > 0) return (FieldClip){hi, 1};
        float blo = lo - k > ra.v - k ? lo - k : ra.v - k;
        FieldClip rb = field_eval_clip(f->b, x, y, z, blo, hi);
        if (rb.capped > 0) return (FieldClip){hi, 1};
        if (rb.capped < 0 && ra.capped == 0)
            return field_clip_exact(ra.v, lo, hi);
        if (ra.capped < 0) /* a <= lo - k */
            return rb.capped < 0 || rb.v < lo
                ? (FieldClip){lo, -1} : rb;
        if (rb.capped < 0) /* b <= lo - k, a exact */
            return ra.v < lo ? (FieldClip){lo, -1}
                             : (FieldClip){ra.v, 0};
        if (rb.v <= ra.v - k) return field_clip_exact(ra.v, lo, hi);
        if (ra.v <= rb.v - k) return field_clip_exact(rb.v, lo, hi);
        return field_clip_exact(field_smax(ra.v, rb.v, k), lo, hi);
    }
    case FIELD_OFFSET: {
        float r = f->p[0];
        if (!isfinite(r))
            return field_clip_exact(field_eval_exact(f, x, y, z),
                                    lo, hi);
        FieldClip rc = field_eval_clip(f->a, x, y, z,
                                       lo + r, hi + r);
        if (rc.capped != 0)
            return (FieldClip){rc.capped < 0 ? lo : hi, rc.capped};
        return field_clip_exact(rc.v - r, lo, hi);
    }
    case FIELD_REPEAT: {
        float q[3] = {x, y, z};
        for (int axis = 0; axis < 3; axis++) {
            float c = f->p[axis];
            if (isnan(c))
                return field_clip_exact(
                    field_eval_exact(f, x, y, z), lo, hi);
            if (c > 0.0f) {
                float m = rt_fmodf(q[axis] + 0.5f * c, c);
                if (m < 0.0f) m += c;
                q[axis] = m - 0.5f * c;
            }
        }
        return field_eval_clip(f->a, q[0], q[1], q[2], lo, hi);
    }
    case FIELD_TWIST:
    case FIELD_BEND:
    case FIELD_MIRROR: {
        /* Value is the child value at the warped point,
         * unscaled, so the window passes through unchanged
         * (like repeat). Pruning at this node uses the solid
         * box / lower-bound factor from field_finish. */
        float q[3];
        field_warp_point(f, x, y, z, q);
        return field_eval_clip(f->a, q[0], q[1], q[2], lo, hi);
    }
    case FIELD_TRANSFORM: {
        float scale = f->p[0];
        if (!(scale > 0.0f) || !isfinite(scale))
            return field_clip_exact(field_eval_exact(f, x, y, z),
                                    lo, hi);
        const float *m = f->inv;
        float qx = m[0] * x + m[4] * y + m[8] * z + m[12];
        float qy = m[1] * x + m[5] * y + m[9] * z + m[13];
        float qz = m[2] * x + m[6] * y + m[10] * z + m[14];
        FieldClip rc = field_eval_clip(f->a, qx, qy, qz,
                                       lo / scale, hi / scale);
        if (rc.capped != 0)
            return (FieldClip){rc.capped < 0 ? lo : hi, rc.capped};
        return field_clip_exact(rc.v * scale, lo, hi);
    }
    }
    return field_clip_exact(field_eval_exact(f, x, y, z), lo, hi);
}

/* Exact evaluation entry point: the clamp window is the whole
 * line, so pruning only fires where a subtree provably cannot
 * affect the result. Non-finite points take the unpruned walk
 * (bounds are meaningless there and NaN propagation is whatever
 * the exact evaluator does). */
static float field_eval(const RtField *f, float x, float y,
                        float z) {
    /* DCC_FIELD_NO_ACCEL=1 forces the unpruned walk; the
     * acceleration test compares the two byte for byte. */
    static int no_accel = -1;
    if (no_accel < 0) {
        const char *env = getenv("DCC_FIELD_NO_ACCEL");
        no_accel = env && env[0] && strcmp(env, "0") != 0;
    }
    /* Small trees take the unpruned walk: clamp propagation and
     * bound checks cost ~10% there and prune almost nothing
     * (measured on examples/field.scene). The accelerated path
     * is for large unions and large trees, where it wins by
     * orders of magnitude. */
    if (no_accel || !isfinite(x) || !isfinite(y) || !isfinite(z)
        || (f->max_union_leaves < FIELD_BVH_MIN_LEAVES
            && f->node_count <= 96))
        return field_eval_exact(f, x, y, z);
    return field_eval_clip(f, x, y, z, -INFINITY, INFINITY).v;
}

float rt_field_eval(RtField *f, float x, float y, float z) {
    return field_eval(f, x, y, z);
}

/* ---- analytic gradient (v1.05): field_gradient query ----
 *
 * The gradient of the expression tree, differentiated node by
 * node -- no finite-difference eps to choose, so the result is
 * the exact gradient wherever the field is smooth, at any scene
 * scale. (The splat sampler keeps its central differences: it
 * needs a normal smoothed over a grid cell, not the pointwise
 * gradient.) The raw gradient is returned, not normalized: for
 * an exact SDF its length is 1 almost everywhere, and where it
 * is not -- inside a smooth blend, under non-uniform transform
 * scale -- the length itself is information (how much the
 * distance value is compressed). Authors who want the surface
 * normal write normalize(field_gradient(f, p)).
 *
 * At kinks (CSG seams, box edges, medial axis) the gradient is
 * a deterministic subgradient: hard CSG picks the winning
 * child's gradient (ties go to the left child), primitives pick
 * the dominant axis (ties x, then y, then z), and points where
 * no direction is distinguished (sphere center, torus ring
 * center, the empty field) return the zero vector. Smooth
 * blends mix the child gradients with the same weight h the
 * value blend uses, so the gradient is continuous across the
 * blend region and matches the winning child exactly in the
 * dominance region.
 *
 * Cost is a tree walk. Union / subtract / smooth-union /
 * smooth-subtract prune the losing subtree when its solid-box
 * lower bound proves it cannot win (the same bound accelerated
 * evaluation uses; the winner and gradient are unchanged, so
 * the result is identical with DCC_FIELD_NO_ACCEL set).
 * Intersect and smooth intersect evaluate both children: there
 * is no upper-bound metadata to prove a child cannot be the
 * maximum, the same gap that leaves intersect unpruned in
 * clamp-window evaluation.
 */

typedef struct {
    float v;
    float g[3];
} FieldGrad;

static FieldGrad field_grad_make(float v, float gx, float gy,
                                 float gz) {
    FieldGrad r;
    r.v = v;
    r.g[0] = gx; r.g[1] = gy; r.g[2] = gz;
    return r;
}

static FieldGrad field_eval_grad(const RtField *f, float x, float y,
                                 float z) {
    switch (f->kind) {
    case FIELD_EMPTY:
        return field_grad_make(INFINITY, 0.0f, 0.0f, 0.0f);
    case FIELD_SPHERE: {
        float d = sqrtf(x * x + y * y + z * z);
        if (!(d > 0.0f))
            return field_grad_make(d - f->p[0], 0.0f, 0.0f, 0.0f);
        return field_grad_make(d - f->p[0],
                               x / d, y / d, z / d);
    }
    case FIELD_BOX: {
        float p[3] = {x, y, z};
        float q[3], o[3];
        for (int axis = 0; axis < 3; axis++) {
            q[axis] = fabsf(p[axis]) - f->p[axis];
            o[axis] = q[axis] > 0.0f ? q[axis] : 0.0f;
        }
        float od = sqrtf(o[0] * o[0] + o[1] * o[1] + o[2] * o[2]);
        float m = q[0] > q[1] ? q[0] : q[1];
        m = m > q[2] ? m : q[2];
        float v = od + (m < 0.0f ? m : 0.0f);
        if (od > 0.0f) {
            float g[3];
            for (int axis = 0; axis < 3; axis++)
                g[axis] = (p[axis] < 0.0f ? -o[axis] : o[axis]) / od;
            return field_grad_make(v, g[0], g[1], g[2]);
        }
        int axis = 0;
        for (int i = 1; i < 3; i++)
            if (q[i] > q[axis]) axis = i;
        float g[3] = {0.0f, 0.0f, 0.0f};
        g[axis] = p[axis] < 0.0f ? -1.0f : 1.0f;
        return field_grad_make(v, g[0], g[1], g[2]);
    }
    case FIELD_TORUS: {
        float s = sqrtf(x * x + z * z);
        float qx = s - f->p[0];
        float d = sqrtf(qx * qx + y * y);
        if (!(d > 0.0f))
            return field_grad_make(d - f->p[1], 0.0f, 0.0f, 0.0f);
        float radial = qx / d;
        float gx = s > 0.0f ? radial * x / s : 0.0f;
        float gz = s > 0.0f ? radial * z / s : 0.0f;
        return field_grad_make(d - f->p[1], gx, y / d, gz);
    }
    case FIELD_CAPSULE: {
        float pax = x - f->p[0], pay = y - f->p[1], paz = z - f->p[2];
        float bax = f->p[3] - f->p[0], bay = f->p[4] - f->p[1];
        float baz = f->p[5] - f->p[2];
        float bb = bax * bax + bay * bay + baz * baz;
        float h = bb > 0.0f
            ? (pax * bax + pay * bay + paz * baz) / bb : 0.0f;
        h = h < 0.0f ? 0.0f : (h > 1.0f ? 1.0f : h);
        float dx = pax - bax * h, dy = pay - bay * h,
              dz = paz - baz * h;
        float d = sqrtf(dx * dx + dy * dy + dz * dz);
        if (!(d > 0.0f))
            return field_grad_make(d - f->p[6], 0.0f, 0.0f, 0.0f);
        return field_grad_make(d - f->p[6],
                               dx / d, dy / d, dz / d);
    }
    case FIELD_CYLINDER: {
        float s = sqrtf(x * x + z * z);
        float dx = s - f->p[0];
        float dy = fabsf(y) - f->p[1];
        float ox = dx > 0.0f ? dx : 0.0f;
        float oy = dy > 0.0f ? dy : 0.0f;
        float od = sqrtf(ox * ox + oy * oy);
        float m = dx > dy ? dx : dy;
        float v = od + (m < 0.0f ? m : 0.0f);
        if (od > 0.0f) {
            float radial = ox / od;
            float gx = s > 0.0f ? radial * x / s : 0.0f;
            float gz = s > 0.0f ? radial * z / s : 0.0f;
            float gy = (y < 0.0f ? -oy : oy) / od;
            return field_grad_make(v, gx, gy, gz);
        }
        if (dx >= dy) {
            if (!(s > 0.0f))
                return field_grad_make(v, 1.0f, 0.0f, 0.0f);
            return field_grad_make(v, x / s, 0.0f, z / s);
        }
        return field_grad_make(v, 0.0f,
                               y < 0.0f ? -1.0f : 1.0f, 0.0f);
    }
    case FIELD_PLANE:
        return field_grad_make(
            f->p[0] * x + f->p[1] * y + f->p[2] * z - f->p[3],
            f->p[0], f->p[1], f->p[2]);
    case FIELD_MANDELBULB: {
        /* Derivative of the distance estimate by automatic
         * differentiation through the escape iteration (see
         * field_mandelbulb_eval). */
        double g[3];
        float v = field_mandelbulb_eval(f, x, y, z, g);
        return field_grad_make(v, (float)g[0], (float)g[1],
                               (float)g[2]);
    }
    case FIELD_UNION: {
        FieldGrad ra = field_eval_grad(f->a, x, y, z);
        if (field_lower_bound(f->b, x, y, z) >= ra.v) return ra;
        FieldGrad rb = field_eval_grad(f->b, x, y, z);
        return rb.v < ra.v ? rb : ra;
    }
    case FIELD_INTERSECT: {
        FieldGrad ra = field_eval_grad(f->a, x, y, z);
        FieldGrad rb = field_eval_grad(f->b, x, y, z);
        return rb.v > ra.v ? rb : ra;
    }
    case FIELD_SUBTRACT: {
        FieldGrad ra = field_eval_grad(f->a, x, y, z);
        if (field_lower_bound(f->b, x, y, z) >= -ra.v) return ra;
        FieldGrad rb = field_eval_grad(f->b, x, y, z);
        if (-rb.v > ra.v)
            return field_grad_make(-rb.v,
                                   -rb.g[0], -rb.g[1], -rb.g[2]);
        return ra;
    }
    case FIELD_SMOOTH_UNION: {
        float k = f->p[0];
        if (!(k > 0.0f)) {
            if (isnan(k))
                return field_grad_make(
                    field_eval_exact(f, x, y, z), 0.0f, 0.0f, 0.0f);
            FieldGrad ra = field_eval_grad(f->a, x, y, z);
            if (field_lower_bound(f->b, x, y, z) >= ra.v) return ra;
            FieldGrad rb = field_eval_grad(f->b, x, y, z);
            return rb.v < ra.v ? rb : ra;
        }
        FieldGrad ra = field_eval_grad(f->a, x, y, z);
        if (field_lower_bound(f->b, x, y, z) >= ra.v + k)
            return ra;
        FieldGrad rb = field_eval_grad(f->b, x, y, z);
        if (rb.v >= ra.v + k) return ra;
        if (ra.v >= rb.v + k) return rb;
        float h = 0.5f + 0.5f * (rb.v - ra.v) / k;
        return field_grad_make(
            field_smin(ra.v, rb.v, k),
            h * ra.g[0] + (1.0f - h) * rb.g[0],
            h * ra.g[1] + (1.0f - h) * rb.g[1],
            h * ra.g[2] + (1.0f - h) * rb.g[2]);
    }
    case FIELD_SMOOTH_SUBTRACT: {
        float k = f->p[0];
        if (!(k > 0.0f)) {
            if (isnan(k))
                return field_grad_make(
                    field_eval_exact(f, x, y, z), 0.0f, 0.0f, 0.0f);
            FieldGrad ra = field_eval_grad(f->a, x, y, z);
            if (field_lower_bound(f->b, x, y, z) >= -ra.v) return ra;
            FieldGrad rb = field_eval_grad(f->b, x, y, z);
            if (-rb.v > ra.v)
                return field_grad_make(-rb.v,
                                       -rb.g[0], -rb.g[1], -rb.g[2]);
            return ra;
        }
        FieldGrad ra = field_eval_grad(f->a, x, y, z);
        if (field_lower_bound(f->b, x, y, z) >= k - ra.v)
            return ra;
        FieldGrad rb = field_eval_grad(f->b, x, y, z);
        if (ra.v + rb.v >= k) return ra;
        if (ra.v + rb.v <= -k)
            return field_grad_make(-rb.v,
                                   -rb.g[0], -rb.g[1], -rb.g[2]);
        float h = 0.5f + 0.5f * (rb.v + ra.v) / k;
        return field_grad_make(
            -field_smin(-ra.v, rb.v, k),
            h * ra.g[0] - (1.0f - h) * rb.g[0],
            h * ra.g[1] - (1.0f - h) * rb.g[1],
            h * ra.g[2] - (1.0f - h) * rb.g[2]);
    }
    case FIELD_SMOOTH_INTERSECT: {
        float k = f->p[0];
        if (!(k > 0.0f)) {
            if (isnan(k))
                return field_grad_make(
                    field_eval_exact(f, x, y, z), 0.0f, 0.0f, 0.0f);
            FieldGrad ra = field_eval_grad(f->a, x, y, z);
            FieldGrad rb = field_eval_grad(f->b, x, y, z);
            return rb.v > ra.v ? rb : ra;
        }
        FieldGrad ra = field_eval_grad(f->a, x, y, z);
        FieldGrad rb = field_eval_grad(f->b, x, y, z);
        if (ra.v >= rb.v + k) return ra;
        if (rb.v >= ra.v + k) return rb;
        float h = 0.5f + 0.5f * (ra.v - rb.v) / k;
        return field_grad_make(
            field_smax(ra.v, rb.v, k),
            h * ra.g[0] + (1.0f - h) * rb.g[0],
            h * ra.g[1] + (1.0f - h) * rb.g[1],
            h * ra.g[2] + (1.0f - h) * rb.g[2]);
    }
    case FIELD_OFFSET: {
        FieldGrad rc = field_eval_grad(f->a, x, y, z);
        rc.v -= f->p[0];
        return rc;
    }
    case FIELD_REPEAT: {
        float q[3] = {x, y, z};
        for (int axis = 0; axis < 3; axis++) {
            float c = f->p[axis];
            if (c > 0.0f) {
                float m = rt_fmodf(q[axis] + 0.5f * c, c);
                if (m < 0.0f) m += c;
                q[axis] = m - 0.5f * c;
            }
        }
        return field_eval_grad(f->a, q[0], q[1], q[2]);
    }
    case FIELD_TWIST: {
        /* Chain rule through phi: with theta = rate * y and
         * q = phi(p), dq/dx and dq/dz are the rotation columns
         * and dq/dy = (-rate * q.z, 1, rate * q.x) (the shear
         * term; it is what makes the gradient length exceed 1
         * away from the axis). */
        float q[3];
        field_warp_point(f, x, y, z, q);
        FieldGrad rc = field_eval_grad(f->a, q[0], q[1], q[2]);
        float theta = f->p[0] * y;
        float c = rt_cosf(theta), s = rt_sinf(theta);
        return field_grad_make(rc.v,
            c * rc.g[0] + s * rc.g[2],
            rc.g[1] + f->p[0] * (q[0] * rc.g[2] - q[2] * rc.g[0]),
            -s * rc.g[0] + c * rc.g[2]);
    }
    case FIELD_BEND: {
        /* Chain rule through phi: with u = k x, v = 1 - k y,
         * rt = |(u, v)|, the Jacobian rows are
         * dq.x/dp = (v, u) / rt^2 and dq.y/dp = (-u, v) / rt
         * (singular values 1 / rt tangentially, 1 radially:
         * inside the bend rt < 1 and the gradient stretches).
         * At the center of curvature rt == 0 and the gradient
         * is zero by convention, like the sphere center. */
        float k = f->p[0];
        if (k == 0.0f) return field_eval_grad(f->a, x, y, z);
        float q[3];
        field_warp_point(f, x, y, z, q);
        FieldGrad rc = field_eval_grad(f->a, q[0], q[1], q[2]);
        float u = k * x, v = 1.0f - k * y;
        float rt = sqrtf(u * u + v * v);
        if (!(rt > 0.0f))
            return field_grad_make(rc.v, 0.0f, 0.0f, 0.0f);
        float d = rt * rt;
        return field_grad_make(rc.v,
            (v / d) * rc.g[0] - (u / rt) * rc.g[1],
            (u / d) * rc.g[0] + (v / rt) * rc.g[1],
            rc.g[2]);
    }
    case FIELD_MIRROR: {
        /* Fold isometry: on the folded side the gradient is
         * the child gradient reflected across the plane. On
         * the plane itself (d == 0) the kept side's gradient
         * is returned (deterministic subgradient). */
        float q[3];
        field_warp_point(f, x, y, z, q);
        FieldGrad rc = field_eval_grad(f->a, q[0], q[1], q[2]);
        float d = f->p[0] * x + f->p[1] * y + f->p[2] * z;
        if (d >= 0.0f) return rc;
        float gn = f->p[0] * rc.g[0] + f->p[1] * rc.g[1]
            + f->p[2] * rc.g[2];
        return field_grad_make(rc.v,
            rc.g[0] - 2.0f * gn * f->p[0],
            rc.g[1] - 2.0f * gn * f->p[1],
            rc.g[2] - 2.0f * gn * f->p[2]);
    }
    case FIELD_TRANSFORM: {
        const float *m = f->inv;
        float qx = m[0] * x + m[4] * y + m[8] * z + m[12];
        float qy = m[1] * x + m[5] * y + m[9] * z + m[13];
        float qz = m[2] * x + m[6] * y + m[10] * z + m[14];
        FieldGrad rc = field_eval_grad(f->a, qx, qy, qz);
        float scale = f->p[0];
        float g[3];
        for (int i = 0; i < 3; i++)
            g[i] = scale * (m[i * 4] * rc.g[0]
                            + m[i * 4 + 1] * rc.g[1]
                            + m[i * 4 + 2] * rc.g[2]);
        return field_grad_make(rc.v * scale, g[0], g[1], g[2]);
    }
    }
    return field_grad_make(INFINITY, 0.0f, 0.0f, 0.0f);
}

void rt_field_gradient(RtField *f, float x, float y, float z,
                       float *out) {
    FieldGrad r = field_eval_grad(f, x, y, z);
    out[0] = r.g[0];
    out[1] = r.g[1];
    out[2] = r.g[2];
}

/* ---- mesh extraction: marching tetrahedra ----
 *
 * The field is sampled on a regular grid over [mn, mx]; each cell
 * is split into 6 tetrahedra around the main diagonal (the same
 * decomposition in every cell, which makes face diagonals agree
 * between neighboring cells). Surface vertices sit on sign-
 * changing grid/tet edges, linearly interpolated, and are shared
 * through an edge cache keyed by the unordered pair of grid point
 * indices, so the result is watertight whenever the field is
 * positive on the extraction box boundary. Marching tetrahedra
 * needs no 256-entry case table (cases are just the inside-vertex
 * count) at the cost of more, thinner triangles and a slight
 * diagonal bias versus marching cubes -- acceptable here, and
 * the volume/closed queries verify the result either way.
 *
 * `cells` is the division count along the longest axis (rounded,
 * clamped to [1, 192]); other axes divide proportionally so cells
 * stay near-cubic. Degenerate bounds (any extent <= 0) yield the
 * empty geometry.
 */

typedef struct {
    long long *keys;   /* -1 = empty slot */
    int *verts;
    int cap;           /* power of two */
    int count;
} EdgeCache;

static void edge_cache_init(EdgeCache *c) {
    c->cap = 1024;
    c->count = 0;
    c->keys = malloc(sizeof(long long) * (size_t)c->cap);
    c->verts = malloc(sizeof(int) * (size_t)c->cap);
    for (int i = 0; i < c->cap; i++) c->keys[i] = -1;
}

static void edge_cache_grow(EdgeCache *c) {
    int old_cap = c->cap;
    long long *old_keys = c->keys;
    int *old_verts = c->verts;
    c->cap *= 2;
    c->keys = malloc(sizeof(long long) * (size_t)c->cap);
    c->verts = malloc(sizeof(int) * (size_t)c->cap);
    for (int i = 0; i < c->cap; i++) c->keys[i] = -1;
    for (int i = 0; i < old_cap; i++) {
        if (old_keys[i] < 0) continue;
        unsigned h = (unsigned)((unsigned long long)old_keys[i]
                                * 2654435761ULL)
                   & (unsigned)(c->cap - 1);
        while (c->keys[h] >= 0) h = (h + 1) & (unsigned)(c->cap - 1);
        c->keys[h] = old_keys[i];
        c->verts[h] = old_verts[i];
    }
    free(old_keys);
    free(old_verts);
}

/* Vertex on the edge between grid points ga and gb (positions pa,
 * pb, field values va, vb of opposite sign), created on first use
 * and shared afterwards. */
static int edge_vertex(EdgeCache *c, GeomBuilder *b,
                       int ga, const float *pa, float va,
                       int gb, const float *pb, float vb) {
    long long lo = ga < gb ? ga : gb;
    long long hi = ga < gb ? gb : ga;
    long long key = (lo << 32) | (unsigned int)hi;
    if ((c->count + 1) * 2 > c->cap) edge_cache_grow(c);
    unsigned h = (unsigned)((unsigned long long)key
                            * 2654435761ULL) & (unsigned)(c->cap - 1);
    while (c->keys[h] >= 0 && c->keys[h] != key)
        h = (h + 1) & (unsigned)(c->cap - 1);
    if (c->keys[h] == key) return c->verts[h];
    float t = (va == vb) ? 0.5f : va / (va - vb);
    int v = gb_vertex(b,
                      pa[0] + t * (pb[0] - pa[0]),
                      pa[1] + t * (pb[1] - pa[1]),
                      pa[2] + t * (pb[2] - pa[2]));
    c->keys[h] = key;
    c->verts[h] = v;
    c->count++;
    return v;
}

/* Emit one triangle, flipping winding so the normal points from
 * the inside centroid toward the outside centroid (outward). */
static void field_tri(GeomBuilder *b, int v0, int v1, int v2,
                      const float *in_c, const float *out_c) {
    const float *p0 = &b->verts[3 * v0];
    const float *p1 = &b->verts[3 * v1];
    const float *p2 = &b->verts[3 * v2];
    float e1[3] = {p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]};
    float e2[3] = {p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]};
    float n[3] = {e1[1] * e2[2] - e1[2] * e2[1],
                  e1[2] * e2[0] - e1[0] * e2[2],
                  e1[0] * e2[1] - e1[1] * e2[0]};
    float d[3] = {out_c[0] - in_c[0], out_c[1] - in_c[1],
                  out_c[2] - in_c[2]};
    if (n[0] * d[0] + n[1] * d[1] + n[2] * d[2] < 0.0f)
        gb_face(b, v0, v2, v1);
    else
        gb_face(b, v0, v1, v2);
}

/* Count-only mode (face_count != NULL, v1.10 face estimation):
 * march the same grid and count the triangles extraction would
 * emit, without building vertices. The count is exact for the
 * parameters given; estimation probes at a coarser resolution
 * and scales (see rt_field_to_geometry_face_estimate). */
static RtGeometry *field_to_geometry_impl(
        RtField *f, float mnx, float mny, float mnz,
        float mxx, float mxy, float mxz, float cells,
        long long *face_count) {
    float mn[3] = {mnx, mny, mnz};
    float mx[3] = {mxx, mxy, mxz};
    float extent[3];
    float max_extent = 0.0f;
    for (int axis = 0; axis < 3; axis++) {
        extent[axis] = mx[axis] - mn[axis];
        if (extent[axis] > max_extent) max_extent = extent[axis];
    }
    if (max_extent <= 0.0f)
        return face_count ? NULL : rt_geometry_empty();
    int base = seg_count(cells, 1);
    if (base > 192) base = 192;
    int n[3];
    for (int axis = 0; axis < 3; axis++) {
        if (extent[axis] <= 0.0f)
            return face_count ? NULL : rt_geometry_empty();
        n[axis] = seg_count((float)base * extent[axis] / max_extent, 1);
    }
    int gx = n[0] + 1, gy = n[1] + 1, gz = n[2] + 1;
    float *values = malloc(sizeof(float) * (size_t)gx * gy * gz);
    for (int k = 0; k < gz; k++)
        for (int j = 0; j < gy; j++)
            for (int i = 0; i < gx; i++) {
                float x = mn[0] + extent[0] * (float)i / (float)n[0];
                float y = mn[1] + extent[1] * (float)j / (float)n[1];
                float z = mn[2] + extent[2] * (float)k / (float)n[2];
                values[(k * gy + j) * gx + i] = field_eval(f, x, y, z);
            }
    static const int corner[8][3] = {
        {0,0,0},{1,0,0},{0,1,0},{0,0,1},
        {1,1,0},{1,0,1},{0,1,1},{1,1,1}
    };
    static const int tets[6][4] = {
        {0,1,4,7},{0,1,5,7},{0,2,4,7},
        {0,2,6,7},{0,3,5,7},{0,3,6,7}
    };
    GeomBuilder b = {0};
    EdgeCache cache;
    edge_cache_init(&cache);
    for (int k = 0; k < n[2]; k++)
        for (int j = 0; j < n[1]; j++)
            for (int i = 0; i < n[0]; i++) {
                int gidx[8];
                float pos[8][3];
                float val[8];
                int any_in = 0, any_out = 0;
                for (int c = 0; c < 8; c++) {
                    int ii = i + corner[c][0];
                    int jj = j + corner[c][1];
                    int kk = k + corner[c][2];
                    gidx[c] = (kk * gy + jj) * gx + ii;
                    pos[c][0] = mn[0] + extent[0] * (float)ii / (float)n[0];
                    pos[c][1] = mn[1] + extent[1] * (float)jj / (float)n[1];
                    pos[c][2] = mn[2] + extent[2] * (float)kk / (float)n[2];
                    val[c] = values[gidx[c]];
                    if (val[c] < 0.0f) any_in = 1; else any_out = 1;
                }
                if (!any_in || !any_out) continue;
                for (int t = 0; t < 6; t++) {
                    int idx[4], inside[4], n_in = 0;
                    float in_c[3] = {0, 0, 0}, out_c[3] = {0, 0, 0};
                    for (int v = 0; v < 4; v++) {
                        idx[v] = tets[t][v];
                        inside[v] = val[idx[v]] < 0.0f;
                        float *cent = inside[v] ? in_c : out_c;
                        for (int axis = 0; axis < 3; axis++)
                            cent[axis] += pos[idx[v]][axis];
                        n_in += inside[v];
                    }
                    if (n_in == 0 || n_in == 4) continue;
                    if (face_count) {
                        *face_count += n_in == 2 ? 2 : 1;
                        continue;
                    }
                    for (int axis = 0; axis < 3; axis++) {
                        in_c[axis] /= (float)n_in;
                        out_c[axis] /= (float)(4 - n_in);
                    }
                    /* edge vertex between tet vertices u and v */
                    int ev[4][4];
                    for (int u = 0; u < 4; u++)
                        for (int v = 0; v < 4; v++)
                            ev[u][v] = -1;
                    for (int u = 0; u < 4; u++)
                        for (int v = u + 1; v < 4; v++)
                            if (inside[u] != inside[v])
                                ev[u][v] = ev[v][u] = edge_vertex(
                                    &cache, &b,
                                    gidx[idx[u]], pos[idx[u]], val[idx[u]],
                                    gidx[idx[v]], pos[idx[v]], val[idx[v]]);
                    if (n_in == 1 || n_in == 3) {
                        int lone = 0;
                        for (int v = 0; v < 4; v++)
                            if (inside[v] == (n_in == 1)) lone = v;
                        int others[3], m = 0;
                        for (int v = 0; v < 4; v++)
                            if (v != lone) others[m++] = v;
                        field_tri(&b, ev[lone][others[0]],
                                  ev[lone][others[1]],
                                  ev[lone][others[2]], in_c, out_c);
                    } else { /* n_in == 2: quad */
                        int in_v[2], out_v[2], mi = 0, mo = 0;
                        for (int v = 0; v < 4; v++)
                            if (inside[v]) in_v[mi++] = v;
                            else out_v[mo++] = v;
                        int eac = ev[in_v[0]][out_v[0]];
                        int ebc = ev[in_v[1]][out_v[0]];
                        int ebd = ev[in_v[1]][out_v[1]];
                        int ead = ev[in_v[0]][out_v[1]];
                        field_tri(&b, eac, ebc, ebd, in_c, out_c);
                        field_tri(&b, eac, ebd, ead, in_c, out_c);
                    }
                }
            }
    free(values);
    free(cache.keys);
    free(cache.verts);
    return face_count ? NULL : gb_finish(&b);
}

RtGeometry *rt_field_to_geometry(RtField *f,
                                 float mnx, float mny, float mnz,
                                 float mxx, float mxy, float mxz,
                                 float cells) {
    return field_to_geometry_impl(f, mnx, mny, mnz, mxx, mxy, mxz,
                                  cells, NULL);
}

/* ---- adaptive mesh extraction: octree + conforming tets (v1.08) ----
 *
 * field_to_geometry_adaptive(f, min, max, cells, tolerance) is
 * the octree counterpart of the uniform extraction above. The
 * box is covered by a forest of octrees whose roots are a
 * near-cubic base grid (proportional divisions, like the
 * uniform extractor) and whose leaves subdivide toward the
 * surface: a cell stops when its corner values prove no
 * surface can pass through it (min corner > cell diagonal / 2
 * or max corner < -diagonal / 2, which assumes the value is
 * distance-like -- an underestimate is safe, it only
 * subdivides more), when it reaches the finest level, or --
 * with tolerance > 0 -- when the surface inside it is flat
 * enough that the tangent plane at the cell center (analytic
 * gradient, no finite-difference eps) predicts every corner
 * value within tolerance. `cells` is the finest division count
 * along the longest axis (rounded, clamped to [1, 1024]; the
 * other axes divide proportionally so finest cells stay
 * near-cubic), so the worst case is the uniform extraction at
 * that resolution and the saving is the volume away from the
 * surface, which is never sampled, plus -- with a tolerance --
 * flat regions, which stay coarse. tolerance <= 0 refines the
 * whole surface band to the finest level. The tolerance is a
 * refinement criterion, not a guaranteed error bound: the
 * mesh deviation also depends on the tet interpolation.
 *
 * The mesh is marching tetrahedra on a conforming tetrahedral
 * mesh, so it is watertight for the same reason the uniform
 * extraction is. Each leaf carries the same 6-tet template as
 * a uniform cell. Where a finer neighbor subdivides a leaf
 * face, the tets touching the new edge midpoints are split
 * through their centroid, with boundary triangles subdivided
 * by a template that depends only on the triangle and which of
 * its edges carry midpoints. Two facts make the templates
 * agree across every shared triangle: the octree is 2:1
 * balanced across faces, edges and corners (so a face is
 * subdivided at most once and a tet edge midpoint is the
 * finest sample on that edge), and midpoint presence is a
 * global property (the point is a corner of some leaf), not a
 * per-cell one. Dual contouring was rejected for this: a
 * saddle face (alternating corner signs) makes its shared
 * mesh edge belong to four quads, so closedness would depend
 * on the sign pattern instead of holding by construction.
 *
 * Sample points live on a quadrupled integer lattice (corners,
 * edge midpoints, face centers and tet centroids are all
 * integral there) and are cached by lattice key, so shared
 * points are evaluated once. Leaf order, child order and
 * template choices are fixed: the output is deterministic,
 * and accelerated/unaccelerated evaluation agree byte for
 * byte because field_eval / field_eval_grad already do.
 */

typedef struct {
    long long *keys;   /* -1 = empty slot */
    int *vals;
    int cap;           /* power of two */
    int count;
} I64Map;

static void i64map_init(I64Map *m) {
    m->cap = 1024;
    m->count = 0;
    m->keys = malloc(sizeof(long long) * (size_t)m->cap);
    m->vals = malloc(sizeof(int) * (size_t)m->cap);
    for (int i = 0; i < m->cap; i++) m->keys[i] = -1;
}

static void i64map_free(I64Map *m) {
    free(m->keys);
    free(m->vals);
}

static int i64map_get(const I64Map *m, long long key) {
    unsigned h = (unsigned)((unsigned long long)key
                            * 2654435761ULL)
               & (unsigned)(m->cap - 1);
    while (m->keys[h] >= 0 && m->keys[h] != key)
        h = (h + 1) & (unsigned)(m->cap - 1);
    return m->keys[h] == key ? m->vals[h] : -1;
}

static void i64map_put(I64Map *m, long long key, int val) {
    if ((m->count + 1) * 2 > m->cap) {
        int old_cap = m->cap;
        long long *old_keys = m->keys;
        int *old_vals = m->vals;
        m->cap *= 2;
        m->keys = malloc(sizeof(long long) * (size_t)m->cap);
        m->vals = malloc(sizeof(int) * (size_t)m->cap);
        for (int i = 0; i < m->cap; i++) m->keys[i] = -1;
        m->count = 0;
        for (int i = 0; i < old_cap; i++)
            if (old_keys[i] >= 0)
                i64map_put(m, old_keys[i], old_vals[i]);
        free(old_keys);
        free(old_vals);
    }
    unsigned h = (unsigned)((unsigned long long)key
                            * 2654435761ULL)
               & (unsigned)(m->cap - 1);
    while (m->keys[h] >= 0 && m->keys[h] != key)
        h = (h + 1) & (unsigned)(m->cap - 1);
    if (m->keys[h] < 0) m->count++;
    m->keys[h] = key;
    m->vals[h] = val;
}

typedef struct {
    int level;
    int o[3];          /* origin in finest-cell units */
    int corner_id[8];  /* sample point ids, adapt_corner order */
} AdaptLeaf;

typedef struct {
    RtField *f;
    float mn[3], extent[3];
    int depth;         /* octree depth below the base grid */
    int finest[3];     /* finest divisions per axis */
    float tol;
    I64Map samples;    /* quadrupled lattice key -> point id */
    float *pts;        /* world positions, 3 per point */
    float *pvals;
    int pcount, pcap;
    AdaptLeaf *leaves;
    int lcount, lcap;
    I64Map leaf_map;   /* packed (level, origin) -> leaf index */
} AdaptCtx;

/* Quadrupled lattice coordinates fit in 13 bits per axis
 * (finest divisions <= 1024, so q <= 4096). */
static long long adapt_qkey(const int q[3]) {
    return (long long)q[0] | ((long long)q[1] << 13)
         | ((long long)q[2] << 26);
}

static long long adapt_leaf_key(int level, const int o[3]) {
    return (long long)level | ((long long)o[0] << 4)
         | ((long long)o[1] << 15) | ((long long)o[2] << 26);
}

static void adapt_world(const AdaptCtx *c, const int q[3],
                        float p[3]) {
    for (int axis = 0; axis < 3; axis++)
        p[axis] = c->mn[axis]
            + c->extent[axis] * (float)q[axis]
                  / (float)(4 * c->finest[axis]);
}

static int adapt_sample(AdaptCtx *c, const int q[3]) {
    long long key = adapt_qkey(q);
    int id = i64map_get(&c->samples, key);
    if (id >= 0) return id;
    if (c->pcount == c->pcap) {
        c->pcap = c->pcap ? c->pcap * 2 : 1024;
        c->pts = realloc(c->pts, sizeof(float) * 3 * (size_t)c->pcap);
        c->pvals = realloc(c->pvals, sizeof(float) * (size_t)c->pcap);
    }
    id = c->pcount++;
    float p[3];
    adapt_world(c, q, p);
    c->pts[3 * id] = p[0];
    c->pts[3 * id + 1] = p[1];
    c->pts[3 * id + 2] = p[2];
    c->pvals[id] = field_eval(c->f, p[0], p[1], p[2]);
    i64map_put(&c->samples, key, id);
    return id;
}

static void adapt_add_leaf(AdaptCtx *c, int level, const int o[3],
                           const int corner_id[8]) {
    if (c->lcount == c->lcap) {
        c->lcap = c->lcap ? c->lcap * 2 : 1024;
        c->leaves = realloc(c->leaves,
                            sizeof(AdaptLeaf) * (size_t)c->lcap);
    }
    AdaptLeaf *leaf = &c->leaves[c->lcount];
    leaf->level = level;
    leaf->o[0] = o[0];
    leaf->o[1] = o[1];
    leaf->o[2] = o[2];
    for (int i = 0; i < 8; i++) leaf->corner_id[i] = corner_id[i];
    if (c->leaf_map.keys)
        i64map_put(&c->leaf_map, adapt_leaf_key(level, o),
                   c->lcount);
    c->lcount++;
}

/* Corner offsets in the same order as the uniform extractor's
 * corner table, so the 6-tet template below matches it. */
static const int adapt_corner[8][3] = {
    {0,0,0},{1,0,0},{0,1,0},{0,0,1},
    {1,1,0},{1,0,1},{0,1,1},{1,1,1}
};

/* Flatness test for tolerance-stopped refinement: the tangent
 * plane at the cell center predicts every corner value within
 * tol, with sign agreement where the plane value is decisive,
 * and the plane does not cross a cell whose corners are all on
 * one side (that would be a surface clipping the cell, which
 * must refine instead of stopping). */
static int adapt_flat(AdaptCtx *c, int level, const int o[3],
                      const float corner_val[8]) {
    int size = 1 << (c->depth - level);
    int qc[3];
    for (int axis = 0; axis < 3; axis++)
        qc[axis] = 4 * o[axis] + 2 * size;
    float center[3];
    adapt_world(c, qc, center);
    FieldGrad gr = field_eval_grad(c->f, center[0], center[1],
                                   center[2]);
    float glen2 = gr.g[0] * gr.g[0] + gr.g[1] * gr.g[1]
                + gr.g[2] * gr.g[2];
    if (!(glen2 > 1e-12f) || !isfinite(gr.v)) return 0;
    float plane_min = INFINITY, plane_max = -INFINITY;
    float val_min = INFINITY, val_max = -INFINITY;
    for (int i = 0; i < 8; i++) {
        int q[3];
        for (int axis = 0; axis < 3; axis++)
            q[axis] = 4 * (o[axis]
                           + (adapt_corner[i][axis] ? size : 0));
        float p[3];
        adapt_world(c, q, p);
        float plane = gr.v;
        for (int axis = 0; axis < 3; axis++)
            plane += gr.g[axis] * (p[axis] - center[axis]);
        if (fabsf(corner_val[i] - plane) > c->tol) return 0;
        if ((corner_val[i] < 0.0f) != (plane < 0.0f)
            && fabsf(plane) > c->tol)
            return 0;
        if (plane < plane_min) plane_min = plane;
        if (plane > plane_max) plane_max = plane;
        if (corner_val[i] < val_min) val_min = corner_val[i];
        if (corner_val[i] > val_max) val_max = corner_val[i];
    }
    if (val_min >= 0.0f && plane_min <= -c->tol) return 0;
    if (val_max < 0.0f && plane_max >= c->tol) return 0;
    return 1;
}

/* The 3x3x3 sample grid of a subdivided cell: corners are
 * already sampled (corner_id), the 19 edge-midpoint /
 * face-center / center points are sampled here once and shared
 * by the 8 children, instead of each child looking its corners
 * up in the sample cache. grid[x][y][z], indices 0..2. */
static void adapt_grid_ids(AdaptCtx *c, const int o[3], int size,
                           const int corner_id[8],
                           int grid[3][3][3]) {
    for (int x = 0; x < 3; x++)
    for (int y = 0; y < 3; y++)
    for (int z = 0; z < 3; z++) {
        if ((x == 0 || x == 2) && (y == 0 || y == 2)
            && (z == 0 || z == 2)) {
            for (int i = 0; i < 8; i++)
                if (adapt_corner[i][0] == x / 2
                    && adapt_corner[i][1] == y / 2
                    && adapt_corner[i][2] == z / 2)
                    grid[x][y][z] = corner_id[i];
            continue;
        }
        int q[3] = {4 * o[0] + 2 * size * x,
                    4 * o[1] + 2 * size * y,
                    4 * o[2] + 2 * size * z};
        grid[x][y][z] = adapt_sample(c, q);
    }
}

static void adapt_child_corners(const int grid[3][3][3], int child,
                                int corner_id[8]) {
    int b[3] = {child & 1, (child >> 1) & 1, (child >> 2) & 1};
    for (int i = 0; i < 8; i++)
        corner_id[i] = grid[b[0] + adapt_corner[i][0]]
                           [b[1] + adapt_corner[i][1]]
                           [b[2] + adapt_corner[i][2]];
}

static void adapt_refine(AdaptCtx *c, int level, const int o[3],
                         const int corner_id[8]) {
    int size = 1 << (c->depth - level);
    float corner_val[8];
    float val_min = INFINITY, val_max = -INFINITY;
    for (int i = 0; i < 8; i++) {
        corner_val[i] = c->pvals[corner_id[i]];
        if (corner_val[i] < val_min) val_min = corner_val[i];
        if (corner_val[i] > val_max) val_max = corner_val[i];
    }
    float diag2 = 0.0f;
    for (int axis = 0; axis < 3; axis++) {
        float e = c->extent[axis] * (float)size
                / (float)c->finest[axis];
        diag2 += e * e;
    }
    float diag = sqrtf(diag2);
    if (val_min > diag * 0.5f || val_max < -diag * 0.5f
        || level >= c->depth
        || (c->tol > 0.0f && adapt_flat(c, level, o, corner_val))) {
        adapt_add_leaf(c, level, o, corner_id);
        return;
    }
    int grid[3][3][3];
    adapt_grid_ids(c, o, size, corner_id, grid);
    int half = size / 2;
    for (int i = 0; i < 8; i++) {
        int oo[3], child_corner[8];
        for (int axis = 0; axis < 3; axis++)
            oo[axis] = o[axis] + (((i >> axis) & 1) ? half : 0);
        adapt_child_corners(grid, i, child_corner);
        adapt_refine(c, level + 1, oo, child_corner);
    }
}

/* 2:1 balance across faces, edges and corners: subdivide any
 * leaf that has a neighbor more than one level finer, until
 * none does. Face-only balance is not enough -- a diagonal
 * neighbor two levels finer puts quarter points on a tet edge
 * that the coarser side's template cannot see. The check runs
 * from the coarse side: a leaf is marked when a leaf exactly
 * two levels finer touches its boundary (origins on the
 * level+2 lattice around the leaf, one hash lookup each);
 * deeper neighbors are caught in later rounds as the leaf
 * subdivides toward them. Scanning from the fine side instead
 * would visit every finest leaf, which dominates the count. */
static void adapt_balance(AdaptCtx *c) {
    /* Existence of a leaf at a given level/origin is tested
     * against a per-level bitset of leaf origins when the
     * finest grid is small enough (the common case): the
     * shell scan below is then bit tests in a cache-sized
     * array instead of hash lookups. For very fine grids the
     * leaf_map hash set is used instead (maintained only in
     * that case; see rt_field_to_geometry_adaptive). */
    int use_bits = !c->leaf_map.keys;
    for (;;) {
        unsigned char *bits[8] = {0};
        int dims[8][3] = {{0}};
        if (use_bits) {
            for (int level = 2; level <= c->depth; level++) {
                int size = 1 << (c->depth - level);
                size_t total = 1;
                for (int axis = 0; axis < 3; axis++) {
                    dims[level][axis] = c->finest[axis] / size;
                    total *= (size_t)dims[level][axis];
                }
                bits[level] = calloc((total + 7) / 8, 1);
            }
            for (int i = 0; i < c->lcount; i++) {
                int level = c->leaves[i].level;
                if (level < 2) continue;
                int size = 1 << (c->depth - level);
                size_t idx = ((size_t)(c->leaves[i].o[0] / size)
                              * dims[level][1]
                              + c->leaves[i].o[1] / size)
                             * dims[level][2]
                             + c->leaves[i].o[2] / size;
                bits[level][idx >> 3] |= 1 << (idx & 7);
            }
        }
        char *marked = calloc((size_t)c->lcount, 1);
        int any = 0;
        for (int i = 0; i < c->lcount; i++) {
            int level = c->leaves[i].level;
            if (level > c->depth - 2) continue;
            int size = 1 << (c->depth - level);
            int q = size / 4;  /* level+2 cell size */
            const int *o = c->leaves[i].o;
            int found = 0;
            for (int a = -1; a <= 4 && !found; a++)
            for (int b = -1; b <= 4 && !found; b++)
            for (int d = -1; d <= 4 && !found; d++) {
                if (a >= 0 && a <= 3 && b >= 0 && b <= 3
                    && d >= 0 && d <= 3)
                    continue;  /* interior of the leaf */
                if (use_bits) {
                    int idx3[3] = {o[0] / q + a, o[1] / q + b,
                                   o[2] / q + d};
                    int inside = 1;
                    for (int axis = 0; axis < 3; axis++)
                        if (idx3[axis] < 0
                            || idx3[axis] >= dims[level + 2][axis])
                            inside = 0;
                    if (!inside) continue;
                    size_t idx = ((size_t)idx3[0]
                                  * dims[level + 2][1] + idx3[1])
                                 * dims[level + 2][2] + idx3[2];
                    if (bits[level + 2][idx >> 3]
                        & (1 << (idx & 7)))
                        found = 1;
                } else {
                    int oo[3] = {o[0] + a * q, o[1] + b * q,
                                 o[2] + d * q};
                    if (i64map_get(&c->leaf_map,
                                   adapt_leaf_key(level + 2, oo))
                        >= 0)
                        found = 1;
                }
            }
            if (found) {
                marked[i] = 1;
                any = 1;
            }
        }
        for (int level = 2; level <= c->depth; level++)
            free(bits[level]);
        if (!any) {
            free(marked);
            return;
        }
        AdaptLeaf *old = c->leaves;
        int old_count = c->lcount;
        c->leaves = NULL;
        c->lcount = 0;
        c->lcap = 0;
        if (c->leaf_map.keys) {
            i64map_free(&c->leaf_map);
            i64map_init(&c->leaf_map);
        }
        for (int i = 0; i < old_count; i++) {
            if (!marked[i]) {
                adapt_add_leaf(c, old[i].level, old[i].o,
                               old[i].corner_id);
                continue;
            }
            int size = 1 << (c->depth - old[i].level);
            int half = size / 2;
            int grid[3][3][3];
            adapt_grid_ids(c, old[i].o, size, old[i].corner_id,
                           grid);
            for (int j = 0; j < 8; j++) {
                int oo[3], child_corner[8];
                for (int axis = 0; axis < 3; axis++)
                    oo[axis] = old[i].o[axis]
                        + (((j >> axis) & 1) ? half : 0);
                adapt_child_corners(grid, j, child_corner);
                adapt_add_leaf(c, old[i].level + 1, oo,
                               child_corner);
            }
        }
        free(old);
        free(marked);
    }
}

/* Subdivide a boundary triangle by the midpoints present on
 * its edges. Canonical vertex order (by lattice key) makes
 * the result a function of the triangle and midpoint set
 * only, so both tets sharing the triangle subdivide it
 * identically. Writes up to 4 triangles as point ids, returns
 * the count. mid_id[a][b] is the midpoint point of edge a-b in
 * the caller's vertex order, or has_mid[a][b] == 0. */
static int adapt_subdivide_tri(const int p[3][3],
                               const int p_id[3],
                               const int mid_id[3][3],
                               const int has_mid[3][3],
                               int out_id[4][3]) {
    int order[3] = {0, 1, 2};
    for (int i = 0; i < 3; i++)
        for (int j = i + 1; j < 3; j++)
            if (adapt_qkey(p[order[j]]) < adapt_qkey(p[order[i]])) {
                int t = order[i];
                order[i] = order[j];
                order[j] = t;
            }
    int q_id[3], m_id[3][3], has[3][3] = {{0}};
    for (int i = 0; i < 3; i++) q_id[i] = p_id[order[i]];
    for (int a = 0; a < 3; a++)
        for (int b = a + 1; b < 3; b++) {
            if (!has_mid[a][b]) continue;
            int na = 0, nb = 0;
            for (int i = 0; i < 3; i++) {
                if (order[i] == a) na = i;
                if (order[i] == b) nb = i;
            }
            if (na > nb) { int t = na; na = nb; nb = t; }
            has[na][nb] = 1;
            m_id[na][nb] = mid_id[a][b];
        }
    /* Triangle templates by midpoint subset, in canonical
     * vertex order (m01/m12/m02 = midpoint of that edge). */
    static const int tmpl[8][4][3] = {
        /* none */    {{0,1,2},{-1,-1,-1},{-1,-1,-1},{-1,-1,-1}},
        /* m01 */     {{0,3,2},{3,1,2},{-1,-1,-1},{-1,-1,-1}},
        /* m12 */     {{0,1,4},{0,4,2},{-1,-1,-1},{-1,-1,-1}},
        /* m01+m12 */ {{0,3,4},{0,4,2},{3,1,4},{-1,-1,-1}},
        /* m02 */     {{0,1,5},{5,1,2},{-1,-1,-1},{-1,-1,-1}},
        /* m01+m02 */ {{0,3,5},{3,1,2},{3,2,5},{-1,-1,-1}},
        /* m12+m02 */ {{0,1,4},{0,4,5},{5,4,2},{-1,-1,-1}},
        /* all */     {{0,3,5},{3,1,4},{5,4,2},{3,4,5}},
    };
    static const int tmpl_count[8] = {1, 2, 2, 3, 2, 3, 3, 4};
    int mask = (has[0][1] ? 1 : 0) | (has[1][2] ? 2 : 0)
             | (has[0][2] ? 4 : 0);
    int pts[6] = {q_id[0], q_id[1], q_id[2],
                  m_id[0][1], m_id[1][2], m_id[0][2]};
    for (int i = 0; i < tmpl_count[mask]; i++)
        for (int j = 0; j < 3; j++)
            out_id[i][j] = pts[tmpl[mask][i][j]];
    return tmpl_count[mask];
}

typedef struct {
    AdaptCtx *c;
    GeomBuilder *b;
    EdgeCache *cache;
    long long *face_count;  /* count-only mode (v1.10): count
                             * triangles, build nothing */
} AdaptMarch;

static void adapt_march_tet(AdaptMarch *am, const int id[4]) {
    AdaptCtx *c = am->c;
    float val[4];
    int inside[4], n_in = 0;
    float in_c[3] = {0, 0, 0}, out_c[3] = {0, 0, 0};
    for (int v = 0; v < 4; v++) {
        val[v] = c->pvals[id[v]];
        inside[v] = val[v] < 0.0f;
        float *cent = inside[v] ? in_c : out_c;
        for (int axis = 0; axis < 3; axis++)
            cent[axis] += c->pts[3 * id[v] + axis];
        n_in += inside[v];
    }
    if (n_in == 0 || n_in == 4) return;
    if (am->face_count) {
        *am->face_count += n_in == 2 ? 2 : 1;
        return;
    }
    for (int axis = 0; axis < 3; axis++) {
        in_c[axis] /= (float)n_in;
        out_c[axis] /= (float)(4 - n_in);
    }
    int ev[4][4];
    for (int u = 0; u < 4; u++)
        for (int v = 0; v < 4; v++)
            ev[u][v] = -1;
    for (int u = 0; u < 4; u++)
        for (int v = u + 1; v < 4; v++)
            if (inside[u] != inside[v])
                ev[u][v] = ev[v][u] = edge_vertex(
                    am->cache, am->b,
                    id[u], &c->pts[3 * id[u]], val[u],
                    id[v], &c->pts[3 * id[v]], val[v]);
    if (n_in == 1 || n_in == 3) {
        int lone = 0;
        for (int v = 0; v < 4; v++)
            if (inside[v] == (n_in == 1)) lone = v;
        int others[3], m = 0;
        for (int v = 0; v < 4; v++)
            if (v != lone) others[m++] = v;
        field_tri(am->b, ev[lone][others[0]], ev[lone][others[1]],
                  ev[lone][others[2]], in_c, out_c);
    } else {
        int in_v[2], out_v[2], mi = 0, mo = 0;
        for (int v = 0; v < 4; v++)
            if (inside[v]) in_v[mi++] = v;
            else out_v[mo++] = v;
        int eac = ev[in_v[0]][out_v[0]];
        int ebc = ev[in_v[1]][out_v[0]];
        int ebd = ev[in_v[1]][out_v[1]];
        int ead = ev[in_v[0]][out_v[1]];
        field_tri(am->b, eac, ebc, ebd, in_c, out_c);
        field_tri(am->b, eac, ebd, ead, in_c, out_c);
    }
}


/* Midpoint slots of a leaf: 12 cube edges (axis * 4 + the other
 * two axes' side bits, in increasing axis order) and 6 face
 * centers (12 + axis * 2 + side). A tet edge between corners
 * ca and cb maps to the slot of its midpoint, or -1 for the
 * main diagonal (whose midpoint, the cell center, is never a
 * leaf corner). */
static int adapt_mid_index(int ca, int cb) {
    int diff[3], n_diff = 0;
    for (int axis = 0; axis < 3; axis++) {
        diff[axis] = adapt_corner[ca][axis]
                   != adapt_corner[cb][axis];
        n_diff += diff[axis];
    }
    if (n_diff == 1) {
        int axis = diff[0] ? 0 : diff[1] ? 1 : 2;
        int others[2], m = 0;
        for (int a = 0; a < 3; a++)
            if (a != axis) others[m++] = a;
        int rest = (adapt_corner[ca][others[0]] ? 1 : 0)
                 | (adapt_corner[ca][others[1]] ? 2 : 0);
        return axis * 4 + rest;
    }
    if (n_diff == 2) {
        int axis = !diff[0] ? 0 : !diff[1] ? 1 : 2;
        return 12 + axis * 2 + adapt_corner[ca][axis];
    }
    return -1;
}

static void adapt_mid_q(const int o[3], int size, int e, int q[3]) {
    if (e < 12) {
        int axis = e / 4, rest = e % 4;
        int others[2], m = 0;
        for (int a = 0; a < 3; a++)
            if (a != axis) others[m++] = a;
        for (int a = 0; a < 3; a++) q[a] = 4 * o[a];
        q[axis] += 2 * size;
        if (rest & 1) q[others[0]] += 4 * size;
        if (rest & 2) q[others[1]] += 4 * size;
    } else {
        int axis = (e - 12) / 2, side = (e - 12) % 2;
        for (int a = 0; a < 3; a++) q[a] = 4 * o[a] + 2 * size;
        q[axis] = 4 * o[axis] + (side ? 4 * size : 0);
    }
}

static RtGeometry *field_to_geometry_adaptive_impl(
        RtField *f, float mnx, float mny, float mnz,
        float mxx, float mxy, float mxz, float cells,
        float tolerance, long long *face_count) {
    float mn[3] = {mnx, mny, mnz};
    float mx[3] = {mxx, mxy, mxz};
    float extent[3], max_extent = 0.0f;
    for (int axis = 0; axis < 3; axis++) {
        extent[axis] = mx[axis] - mn[axis];
        if (extent[axis] > max_extent) max_extent = extent[axis];
    }
    if (max_extent <= 0.0f)
        return face_count ? NULL : rt_geometry_empty();
    for (int axis = 0; axis < 3; axis++)
        if (extent[axis] <= 0.0f)
            return face_count ? NULL : rt_geometry_empty();
    int cells_i;
    if (!(cells >= 1.0f)) cells_i = 1;
    else if (cells > 1024.0f) cells_i = 1024;
    else cells_i = seg_count(cells, 1);
    /* Base grid of roughly 8 divisions along the longest axis;
     * the octree depth below it makes up the rest of `cells`. */
    int depth = 0;
    while (depth < 7 && (8 << (depth + 1)) <= cells_i) depth++;
    int base_longest = seg_count(
        (float)cells_i / (float)(1 << depth), 1);

    AdaptCtx c = {0};
    c.f = f;
    c.depth = depth;
    c.tol = tolerance > 0.0f ? tolerance : 0.0f;
    int base[3];
    for (int axis = 0; axis < 3; axis++) {
        c.mn[axis] = mn[axis];
        c.extent[axis] = extent[axis];
        base[axis] = seg_count((float)base_longest
                               * extent[axis] / max_extent, 1);
        c.finest[axis] = base[axis] << depth;
    }
    i64map_init(&c.samples);
    /* Balance uses per-level origin bitsets unless the finest
     * grid is huge; only then maintain the leaf hash set. */
    {
        double grid_points = (double)c.finest[0]
                           * (double)c.finest[1]
                           * (double)c.finest[2];
        if (grid_points > 268435456.0)  /* 32 MB of bits */
            i64map_init(&c.leaf_map);
    }

    int root_size = 1 << depth;
    for (int k = 0; k < base[2]; k++)
        for (int j = 0; j < base[1]; j++)
            for (int i = 0; i < base[0]; i++) {
                int o[3] = {i * root_size, j * root_size,
                            k * root_size};
                int corner_id[8];
                for (int m = 0; m < 8; m++) {
                    int q[3];
                    for (int axis = 0; axis < 3; axis++)
                        q[axis] = 4 * (o[axis]
                            + (adapt_corner[m][axis]
                               ? root_size : 0));
                    corner_id[m] = adapt_sample(&c, q);
                }
                adapt_refine(&c, 0, o, corner_id);
            }
    adapt_balance(&c);

    /* Mark leaf corners so midpoint presence (is this point a
     * corner of some leaf, hence must be matched) is a cheap
     * test: a bitset over the half-finest lattice when it
     * fits, else a mark array over sample point ids (an
     * unsampled midpoint cannot be a corner, since corners
     * are sampled when their leaf is created). */
    int half_dims[3];
    double half_points = 1.0;
    for (int axis = 0; axis < 3; axis++) {
        half_dims[axis] = 2 * c.finest[axis] + 1;
        half_points *= (double)half_dims[axis];
    }
    unsigned char *corner_bits = NULL;
    char *corner_mark = NULL;
    if (half_points <= 536870912.0) {  /* 64 MB of bits */
        corner_bits = calloc((size_t)(half_points / 8.0) + 1, 1);
        for (int i = 0; i < c.lcount; i++) {
            int size = 1 << (c.depth - c.leaves[i].level);
            for (int j = 0; j < 8; j++) {
                int h[3];
                for (int axis = 0; axis < 3; axis++)
                    h[axis] = 2 * (c.leaves[i].o[axis]
                        + (adapt_corner[j][axis] ? size : 0));
                size_t idx = ((size_t)h[0] * half_dims[1] + h[1])
                             * half_dims[2] + h[2];
                corner_bits[idx >> 3] |= 1 << (idx & 7);
            }
        }
    } else {
        corner_mark = calloc((size_t)c.pcount, 1);
        for (int i = 0; i < c.lcount; i++)
            for (int j = 0; j < 8; j++)
                corner_mark[c.leaves[i].corner_id[j]] = 1;
    }

    static const int tets[6][4] = {
        {0,1,4,7},{0,1,5,7},{0,2,4,7},
        {0,2,6,7},{0,3,5,7},{0,3,6,7}
    };
    GeomBuilder b = {0};
    EdgeCache cache;
    edge_cache_init(&cache);
    AdaptMarch am = {&c, &b, &cache, face_count};

    for (int i = 0; i < c.lcount; i++) {
        int level = c.leaves[i].level;
        const int *o = c.leaves[i].o;
        const int *corner_id = c.leaves[i].corner_id;
        int size = 1 << (c.depth - level);
        int corner_q[8][3];
        float val_min = INFINITY, val_max = -INFINITY;
        for (int j = 0; j < 8; j++) {
            for (int axis = 0; axis < 3; axis++)
                corner_q[j][axis] = 4 * (o[axis]
                    + (adapt_corner[j][axis] ? size : 0));
            float v = c.pvals[corner_id[j]];
            if (v < val_min) val_min = v;
            if (v > val_max) val_max = v;
        }
        int any_in = val_min < 0.0f, any_out = val_max >= 0.0f;
        if ((!any_in || !any_out) && level >= c.depth)
            continue;
        /* A uniform-corner leaf coarser than the finest level
         * still needs its midpoint signs checked below: a
         * finer neighbor's patch can touch the shared face
         * through a midpoint whose sign differs from the
         * corners (thin features, distance overestimates),
         * and skipping would leave a hole. At the finest
         * level no neighbor is finer, midpoints are never
         * leaf corners, and uniform corners settle it. */
        /* Midpoint presence (is a corner of some leaf) and ids,
         * looked up once per processed leaf. */
        int mid_present[18], mid_id[18];
        for (int e = 0; e < 18; e++) {
            int q[3];
            adapt_mid_q(o, size, e, q);
            if (corner_bits) {
                size_t idx = ((size_t)(q[0] / 2) * half_dims[1]
                              + q[1] / 2) * half_dims[2] + q[2] / 2;
                mid_present[e] = (corner_bits[idx >> 3]
                                  >> (idx & 7)) & 1;
                mid_id[e] = mid_present[e]
                    ? i64map_get(&c.samples, adapt_qkey(q)) : -1;
            } else {
                mid_id[e] = i64map_get(&c.samples, adapt_qkey(q));
                mid_present[e] = mid_id[e] >= 0
                              && corner_mark[mid_id[e]];
            }
            if (mid_present[e] && (!any_in || !any_out)) {
                if (c.pvals[mid_id[e]] < 0.0f) any_in = 1;
                else any_out = 1;
            }
        }
        if (!any_in || !any_out) continue;

        for (int t = 0; t < 6; t++) {
            int tet_id[4];
            for (int v = 0; v < 4; v++)
                tet_id[v] = corner_id[tets[t][v]];
            /* Boundary triangles of the tet, subdivided where
             * edge midpoints exist. */
            int boundary[16][3], n_boundary = 0, needs_split = 0;
            for (int fi = 0; fi < 4; fi++) {
                int tri_corner[3], tri_q[3][3], tri_id[3], m = 0;
                for (int v = 0; v < 4; v++) {
                    if (v == fi) continue;
                    tri_corner[m] = tets[t][v];
                    tri_id[m] = tet_id[v];
                    for (int axis = 0; axis < 3; axis++)
                        tri_q[m][axis]
                            = corner_q[tets[t][v]][axis];
                    m++;
                }
                int mid_id_tri[3][3], has_mid[3][3] = {{0}};
                for (int a = 0; a < 3; a++)
                    for (int bb = a + 1; bb < 3; bb++) {
                        int e = adapt_mid_index(tri_corner[a],
                                                tri_corner[bb]);
                        if (e >= 0 && mid_present[e]) {
                            has_mid[a][bb] = 1;
                            mid_id_tri[a][bb] = mid_id[e];
                            needs_split = 1;
                        }
                    }
                int sub[4][3];
                int n_sub = adapt_subdivide_tri(
                    (const int (*)[3])tri_q, tri_id,
                    (const int (*)[3])mid_id_tri,
                    (const int (*)[3])has_mid, sub);
                for (int s2 = 0; s2 < n_sub; s2++) {
                    for (int v = 0; v < 3; v++)
                        boundary[n_boundary][v] = sub[s2][v];
                    n_boundary++;
                }
            }
            if (!needs_split) {
                adapt_march_tet(&am, tet_id);
                continue;
            }
            /* Split through the tet centroid (integral on the
             * quadrupled lattice: corner coordinates are
             * multiples of 4*origin or 4*(origin+size), so the
             * average is 4*origin + size * count). */
            int cen_q[3] = {0, 0, 0};
            for (int v = 0; v < 4; v++)
                for (int axis = 0; axis < 3; axis++)
                    cen_q[axis] += corner_q[tets[t][v]][axis] / 4;
            int cen_id = adapt_sample(&c, cen_q);
            for (int s2 = 0; s2 < n_boundary; s2++) {
                int sub_id[4] = {cen_id, boundary[s2][0],
                                 boundary[s2][1], boundary[s2][2]};
                adapt_march_tet(&am, sub_id);
            }
        }
    }

    free(cache.keys);
    free(cache.verts);
    free(corner_bits);
    free(corner_mark);
    i64map_free(&c.samples);
    i64map_free(&c.leaf_map);
    free(c.pts);
    free(c.pvals);
    free(c.leaves);
    return face_count ? NULL : gb_finish(&b);
}

RtGeometry *rt_field_to_geometry_adaptive(
        RtField *f, float mnx, float mny, float mnz,
        float mxx, float mxy, float mxz, float cells,
        float tolerance) {
    return field_to_geometry_adaptive_impl(
        f, mnx, mny, mnz, mxx, mxy, mxz, cells, tolerance, NULL);
}

/* Extraction face-count estimation (v1.10). Experiment 11's
 * first adaptive extraction came out at 3.3x the face budget:
 * tolerance vs face count was not readable in advance, and the
 * only feedback was a full extraction plus --summary. These
 * queries predict the count from a coarse probe extraction
 * (count-only, no geometry built):
 *
 *   probe at cells_p = min(cells, 32) along the longest axis,
 *   with tolerance scaled by (cells / cells_p)^2 for the
 *   adaptive form, then scale the probe face count by
 *   (cells / cells_p)^2.
 *
 * The scaling is the surface-area law: face count grows with
 * the square of resolution for a surface of fixed area. The
 * tolerance scaling keeps the probe in the same refinement
 * regime as the target -- the flatness test compares tangent-
 * plane prediction error (~ curvature * h^2) against
 * tolerance, so scaling tolerance with h^2 makes the probe
 * stop at the proportionally same places, and its leaf pattern
 * is a miniature of the target's. Both regimes (finest-level
 * dominated at small tolerance, tolerance-stopped at large)
 * then scale by the same area ratio. At cells <= 32 the probe
 * is the extraction itself and the estimate is exact.
 *
 * Cost is the probe's sampling: at most a 32-cell grid for the
 * uniform form (~1/100 of a cells-160 extraction's samples),
 * and for the adaptive form the probe's surface band, roughly
 * (32/cells)^2 of the target's face count in samples.
 *
 * It is an estimate, not a bound: features smaller than a
 * probe cell (extent/32) can be missed entirely, fractal
 * surfaces grow faster than the area law, and the adaptive
 * finest-division decomposition makes non-power-of-two cells
 * approximate. The idiom is to iterate cells/tolerance
 * against the estimate until it sits under the budget, extract
 * once, and keep the exact geometry_face_count assert as the
 * budget check. Deterministic: fixed probe, no randomness. */
#define FACE_ESTIMATE_PROBE_CELLS 32

float rt_field_to_geometry_face_estimate(
        RtField *f, float mnx, float mny, float mnz,
        float mxx, float mxy, float mxz, float cells) {
    int cells_i = seg_count(cells, 1);
    if (cells_i > 192) cells_i = 192;
    int probe = cells_i < FACE_ESTIMATE_PROBE_CELLS
              ? cells_i : FACE_ESTIMATE_PROBE_CELLS;
    long long count = 0;
    field_to_geometry_impl(f, mnx, mny, mnz, mxx, mxy, mxz,
                           (float)probe, &count);
    double ratio = (double)cells_i / (double)probe;
    return (float)((double)count * ratio * ratio);
}

float rt_field_to_geometry_adaptive_face_estimate(
        RtField *f, float mnx, float mny, float mnz,
        float mxx, float mxy, float mxz, float cells,
        float tolerance) {
    int cells_i;
    if (!(cells >= 1.0f)) cells_i = 1;
    else if (cells > 1024.0f) cells_i = 1024;
    else cells_i = seg_count(cells, 1);
    int probe = cells_i < FACE_ESTIMATE_PROBE_CELLS
              ? cells_i : FACE_ESTIMATE_PROBE_CELLS;
    double ratio = (double)cells_i / (double)probe;
    float probe_tol = tolerance > 0.0f
                    ? (float)((double)tolerance * ratio * ratio)
                    : tolerance;
    long long count = 0;
    field_to_geometry_adaptive_impl(
        f, mnx, mny, mnz, mxx, mxy, mxz, (float)probe, probe_tol,
        &count);
    return (float)((double)count * ratio * ratio);
}

/* ---- surface sampling: field -> splats (v0.30) ----
 *
 * The field is sampled on the same regular grid as mesh extraction
 * (cells along the longest axis, rounded, clamped to [1, 192]).
 * Every grid cell whose corners straddle the surface contributes
 * exactly one splat, so the count is roughly surface area divided
 * by cell-face area -- a function of the shape and `cells`, not an
 * exact parameter. The splat position starts as the average of the
 * cell's sign-changing edge crossings (the naive-surface-nets
 * vertex) and is then projected onto the surface with Newton steps
 * along the gradient, p -= d * grad / |grad|^2, which lands on the
 * zero set in one step for a true SDF and converges quickly for
 * the approximate fields CSG produces. The normal is the gradient
 * (central differences, eps = half the smallest cell spacing),
 * normalized; a near-zero gradient (medial-axis degeneracies)
 * falls back to +Y.
 *
 * The covariance is a tangent disc: sigma = `size` in the tangent
 * plane, size/4 along the normal, i.e.
 * Sigma = size^2 * (I - (15/16) n n^T). size <= 0 selects the
 * longest-axis cell spacing, so neighbouring discs just overlap at
 * 1 sigma. Opacity and color are uniform (position-dependent
 * color is composed by merging extractions of clipped fields, or
 * by transforming; a color function would need a function value,
 * which the language does not have).
 *
 * No surface inside the box (or degenerate bounds) yields the
 * empty splats value, mirroring field_to_geometry. Fully
 * deterministic: fixed grid, fixed iteration counts, no randomness.
 */

static void field_gradient_numeric(const RtField *f,
                                   const float *p, float eps,
                           float *g) {
    for (int axis = 0; axis < 3; axis++) {
        float q[3] = {p[0], p[1], p[2]};
        q[axis] += eps;
        float hi = field_eval(f, q[0], q[1], q[2]);
        q[axis] -= 2.0f * eps;
        float lo = field_eval(f, q[0], q[1], q[2]);
        g[axis] = (hi - lo) / (2.0f * eps);
    }
}

RtSplats *rt_field_to_splats(RtField *f,
                             float mnx, float mny, float mnz,
                             float mxx, float mxy, float mxz,
                             float cells, float size, float opacity,
                             float cr, float cg, float cb) {
    float mn[3] = {mnx, mny, mnz};
    float mx[3] = {mxx, mxy, mxz};
    float extent[3];
    float max_extent = 0.0f;
    for (int axis = 0; axis < 3; axis++) {
        extent[axis] = mx[axis] - mn[axis];
        if (extent[axis] > max_extent) max_extent = extent[axis];
    }
    if (max_extent <= 0.0f) return rt_splats_empty();
    int base = seg_count(cells, 1);
    if (base > 192) base = 192;
    int n[3];
    float spacing[3];
    float min_spacing = INFINITY;
    for (int axis = 0; axis < 3; axis++) {
        if (extent[axis] <= 0.0f) return rt_splats_empty();
        n[axis] = seg_count((float)base * extent[axis] / max_extent, 1);
        spacing[axis] = extent[axis] / (float)n[axis];
        if (spacing[axis] < min_spacing) min_spacing = spacing[axis];
    }
    if (size <= 0.0f) size = max_extent / (float)base;
    int gx = n[0] + 1, gy = n[1] + 1, gz = n[2] + 1;
    float *values = malloc(sizeof(float) * (size_t)gx * gy * gz);
    for (int k = 0; k < gz; k++)
        for (int j = 0; j < gy; j++)
            for (int i = 0; i < gx; i++) {
                float x = mn[0] + extent[0] * (float)i / (float)n[0];
                float y = mn[1] + extent[1] * (float)j / (float)n[1];
                float z = mn[2] + extent[2] * (float)k / (float)n[2];
                values[(k * gy + j) * gx + i] = field_eval(f, x, y, z);
            }
    static const int corner[8][3] = {
        {0,0,0},{1,0,0},{0,1,0},{0,0,1},
        {1,1,0},{1,0,1},{0,1,1},{1,1,1}
    };
    static const int edge[12][2] = {
        {0,1},{2,4},{3,5},{6,7},   /* x edges */
        {0,2},{1,4},{3,6},{5,7},   /* y edges */
        {0,3},{1,5},{2,6},{4,7}    /* z edges */
    };
    int cap = 1024, count = 0;
    RtSplat *items = malloc(sizeof(RtSplat) * (size_t)cap);
    float eps = 0.5f * min_spacing;
    for (int k = 0; k < n[2]; k++)
        for (int j = 0; j < n[1]; j++)
            for (int i = 0; i < n[0]; i++) {
                float pos[8][3];
                float val[8];
                int any_in = 0, any_out = 0;
                for (int c = 0; c < 8; c++) {
                    int ii = i + corner[c][0];
                    int jj = j + corner[c][1];
                    int kk = k + corner[c][2];
                    pos[c][0] = mn[0] + extent[0] * (float)ii / (float)n[0];
                    pos[c][1] = mn[1] + extent[1] * (float)jj / (float)n[1];
                    pos[c][2] = mn[2] + extent[2] * (float)kk / (float)n[2];
                    val[c] = values[(kk * gy + jj) * gx + ii];
                    if (val[c] < 0.0f) any_in = 1; else any_out = 1;
                }
                if (!any_in || !any_out) continue;
                /* average of sign-changing edge crossings */
                float p[3] = {0.0f, 0.0f, 0.0f};
                int crossings = 0;
                for (int e = 0; e < 12; e++) {
                    int a = edge[e][0], b = edge[e][1];
                    if ((val[a] < 0.0f) == (val[b] < 0.0f)) continue;
                    float t = (val[a] == val[b]) ? 0.5f
                        : val[a] / (val[a] - val[b]);
                    for (int axis = 0; axis < 3; axis++)
                        p[axis] += pos[a][axis]
                            + t * (pos[b][axis] - pos[a][axis]);
                    crossings++;
                }
                if (crossings == 0) continue;
                for (int axis = 0; axis < 3; axis++)
                    p[axis] /= (float)crossings;
                /* Newton projection onto the zero set */
                float g[3] = {0.0f, 1.0f, 0.0f};
                for (int iter = 0; iter < 3; iter++) {
                    float d = field_eval(f, p[0], p[1], p[2]);
                    if (!isfinite(d)) break;
                    field_gradient_numeric(f, p, eps, g);
                    float gg = g[0] * g[0] + g[1] * g[1] + g[2] * g[2];
                    if (gg < 1e-12f) break;
                    float s = d / gg;
                    p[0] -= s * g[0];
                    p[1] -= s * g[1];
                    p[2] -= s * g[2];
                    if (fabsf(d) < 1e-6f) break;
                }
                field_gradient_numeric(f, p, eps, g);
                float gl = sqrtf(g[0] * g[0] + g[1] * g[1]
                                 + g[2] * g[2]);
                float normal[3] = {0.0f, 1.0f, 0.0f};
                if (gl > 1e-6f) {
                    normal[0] = g[0] / gl;
                    normal[1] = g[1] / gl;
                    normal[2] = g[2] / gl;
                }
                if (count == cap) {
                    cap *= 2;
                    items = realloc(items, sizeof(RtSplat) * (size_t)cap);
                }
                RtSplat *s = &items[count++];
                s->pos[0] = p[0]; s->pos[1] = p[1]; s->pos[2] = p[2];
                /* Sigma = size^2 (I - (15/16) n n^T): tangent sigma
                 * = size, normal sigma = size/4 */
                float v = size * size;
                float w = v * (15.0f / 16.0f);
                s->cov[0] = v - w * normal[0] * normal[0];
                s->cov[1] = -w * normal[0] * normal[1];
                s->cov[2] = -w * normal[0] * normal[2];
                s->cov[3] = v - w * normal[1] * normal[1];
                s->cov[4] = -w * normal[1] * normal[2];
                s->cov[5] = v - w * normal[2] * normal[2];
                s->opacity = opacity;
                s->color[0] = cr; s->color[1] = cg; s->color[2] = cb;
            }
    free(values);
    RtSplats *r = splats_alloc(count);
    if (count) memcpy(r->items, items, sizeof(RtSplat) * (size_t)count);
    free(items);
    return r;
}

/* ---- --summary ---- */

static void print_summary(void) {
    printf("summary instances %d\n", emitted_count);
    /* per-shape counts in first-appearance order (deterministic) */
    for (int i = 0; i < emitted_count; i++) {
        const char *shape = emitted[i].shape;
        int seen_before = 0;
        for (int j = 0; j < i; j++) {
            const char *other = emitted[j].shape;
            if (shape == other ||
                (shape && other && strcmp(shape, other) == 0)) {
                seen_before = 1;
                break;
            }
        }
        if (seen_before) continue;
        int n = 0;
        for (int j = i; j < emitted_count; j++) {
            const char *other = emitted[j].shape;
            if (shape == other ||
                (shape && other && strcmp(shape, other) == 0))
                n++;
        }
        printf("summary shape %s %d\n", shape ? shape : "(none)", n);
    }
    float mn[3], mx[3];
    bounds_init(mn, mx);
    for (int i = 0; i < emitted_count; i++)
        bounds_grow(emitted[i].m, mn, mx);
    printf("summary bounds_min %.9g %.9g %.9g\n",
           (double)mn[0], (double)mn[1], (double)mn[2]);
    printf("summary bounds_max %.9g %.9g %.9g\n",
           (double)mx[0], (double)mx[1], (double)mx[2]);
    if (emitted_geometries > 0) {
        printf("summary geometries %d\n", emitted_geometries);
        printf("summary geometry_vertices %lld\n",
               emitted_geometry_verts);
        printf("summary geometry_faces %lld\n", emitted_geometry_faces);
        /* face-budget breakdown (v0.78): per emitted geometry,
         * then per provenance path (only when some face carries
         * a path; the (none) remainder keeps the lines summing
         * to geometry_faces) */
        for (int i = 0; i < emitted_geometries; i++)
            printf("summary geometry %s %lld %lld\n",
                   emitted_geometry_list[i].name
                       ? emitted_geometry_list[i].name
                       : "(none)",
                   emitted_geometry_list[i].verts,
                   emitted_geometry_list[i].faces);
        if (emitted_geometry_path_count > 0) {
            for (int i = 0; i < emitted_geometry_path_count; i++)
                printf("summary geometry_path %s %lld\n",
                       emitted_geometry_paths[i].path,
                       emitted_geometry_paths[i].faces);
            if (emitted_geometry_unpathed_faces > 0)
                printf("summary geometry_path (none) %lld\n",
                       emitted_geometry_unpathed_faces);
        }
        printf("summary geometry_bounds_min %.9g %.9g %.9g\n",
               (double)geometry_mn[0], (double)geometry_mn[1],
               (double)geometry_mn[2]);
        printf("summary geometry_bounds_max %.9g %.9g %.9g\n",
               (double)geometry_mx[0], (double)geometry_mx[1],
               (double)geometry_mx[2]);
    }
    if (emitted_splats > 0) {
        printf("summary splats %d\n", emitted_splats);
        printf("summary splat_bounds_min %.9g %.9g %.9g\n",
               (double)splat_mn[0], (double)splat_mn[1],
               (double)splat_mn[2]);
        printf("summary splat_bounds_max %.9g %.9g %.9g\n",
               (double)splat_mx[0], (double)splat_mx[1],
               (double)splat_mx[2]);
    }
    if (emitted_instanced_prototypes > 0)
        printf("summary instanced_prototypes %d\n",
               emitted_instanced_prototypes);
    /* face budget (v0.78): plain instances are unit boxes, 12
     * faces each; instanced elements (v0.98) draw their bound
     * prototype's faces. total_faces is what a renderer actually
     * draws (splats are not faces and stay out of the total) */
    printf("summary instance_faces %lld\n", emitted_instance_faces);
    printf("summary total_faces %lld\n",
           emitted_instance_faces + emitted_geometry_faces);
    /* semantic annotations (v0.39), deduplicated in
     * first-appearance order; absent entirely when the scene has
     * no notes, so existing summary output is unchanged */
    for (int i = 0; i < emitted_notes_count; i++) {
        int seen_before = 0;
        for (int j = 0; j < i; j++) {
            const EmittedNote *a = &emitted_notes[i];
            const EmittedNote *b = &emitted_notes[j];
            if (((a->target == NULL && b->target == NULL)
                 || (a->target && b->target
                     && strcmp(a->target, b->target) == 0))
                && strcmp(a->key, b->key) == 0
                && strcmp(a->text, b->text) == 0) {
                seen_before = 1;
                break;
            }
        }
        if (!seen_before)
            print_note("summary note", &emitted_notes[i]);
    }
}

/* ---- simulation checkpoint cache (v0.11, array state v0.45) ----
 *
 * A checkpointed fold asks, before its loop, for the nearest cached
 * state at or before the target step. The cache key is exact, not
 * just a hash: key_id (program hash + fold site + state signature +
 * interval, generated by the compiler), the captured parameter bytes,
 * and the initial state bytes must all match. Editing the program,
 * changing a parameter, or changing the initial state therefore
 * misses instead of resuming from a wrong state. Interval states are
 * kept in memory and on disk (DCC_SIM_CACHE_DIR, default
 * build/sim-cache); the exact final state of each evaluation is kept
 * in memory only, so continuous evaluation (frame after frame) only
 * computes the new steps. DCC_SIM_CACHE=off / --no-sim-cache disables
 * reuse entirely (for comparison measurements). Resuming is bitwise
 * identical to computing from step 0: same f32 operations, same
 * order, fewer of them.
 *
 * State is serialized bytes (numbers verbatim, arrays as count +
 * packed floats). Since v0.45 the state may contain arrays, whose
 * length can differ from the initial state's (a growing scan) and
 * from step to step, so initial_len (part of the key) and
 * state_len (the stored state's size) are separate, and lookup
 * hands back a malloc'd copy of the state bytes for the caller to
 * deserialize and free -- the caller cannot size a buffer for a
 * state it has not seen yet. Captured parameters may likewise be
 * arrays; their bytes are part of key_data exactly as numbers are.
 * Disk format DCCSIM2 stores both lengths; DCCSIM1 files (numeric
 * state, initial_len == state_len) are still read.
 */

typedef struct SimEntry {
    char *key_id;
    unsigned char *key_data;
    long long key_len;
    unsigned char *initial;
    long long initial_len;
    unsigned char *state;
    long long state_len;
    long long step;
    struct SimEntry *next;
} SimEntry;

static SimEntry *sim_entries = NULL;
static int sim_no_cache = 0;   /* --no-sim-cache */
static int sim_stats_flag = 0; /* --sim-stats */
static long long sim_folds = 0;
static long long sim_recomputed = 0;
static long long sim_hits = 0;
static long long sim_misses = 0;
static long long sim_stores = 0;

static int sim_cache_enabled(void) {
    if (sim_no_cache) return 0;
    const char *env = getenv("DCC_SIM_CACHE");
    return !(env && strcmp(env, "off") == 0);
}

static long long sim_target_steps(float count) {
    if (!(count > 0.0f)) return 0;
    /* fold range semantics: iterations = ceil(count) for count > 0;
       the epsilon keeps an integral count that arrived as 2399.9998
       from rounding up to an extra step */
    return (long long)ceil((double)count - 1e-6);
}

static int sim_key_eq(const SimEntry *e, const char *key_id,
                      const void *key_data, long long key_len,
                      const void *initial, long long initial_len) {
    return e->initial_len == initial_len && e->key_len == key_len &&
           strcmp(e->key_id, key_id) == 0 &&
           (key_len == 0 ||
            memcmp(e->key_data, key_data, (size_t)key_len) == 0) &&
           memcmp(e->initial, initial, (size_t)initial_len) == 0;
}

static void sim_memory_put(const char *key_id, const void *key_data,
                           long long key_len, const void *initial,
                           long long initial_len, const void *state,
                           long long state_len, long long step) {
    for (SimEntry *e = sim_entries; e; e = e->next) {
        if (e->step == step &&
            sim_key_eq(e, key_id, key_data, key_len, initial,
                       initial_len)) {
            if (e->state_len != state_len) {
                free(e->state);
                e->state = xmalloc((size_t)state_len);
                e->state_len = state_len;
            }
            memcpy(e->state, state, (size_t)state_len);
            return;
        }
    }
    SimEntry *e = xmalloc(sizeof(SimEntry));
    e->key_id = strdup(key_id);
    e->key_len = key_len;
    e->key_data = xmalloc((size_t)(key_len ? key_len : 1));
    if (key_len) memcpy(e->key_data, key_data, (size_t)key_len);
    e->initial_len = initial_len;
    e->initial = xmalloc((size_t)initial_len);
    memcpy(e->initial, initial, (size_t)initial_len);
    e->state_len = state_len;
    e->state = xmalloc((size_t)state_len);
    memcpy(e->state, state, (size_t)state_len);
    e->step = step;
    e->next = sim_entries;
    sim_entries = e;
}

static unsigned long long sim_hash(const char *key_id,
                                   const void *key_data, long long key_len,
                                   const void *initial,
                                   long long initial_len) {
    unsigned long long h = 1469598103934665603ULL; /* FNV-1a 64 */
    const unsigned char *p;
    for (p = (const unsigned char *)key_id; *p; p++) {
        h ^= *p;
        h *= 1099511628211ULL;
    }
    p = key_data;
    for (long long i = 0; i < key_len; i++) {
        h ^= p[i];
        h *= 1099511628211ULL;
    }
    p = initial;
    for (long long i = 0; i < initial_len; i++) {
        h ^= p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

static const char *sim_cache_dir(void) {
    const char *env = getenv("DCC_SIM_CACHE_DIR");
    return (env && *env) ? env : "build/sim-cache";
}

static void sim_mkdirs(const char *dir) {
    char buf[1024];
    size_t len = strlen(dir);
    if (len >= sizeof(buf)) return;
    memcpy(buf, dir, len + 1);
    for (size_t i = 1; i < len; i++) {
        if (buf[i] == '/') {
            buf[i] = '\0';
            mkdir(buf, 0777);
            buf[i] = '/';
        }
    }
    mkdir(buf, 0777);
}

static void sim_disk_path(char *buf, size_t cap, unsigned long long hash,
                          long long step) {
    snprintf(buf, cap, "%s/%016llx-%lld.bin", sim_cache_dir(), hash, step);
}

/* File format v2: magic, hash, step, initial_len, state_len,
 * key_id_len, key_len, then key_id, key_data, initial, state.
 * v1 lacks initial_len (it equals state_len). The exact key
 * material is stored and verified on load, so a hash collision
 * cannot resume from a wrong state. On success *state_out is a
 * malloc'd copy of the state bytes (caller frees). */
static int sim_disk_load(const char *key_id, const void *key_data,
                         long long key_len, const void *initial,
                         long long initial_len, unsigned char **state_out,
                         long long *state_len_out, long long step) {
    char path[1200];
    unsigned long long hash =
        sim_hash(key_id, key_data, key_len, initial, initial_len);
    sim_disk_path(path, sizeof(path), hash, step);
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    char magic[8];
    unsigned long long file_hash;
    long long file_step, file_initial_len, file_state_len;
    long long file_key_id_len, file_key_len;
    int version = 0;
    if (fread(magic, 1, 8, f) == 8) {
        if (memcmp(magic, "DCCSIM2\0", 8) == 0) version = 2;
        else if (memcmp(magic, "DCCSIM1\0", 8) == 0) version = 1;
    }
    int ok = version != 0 &&
             fread(&file_hash, 8, 1, f) == 1 && file_hash == hash &&
             fread(&file_step, 8, 1, f) == 1 && file_step == step;
    if (ok && version == 2)
        ok = fread(&file_initial_len, 8, 1, f) == 1;
    if (ok)
        ok = fread(&file_state_len, 8, 1, f) == 1 &&
             fread(&file_key_id_len, 8, 1, f) == 1 &&
             file_key_id_len == (long long)strlen(key_id) &&
             fread(&file_key_len, 8, 1, f) == 1 &&
             file_key_len == key_len && file_state_len >= 0 &&
             file_key_id_len >= 0;
    if (ok && version == 1)
        file_initial_len = file_state_len;
    if (ok)
        ok = file_initial_len == initial_len;
    if (ok) {
        long long head = file_key_id_len + key_len + initial_len;
        char *buf = xmalloc((size_t)(head + file_state_len + 1));
        ok = fread(buf, 1, (size_t)(head + file_state_len), f) ==
                 (size_t)(head + file_state_len) &&
             memcmp(buf, key_id, (size_t)file_key_id_len) == 0 &&
             (key_len == 0 ||
              memcmp(buf + file_key_id_len, key_data,
                     (size_t)key_len) == 0) &&
             memcmp(buf + file_key_id_len + key_len, initial,
                    (size_t)initial_len) == 0;
        if (ok) {
            *state_out = xmalloc((size_t)(file_state_len
                                              ? file_state_len
                                              : 1));
            memcpy(*state_out, buf + head, (size_t)file_state_len);
            *state_len_out = file_state_len;
        }
        free(buf);
    }
    fclose(f);
    return ok;
}

static void sim_disk_store(const char *key_id, const void *key_data,
                           long long key_len, const void *initial,
                           long long initial_len, const void *state,
                           long long state_len, long long step) {
    sim_mkdirs(sim_cache_dir());
    unsigned long long hash =
        sim_hash(key_id, key_data, key_len, initial, initial_len);
    char path[1200], tmp[1240];
    sim_disk_path(path, sizeof(path), hash, step);
    snprintf(tmp, sizeof(tmp), "%s.tmp%ld", path, (long)getpid());
    FILE *f = fopen(tmp, "wb");
    if (!f) return;
    long long key_id_len = (long long)strlen(key_id);
    fwrite("DCCSIM2\0", 1, 8, f);
    fwrite(&hash, 8, 1, f);
    fwrite(&step, 8, 1, f);
    fwrite(&initial_len, 8, 1, f);
    fwrite(&state_len, 8, 1, f);
    fwrite(&key_id_len, 8, 1, f);
    fwrite(&key_len, 8, 1, f);
    fwrite(key_id, 1, (size_t)key_id_len, f);
    if (key_len) fwrite(key_data, 1, (size_t)key_len, f);
    fwrite(initial, 1, (size_t)initial_len, f);
    fwrite(state, 1, (size_t)state_len, f);
    if (fclose(f) == 0)
        rename(tmp, path);
    else
        remove(tmp);
}

/* Returns the step to resume from (0 = start over). On a hit
 * *state_out / *state_len_out receive a malloc'd copy of the
 * state bytes at that step; on a miss they are NULL / 0 and the
 * caller deserializes the initial state instead. */
long long rt_sim_cache_lookup(const char *key_id, const void *key_data,
                              long long key_len, const void *initial,
                              long long initial_len,
                              unsigned char **state_out,
                              long long *state_len_out,
                              float target_count, long long interval) {
    *state_out = NULL;
    *state_len_out = 0;
    if (!sim_cache_enabled()) return 0;
    long long target = sim_target_steps(target_count);
    long long best = 0;
    const SimEntry *best_entry = NULL;
    for (SimEntry *e = sim_entries; e; e = e->next) {
        if (e->step > best && e->step <= target &&
            sim_key_eq(e, key_id, key_data, key_len, initial,
                       initial_len)) {
            best = e->step;
            best_entry = e;
        }
    }
    /* disk: probe interval multiples downward from the target */
    if (interval > 0) {
        for (long long cand = (target / interval) * interval;
             cand > best; cand -= interval) {
            if (sim_disk_load(key_id, key_data, key_len, initial,
                              initial_len, state_out, state_len_out,
                              cand)) {
                sim_memory_put(key_id, key_data, key_len, initial,
                               initial_len, *state_out, *state_len_out,
                               cand);
                sim_hits++;
                return cand;
            }
        }
    }
    if (best > 0) {
        *state_out = xmalloc((size_t)best_entry->state_len);
        memcpy(*state_out, best_entry->state,
               (size_t)best_entry->state_len);
        *state_len_out = best_entry->state_len;
        sim_hits++;
    } else {
        sim_misses++;
    }
    return best;
}

void rt_sim_cache_store_maybe(const char *key_id, const void *key_data,
                              long long key_len, const void *initial,
                              long long initial_len, const void *state,
                              long long state_len, float completed_step,
                              long long interval) {
    if (!sim_cache_enabled() || interval <= 0) return;
    long long step = llround((double)completed_step);
    if (step <= 0 || step % interval != 0) return;
    sim_memory_put(key_id, key_data, key_len, initial, initial_len,
                   state, state_len, step);
    sim_disk_store(key_id, key_data, key_len, initial, initial_len,
                   state, state_len, step);
    sim_stores++;
}

void rt_sim_cache_remember(const char *key_id, const void *key_data,
                           long long key_len, const void *initial,
                           long long initial_len, const void *state,
                           long long state_len, float target_count) {
    if (!sim_cache_enabled()) return;
    long long step = sim_target_steps(target_count);
    if (step <= 0) return;
    /* exact final state, memory only: the next frame / a later
       arbitrary-time query in this process resumes from here */
    sim_memory_put(key_id, key_data, key_len, initial, initial_len,
                   state, state_len, step);
}

void rt_sim_record_steps(float target_count, long long start_step) {
    long long target = sim_target_steps(target_count);
    sim_folds++;
    if (target > start_step) sim_recomputed += target - start_step;
}


/* ---- scene parameters (v0.64) ----
 *
 * Declared scene inputs beyond the evaluation time:
 *   scene(t: f32, seat_w: f32 = 0.45 in [0.25, 0.8], steps: i32 = 12)
 * The compiler emits parallel metadata tables (name / type code /
 * default / range; see codegen scene_param_metadata) and reads the
 * current values once at scene entry through rt_param_* by
 * declaration index. Values start at the declared defaults; the
 * host overrides them before evaluation:
 *   CLI:  --param name=value   (repeatable; vec3 as x,y,z;
 *          bool as true/false/1/0) and --list-params, which prints
 *          the metadata and exits without evaluating
 *   host: dcc_param_* / dcc_set_param / dcc_eval below, the
 *          export shape a Wasm playground (v0.63) builds its UI
 *          from -- same metadata, same validation.
 * A supplied value outside the declared range, of the wrong shape,
 * or for an undeclared name is an error, never a silent clamp
 * (the array-index rule): the range is a UI hint and a validation
 * bound, and semantic validity beyond it stays with require /
 * assert inside the scene. Type codes: 0 f32, 1 i32, 2 bool,
 * 3 vec3. Values are stored as 3 doubles per parameter (bool as
 * 0/1); i32 defaults/values are exact in double. */
extern const int rt_scene_param_count;
extern const char *const rt_scene_param_names[];
extern const int rt_scene_param_types[];
extern const double rt_scene_param_defaults[];
extern const double rt_scene_param_range_lo[];
extern const double rt_scene_param_range_hi[];
extern const int rt_scene_param_has_range[];

static double *param_values = NULL; /* 3 doubles per parameter */

static void params_init(void) {
    if (param_values || rt_scene_param_count == 0) return;
    param_values = malloc(sizeof(double) * 3
                          * (size_t)rt_scene_param_count);
    for (int i = 0; i < 3 * rt_scene_param_count; i++)
        param_values[i] = rt_scene_param_defaults[i];
}

float rt_param_f32(int index) {
    params_init();
    return (float)param_values[3 * index];
}

int rt_param_i32(int index) {
    params_init();
    return (int)param_values[3 * index];
}

int rt_param_bool(int index) {
    params_init();
    return param_values[3 * index] != 0.0;
}

void rt_param_vec3(int index, float *out) {
    params_init();
    for (int k = 0; k < 3; k++)
        out[k] = (float)param_values[3 * index + k];
}

static const char *param_type_name(int ty) {
    return ty == 0 ? "f32" : ty == 1 ? "i32" : ty == 2 ? "bool"
                                                       : "vec3";
}

static int param_index_of(const char *name) {
    for (int i = 0; i < rt_scene_param_count; i++)
        if (strcmp(rt_scene_param_names[i], name) == 0) return i;
    return -1;
}

/* Validate and store one parameter value. Returns 0 on success,
 * -1 with a message in err (when given) on failure: index out of
 * range, non-finite, bool not 0/1, i32 not integral or outside
 * the i32 range, or outside the declared range. */
static int param_set_checked(int index, double x, double y, double z,
                             char *err, size_t err_cap) {
    if (index < 0 || index >= rt_scene_param_count) {
        if (err) snprintf(err, err_cap, "parameter index %d out of "
                          "range (scene declares %d)", index,
                          rt_scene_param_count);
        return -1;
    }
    const char *name = rt_scene_param_names[index];
    int ty = rt_scene_param_types[index];
    double v[3] = {x, y, z};
    int ncomp = ty == 3 ? 3 : 1;
    for (int k = 0; k < ncomp; k++) {
        if (!isfinite(v[k])) {
            if (err) snprintf(err, err_cap,
                              "parameter '%s' value must be finite",
                              name);
            return -1;
        }
    }
    if (ty == 2 && x != 0.0 && x != 1.0) {
        if (err) snprintf(err, err_cap,
                          "parameter '%s' is bool; value must be "
                          "true/false (1/0)", name);
        return -1;
    }
    if (ty == 1 && (x != floor(x) || x < -2147483648.0
                    || x > 2147483647.0)) {
        if (err) snprintf(err, err_cap,
                          "parameter '%s' is i32; value %.9g is not "
                          "an i32 integer", name, x);
        return -1;
    }
    if (rt_scene_param_has_range[index]
        && (x < rt_scene_param_range_lo[index]
            || x > rt_scene_param_range_hi[index])) {
        if (err) snprintf(err, err_cap,
                          "parameter '%s' value %.9g is outside its "
                          "declared range [%.9g, %.9g]", name, x,
                          rt_scene_param_range_lo[index],
                          rt_scene_param_range_hi[index]);
        return -1;
    }
    params_init();
    for (int k = 0; k < 3; k++)
        param_values[3 * index + k] = v[k];
    return 0;
}

/* Parse one --param name=value argument. Returns 0 on success. */
static int param_set_from_string(const char *arg) {
    const char *eq = strchr(arg, '=');
    if (!eq || eq == arg) {
        fprintf(stderr, "--param expects name=value, got '%s'\n", arg);
        return -1;
    }
    char name[128];
    size_t name_len = (size_t)(eq - arg);
    if (name_len >= sizeof(name)) {
        fprintf(stderr, "--param name too long in '%s'\n", arg);
        return -1;
    }
    memcpy(name, arg, name_len);
    name[name_len] = '\0';
    int index = param_index_of(name);
    if (index < 0) {
        fprintf(stderr, "unknown scene parameter '%s'", name);
        if (rt_scene_param_count > 0) {
            fprintf(stderr, " (declared:");
            for (int i = 0; i < rt_scene_param_count; i++)
                fprintf(stderr, " %s", rt_scene_param_names[i]);
            fprintf(stderr, ")");
        } else {
            fprintf(stderr, " (scene declares no parameters)");
        }
        fprintf(stderr, "\n");
        return -1;
    }
    int ty = rt_scene_param_types[index];
    const char *s = eq + 1;
    double v[3] = {0.0, 0.0, 0.0};
    if (ty == 2) {
        if (strcmp(s, "true") == 0 || strcmp(s, "1") == 0)
            v[0] = 1.0;
        else if (strcmp(s, "false") == 0 || strcmp(s, "0") == 0)
            v[0] = 0.0;
        else {
            fprintf(stderr, "parameter '%s' is bool; value must be "
                    "true/false/1/0, got '%s'\n", name, s);
            return -1;
        }
    } else {
        int ncomp = ty == 3 ? 3 : 1;
        for (int k = 0; k < ncomp; k++) {
            char *end = NULL;
            v[k] = strtod(s, &end);
            if (end == s) {
                fprintf(stderr, "parameter '%s' expects a %s value, "
                        "got '%s'\n", name, param_type_name(ty), eq + 1);
                return -1;
            }
            s = end;
            if (k + 1 < ncomp) {
                if (*s != ',') {
                    fprintf(stderr, "parameter '%s' is vec3; value "
                            "must be x,y,z, got '%s'\n", name, eq + 1);
                    return -1;
                }
                s++;
            }
        }
        if (*s != '\0') {
            fprintf(stderr, "parameter '%s' value '%s' has trailing "
                    "characters\n", name, eq + 1);
            return -1;
        }
    }
    char err[256];
    if (param_set_checked(index, v[0], v[1], v[2], err, sizeof(err))
        != 0) {
        fprintf(stderr, "%s\n", err);
        return -1;
    }
    return 0;
}

static void print_params(void) {
    for (int i = 0; i < rt_scene_param_count; i++) {
        int ty = rt_scene_param_types[i];
        printf("param %s %s default ", rt_scene_param_names[i],
               param_type_name(ty));
        if (ty == 2)
            printf("%s", rt_scene_param_defaults[3 * i] != 0.0
                             ? "true" : "false");
        else if (ty == 3)
            printf("%.9g %.9g %.9g", rt_scene_param_defaults[3 * i],
                   rt_scene_param_defaults[3 * i + 1],
                   rt_scene_param_defaults[3 * i + 2]);
        else if (ty == 1)
            printf("%d", (int)rt_scene_param_defaults[3 * i]);
        else
            printf("%.9g", rt_scene_param_defaults[3 * i]);
        if (rt_scene_param_has_range[i]) {
            if (ty == 1)
                printf(" range %d %d",
                       (int)rt_scene_param_range_lo[i],
                       (int)rt_scene_param_range_hi[i]);
            else
                printf(" range %.9g %.9g",
                       rt_scene_param_range_lo[i],
                       rt_scene_param_range_hi[i]);
        }
        printf("\n");
    }
}

/* Host export surface (v0.64): the parameter entrance a Wasm
 * playground / plugin host uses instead of argv. Metadata reads
 * are pure; dcc_set_param validates exactly like --param;
 * dcc_eval evaluates once at time t with the current parameter
 * values, resetting per-evaluation state (assert/require counts,
 * emitted records, arena generation) so a host can re-evaluate
 * after changing a parameter. Output still goes to stdout
 * (host_write in the Wasm shim); structured output is a separate
 * decision (DESIGN v0.63). Returns 0, or 1 if an assert/require
 * failed during this evaluation. */
int dcc_param_count(void) { return rt_scene_param_count; }

const char *dcc_param_name(int index) {
    if (index < 0 || index >= rt_scene_param_count) return NULL;
    return rt_scene_param_names[index];
}

int dcc_param_type(int index) {
    if (index < 0 || index >= rt_scene_param_count) return -1;
    return rt_scene_param_types[index];
}

double dcc_param_default(int index, int component) {
    if (index < 0 || index >= rt_scene_param_count
        || component < 0 || component > 2)
        return 0.0;
    return rt_scene_param_defaults[3 * index + component];
}

int dcc_param_has_range(int index) {
    if (index < 0 || index >= rt_scene_param_count) return 0;
    return rt_scene_param_has_range[index];
}

double dcc_param_range_lo(int index) {
    if (index < 0 || index >= rt_scene_param_count) return 0.0;
    return rt_scene_param_range_lo[index];
}

double dcc_param_range_hi(int index) {
    if (index < 0 || index >= rt_scene_param_count) return 0.0;
    return rt_scene_param_range_hi[index];
}

int dcc_set_param(int index, double x, double y, double z) {
    return param_set_checked(index, x, y, z, NULL, 0);
}

void dcc_set_values_only(int on) { values_only = on ? 1 : 0; }

int dcc_eval(double t) {
    assert_failures = 0;
    require_site_count = 0;
    emitted_count = 0;
    emitted_instance_faces = 0;
    emitted_instanced_prototypes = 0;
    emitted_notes_count = 0;
    emitted_splats = 0;
    emitted_geometries = 0;
    emitted_geometry_verts = 0;
    emitted_geometry_faces = 0;
    emitted_geometry_path_count = 0;
    emitted_geometry_unpathed_faces = 0;
    scene_eval((float)t);
    arena_frame_reset();
    return assert_failures ? 1 : 0;
}

#ifdef DCC_DIRECT_V1
__attribute__((export_name("dcc_eval_direct_v1")))
int dcc_eval_direct_v1(double t) {
    direct_output = 1;
    int status = dcc_eval(t);
    direct_output = 0;
    return status;
}
#endif

/* Batch evaluation (v1.34): --batch keeps one process alive for
 * many evaluations. Protocol on stdin/stdout, one request per
 * line: whitespace-separated name=value parameter assignments
 * (an empty line evaluates with the startup values -- declared
 * defaults plus any --param given on the command line, which
 * are restored before every request so candidates cannot leak
 * into each other), or "quit". Each response is the evaluation's
 * normal output lines followed by "batch-end <rc>" (rc as
 * dcc_eval: 0, or 1 when an assert/require failed; 2 when a
 * parameter assignment was rejected, with the reason on stderr
 * and no evaluation). stdout is flushed after every response,
 * so a host can pipeline a candidate list and read responses as
 * they complete. This is the same re-evaluation dcc_eval gives
 * a plugin/Wasm host, exposed to a subprocess host (the numeric
 * search) so it stops paying process startup per candidate.
 * A runtime error inside an evaluation still exits the process
 * (the error paths call exit(1)); the host sees EOF without a
 * batch-end line and can restart -- the search does exactly
 * that and records the candidate as an evaluation error, same
 * as the one-process-per-candidate form. */
static int run_batch(double t, int summary) {
    params_init();
    size_t nbytes = sizeof(double) * 3
        * (size_t)(rt_scene_param_count > 0
                       ? rt_scene_param_count : 1);
    double *startup = malloc(nbytes);
    if (param_values) memcpy(startup, param_values, nbytes);
    char line[8192];
    while (fgets(line, sizeof(line), stdin)) {
        /* strip trailing newline; a line that fills the buffer
         * without one is over-long and rejected as a whole */
        size_t len = strlen(line);
        if (len == sizeof(line) - 1 && line[len - 1] != '\n') {
            /* buffer filled without a newline: either the line
             * fits exactly (next char is newline/EOF) or it is
             * over-long and rejected as a whole */
            char c;
            if (fread(&c, 1, 1, stdin) == 1 && c != '\n') {
                while (fread(&c, 1, 1, stdin) == 1 && c != '\n') {}
                fprintf(stderr, "batch request line too long\n");
                printf("batch-end 2\n");
                fflush(stdout);
                continue;
            }
        }
        while (len > 0 && (line[len - 1] == '\n'
                           || line[len - 1] == '\r'))
            line[--len] = '\0';
        if (strcmp(line, "quit") == 0) break;
        if (param_values) memcpy(param_values, startup, nbytes);
        int rejected = 0;
        char *p = line;
        while (*p) {
            while (*p == ' ' || *p == '\t') p++;
            if (!*p) break;
            char *tok = p;
            while (*p && *p != ' ' && *p != '\t') p++;
            if (*p) *p++ = '\0';
            if (param_set_from_string(tok) != 0) {
                rejected = 1;
                break;
            }
        }
        if (rejected) {
            printf("batch-end 2\n");
            fflush(stdout);
            continue;
        }
        int rc = dcc_eval(t);
        if (summary) print_summary();
        printf("batch-end %d\n", rc);
        fflush(stdout);
    }
    free(startup);
    return 0;
}

int main(int argc, char **argv) {
    double t0 = 0.0, dt = 0.0;
    long frames = 1;
    int summary = 0;
    int arena_stats = 0;
    int list_params = 0;
    int batch = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--param") == 0 && i + 1 < argc) {
            if (param_set_from_string(argv[++i]) != 0) return 2;
        } else if (strcmp(argv[i], "--list-params") == 0) {
            list_params = 1;
        } else if (strcmp(argv[i], "--time") == 0 && i + 1 < argc) {
            t0 = strtod(argv[++i], NULL);
        } else if (strcmp(argv[i], "--frames") == 0 && i + 1 < argc) {
            frames = strtol(argv[++i], NULL, 10);
        } else if (strcmp(argv[i], "--dt") == 0 && i + 1 < argc) {
            dt = strtod(argv[++i], NULL);
        } else if (strcmp(argv[i], "--summary") == 0) {
            summary = 1;
        } else if (strcmp(argv[i], "--values-only") == 0) {
            values_only = 1;
        } else if (strcmp(argv[i], "--batch") == 0) {
            batch = 1;
        } else if (strcmp(argv[i], "--sim-stats") == 0) {
            sim_stats_flag = 1;
        } else if (strcmp(argv[i], "--no-sim-cache") == 0) {
            sim_no_cache = 1;
        } else if (strcmp(argv[i], "--arena-stats") == 0) {
            arena_stats = 1;
        } else {
            fprintf(stderr,
                    "usage: %s [--time <t>] [--frames <n> --dt <dt>] "
                    "[--param name=value]... [--list-params] "
                    "[--summary] [--values-only] [--batch] "
                    "[--sim-stats] "
                    "[--no-sim-cache] [--arena-stats]\n",
                    argv[0]);
            return 2;
        }
    }
    if (list_params) {
        print_params();
        return 0;
    }
    if (frames < 1) {
        fprintf(stderr, "--frames must be >= 1\n");
        return 2;
    }
    if (batch) return run_batch(t0, summary);
    for (long f = 0; f < frames; f++) {
        double t = t0 + (double)f * dt;
        if (frames > 1)
            printf("frame %ld t=%.9g\n", f, t);
        emitted_count = 0;
        emitted_instance_faces = 0;
        emitted_instanced_prototypes = 0;
        emitted_notes_count = 0;
        emitted_splats = 0;
        emitted_geometries = 0;
        emitted_geometry_verts = 0;
        emitted_geometry_faces = 0;
        emitted_geometry_path_count = 0;
        emitted_geometry_unpathed_faces = 0;
        scene_eval((float)t);
        if (summary)
            print_summary();
        /* frame generation ends: arena values are dead once the
         * frame (and its summary) is printed (v0.45) */
        arena_frame_reset();
    }
    if (sim_stats_flag)
        fprintf(stderr,
                "sim_stats folds=%lld recomputed_steps=%lld "
                "cache_hits=%lld cache_misses=%lld "
                "checkpoint_stores=%lld\n",
                sim_folds, sim_recomputed, sim_hits, sim_misses,
                sim_stores);
    if (arena_stats)
        fprintf(stderr,
                "arena_stats peak_live_bytes=%zu block_bytes=%zu\n",
                arena_peak, arena_block_bytes);
    return assert_failures ? 1 : 0;
}
