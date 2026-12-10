/* Runtime for the llvm-dcc prototype.
 *
 * The generated scene_eval() calls these functions. Output format is
 * line-oriented and machine-readable so tests (and an LLM) can verify
 * numeric results:
 *   instance [name] <16 floats, column-major>
 *   output f32 <v> | output bool <0|1> | output vec3 <x y z>
 *   output mat4 <16 floats>
 *   assert ok ["label" | line=<n>]
 *   assert FAIL ["label" | line=<n>] [: <lhs> <op> <rhs> is false]
 * Exit code is nonzero if any assert failed.
 *
 * Instances values (v0.2): immutable lists of (shape name, mat4) passed
 * by value through compounds. Merge/transform allocate new lists; nothing
 * is ever freed (arena style -- evaluation is one-shot and deterministic).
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
 * --summary (v0.7): after each frame, print a compact outliner view of
 * the emitted instances instead of relying on the full instance list:
 *   summary instances <n>
 *   summary shape <name> <count>     (first-appearance order)
 *   summary bounds_min <x y z>
 *   summary bounds_max <x y z>
 */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void scene_eval(float t);

static int assert_failures = 0;

static void print_mat(const float *m) {
    for (int i = 0; i < 16; i++) {
        printf("%s%.9g", i ? " " : "", (double)m[i]);
    }
}

/* ---- emitted-instance record (for --summary) ---- */

typedef struct {
    const char *shape; /* NULL for unnamed */
    float m[16];
} Emitted;

static Emitted *emitted = NULL;
static int emitted_count = 0;
static int emitted_cap = 0;

static void record_emitted(const char *name, const float *m) {
    if (emitted_count == emitted_cap) {
        emitted_cap = emitted_cap ? emitted_cap * 2 : 64;
        emitted = realloc(emitted, sizeof(Emitted) * (size_t)emitted_cap);
    }
    emitted[emitted_count].shape = name;
    memcpy(emitted[emitted_count].m, m, sizeof(float) * 16);
    emitted_count++;
}

void rt_instance(const char *name, const float *m) {
    printf("instance");
    if (name) printf(" %s", name);
    printf(" ");
    print_mat(m);
    printf("\n");
    record_emitted(name, m);
}

void rt_output_f32(float v) { printf("output f32 %.9g\n", (double)v); }
void rt_output_bool(int v) { printf("output bool %d\n", v ? 1 : 0); }
void rt_output_vec3(float x, float y, float z) {
    printf("output vec3 %.9g %.9g %.9g\n", (double)x, (double)y, (double)z);
}
void rt_output_mat4(const float *m) {
    printf("output mat4 ");
    print_mat(m);
    printf("\n");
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

/* ---- instances values ---- */

typedef struct {
    const char *shape;
    float m[16];
} RtInst;

typedef struct {
    int count;
    RtInst *items;
} RtInstances;

static RtInstances *instances_alloc(int count) {
    RtInstances *r = malloc(sizeof(RtInstances));
    r->count = count;
    r->items = count ? malloc(sizeof(RtInst) * (size_t)count) : NULL;
    return r;
}

RtInstances *rt_instances_empty(void) { return instances_alloc(0); }

RtInstances *rt_instances_one(const char *shape, const float *m) {
    RtInstances *r = instances_alloc(1);
    r->items[0].shape = shape;
    memcpy(r->items[0].m, m, sizeof(float) * 16);
    return r;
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
        r->items[i].shape = a->items[i].shape;
        mat4_mul(m, a->items[i].m, r->items[i].m);
    }
    return r;
}

float rt_instances_count(RtInstances *a) { return (float)a->count; }

void rt_instances_emit(RtInstances *a) {
    for (int i = 0; i < a->count; i++)
        rt_instance(a->items[i].shape, a->items[i].m);
}

/* ---- queries (v0.7) ---- */

/* Subset of a whose shape name equals `shape` (order preserved).
 * A name that does not occur yields the empty set -- a valid answer,
 * not an error. */
RtInstances *rt_instances_filter(RtInstances *a, const char *shape) {
    int n = 0;
    for (int i = 0; i < a->count; i++)
        if (strcmp(a->items[i].shape, shape) == 0) n++;
    RtInstances *r = instances_alloc(n);
    int j = 0;
    for (int i = 0; i < a->count; i++)
        if (strcmp(a->items[i].shape, shape) == 0)
            r->items[j++] = a->items[i];
    return r;
}

float rt_instances_count_shape(RtInstances *a, const char *shape) {
    int n = 0;
    for (int i = 0; i < a->count; i++)
        if (strcmp(a->items[i].shape, shape) == 0) n++;
    return (float)n;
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


/* ---- splats values (v0.10): procedural 3D Gaussians ---- */

typedef struct {
    float pos[3];
    float cov[6]; /* xx xy xz yy yz zz */
    float opacity;
    float color[3];
} RtSplat;

typedef struct {
    int count;
    RtSplat *items;
} RtSplats;

static RtSplats *splats_alloc(int count) {
    RtSplats *r = malloc(sizeof(RtSplats));
    r->count = count;
    r->items = count ? malloc(sizeof(RtSplat) * (size_t)count) : NULL;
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
    for (int i = 0; i < a->count; i++) {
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
    if (emitted_splats > 0) {
        printf("summary splats %d\n", emitted_splats);
        printf("summary splat_bounds_min %.9g %.9g %.9g\n",
               (double)splat_mn[0], (double)splat_mn[1],
               (double)splat_mn[2]);
        printf("summary splat_bounds_max %.9g %.9g %.9g\n",
               (double)splat_mx[0], (double)splat_mx[1],
               (double)splat_mx[2]);
    }
}

int main(int argc, char **argv) {
    double t0 = 0.0, dt = 0.0;
    long frames = 1;
    int summary = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--time") == 0 && i + 1 < argc) {
            t0 = strtod(argv[++i], NULL);
        } else if (strcmp(argv[i], "--frames") == 0 && i + 1 < argc) {
            frames = strtol(argv[++i], NULL, 10);
        } else if (strcmp(argv[i], "--dt") == 0 && i + 1 < argc) {
            dt = strtod(argv[++i], NULL);
        } else if (strcmp(argv[i], "--summary") == 0) {
            summary = 1;
        } else {
            fprintf(stderr,
                    "usage: %s [--time <t>] [--frames <n> --dt <dt>] "
                    "[--summary]\n",
                    argv[0]);
            return 2;
        }
    }
    if (frames < 1) {
        fprintf(stderr, "--frames must be >= 1\n");
        return 2;
    }
    for (long f = 0; f < frames; f++) {
        double t = t0 + (double)f * dt;
        if (frames > 1)
            printf("frame %ld t=%.9g\n", f, t);
        emitted_count = 0;
        emitted_splats = 0;
        scene_eval((float)t);
        if (summary)
            print_summary();
    }
    return assert_failures ? 1 : 0;
}
