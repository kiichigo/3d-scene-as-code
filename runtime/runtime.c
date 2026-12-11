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
 * Geometry (v0.12): indexed triangle meshes as a value type,
 * parallel to instances/splats. Generation operations (primitives,
 * lathe bands, sweeps, extrusions) compose as values; normals are
 * derived by preview/exporters, not stored. Emitted as a
 * "geometry <name> <vcount> <fcount>" header followed by vertex and
 * face lines. See the geometry section below for the full design.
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
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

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

/* ---- geometry values (v0.12): indexed triangle meshes ----
 *
 * A geometry value is an immutable indexed triangle mesh: vertex
 * positions + face indices (counter-clockwise seen from outside).
 * Normals are NOT stored; preview/exporters derive them (flat or
 * vertex-averaged), so there is one less attribute to keep
 * consistent under merge/transform. No other attributes yet.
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
 *   vertex <x> <y> <z>          (one per vertex)
 *   face <a> <b> <c>            (one per face, 0-based indices)
 */

typedef struct {
    int vcount;
    int fcount;
    float *verts; /* 3 * vcount */
    int *faces;   /* 3 * fcount */
} RtGeometry;

static RtGeometry *geometry_alloc(int vcount, int fcount) {
    RtGeometry *g = malloc(sizeof(RtGeometry));
    g->vcount = vcount;
    g->fcount = fcount;
    g->verts = vcount ? malloc(sizeof(float) * 3 * (size_t)vcount) : NULL;
    g->faces = fcount ? malloc(sizeof(int) * 3 * (size_t)fcount) : NULL;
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
    RtGeometry *g = geometry_alloc(a->vcount + b->vcount,
                                   a->fcount + b->fcount);
    if (a->vcount)
        memcpy(g->verts, a->verts, sizeof(float) * 3 * (size_t)a->vcount);
    if (b->vcount)
        memcpy(g->verts + 3 * a->vcount, b->verts,
               sizeof(float) * 3 * (size_t)b->vcount);
    if (a->fcount)
        memcpy(g->faces, a->faces, sizeof(int) * 3 * (size_t)a->fcount);
    for (int i = 0; i < 3 * b->fcount; i++)
        g->faces[3 * a->fcount + i] = b->faces[i] + a->vcount;
    return g;
}

RtGeometry *rt_geometry_transform(const float *m, RtGeometry *a) {
    RtGeometry *g = geometry_alloc(a->vcount, a->fcount);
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
    return g;
}

float rt_geometry_vertex_count(RtGeometry *a) { return (float)a->vcount; }
float rt_geometry_face_count(RtGeometry *a) { return (float)a->fcount; }

void rt_geometry_bounds(RtGeometry *a, float *mn, float *mx) {
    bounds_init(mn, mx);
    for (int i = 0; i < a->vcount; i++)
        for (int axis = 0; axis < 3; axis++) {
            float v = a->verts[3 * i + axis];
            if (v < mn[axis]) mn[axis] = v;
            if (v > mx[axis]) mx[axis] = v;
        }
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
    for (int i = 0; i < a->vcount;) {
        int j = i;
        int id = gb_vertex(&b, a->verts[3 * keys[i].idx],
                           a->verts[3 * keys[i].idx + 1],
                           a->verts[3 * keys[i].idx + 2]);
        while (j < a->vcount &&
               memcmp(keys[j].q, keys[i].q, sizeof(keys[i].q)) == 0) {
            remap[keys[j].idx] = id;
            j++;
        }
        i = j;
    }
    for (int i = 0; i < a->fcount; i++) {
        int x = remap[a->faces[3 * i]];
        int y = remap[a->faces[3 * i + 1]];
        int z = remap[a->faces[3 * i + 2]];
        if (x != y && y != z && z != x)
            gb_face(&b, x, y, z);
    }
    free(keys);
    free(remap);
    return gb_finish(&b);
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
        gb_vertex(b, r * cosf(a), y, r * sinf(a));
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

RtGeometry *rt_geometry_sphere(float radius, float segments, float rings) {
    int seg = seg_count(segments, 3);
    int rng = seg_count(rings, 2);
    GeomBuilder b = {0};
    int bottom_pole = gb_vertex(&b, 0.0f, -radius, 0.0f);
    int first_ring = -1, prev_ring = -1;
    for (int j = 1; j < rng; j++) {
        float phi = -1.5707963267948966f +
                    3.141592653589793f * (float)j / (float)rng;
        int ring = gb_ring(&b, radius * cosf(phi), radius * sinf(phi), seg);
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
            float rr = path_radius + tube_radius * cosf(v);
            gb_vertex(&b, rr * cosf(u), tube_radius * sinf(v),
                      rr * sinf(u));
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
        float ct = cosf(t), st = sinf(t);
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
            float cp = cosf(phi), sp = sinf(phi);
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
        gb_vertex(&b, radii[i] * cosf(a), -height * 0.5f,
                  radii[i] * sinf(a));
    }
    int top = b.vcount;
    for (int i = 0; i < n; i++) {
        float a = 6.283185307179586f * (float)i / (float)n;
        gb_vertex(&b, radii[i] * cosf(a), height * 0.5f,
                  radii[i] * sinf(a));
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

/* Emitted-geometry record (for --summary): totals + bounds. */
static int emitted_geometries = 0;
static long long emitted_geometry_verts = 0;
static long long emitted_geometry_faces = 0;
static float geometry_mn[3], geometry_mx[3];

void rt_geometry_emit(RtGeometry *a, const char *name) {
    printf("geometry %s %d %d\n", name ? name : "(none)",
           a->vcount, a->fcount);
    for (int i = 0; i < a->vcount; i++)
        printf("vertex %.9g %.9g %.9g\n",
               (double)a->verts[3 * i], (double)a->verts[3 * i + 1],
               (double)a->verts[3 * i + 2]);
    for (int i = 0; i < a->fcount; i++)
        printf("face %d %d %d\n", a->faces[3 * i],
               a->faces[3 * i + 1], a->faces[3 * i + 2]);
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
    emitted_geometries++;
    emitted_geometry_verts += a->vcount;
    emitted_geometry_faces += a->fcount;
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
}

/* ---- simulation checkpoint cache (v0.11) ----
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
 */

typedef struct SimEntry {
    char *key_id;
    unsigned char *key_data;
    long long key_len;
    unsigned char *initial;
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
                      const void *initial, long long state_len) {
    return e->state_len == state_len && e->key_len == key_len &&
           strcmp(e->key_id, key_id) == 0 &&
           (key_len == 0 || memcmp(e->key_data, key_data, (size_t)key_len) == 0) &&
           memcmp(e->initial, initial, (size_t)state_len) == 0;
}

static void sim_memory_put(const char *key_id, const void *key_data,
                           long long key_len, const void *initial,
                           const void *state, long long state_len,
                           long long step) {
    for (SimEntry *e = sim_entries; e; e = e->next) {
        if (e->step == step &&
            sim_key_eq(e, key_id, key_data, key_len, initial, state_len)) {
            memcpy(e->state, state, (size_t)state_len);
            return;
        }
    }
    SimEntry *e = malloc(sizeof(SimEntry));
    e->key_id = strdup(key_id);
    e->key_len = key_len;
    e->key_data = malloc((size_t)(key_len ? key_len : 1));
    if (key_len) memcpy(e->key_data, key_data, (size_t)key_len);
    e->initial = malloc((size_t)state_len);
    memcpy(e->initial, initial, (size_t)state_len);
    e->state = malloc((size_t)state_len);
    memcpy(e->state, state, (size_t)state_len);
    e->state_len = state_len;
    e->step = step;
    e->next = sim_entries;
    sim_entries = e;
}

static unsigned long long sim_hash(const char *key_id,
                                   const void *key_data, long long key_len,
                                   const void *initial,
                                   long long state_len) {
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
    for (long long i = 0; i < state_len; i++) {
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

/* File format: magic, hash, step, state_len, key_id_len, key_len,
 * then key_id, key_data, initial, state. The exact key material is
 * stored and verified on load, so a hash collision cannot resume
 * from a wrong state. */
static int sim_disk_load(const char *key_id, const void *key_data,
                         long long key_len, const void *initial,
                         void *state, long long state_len, long long step) {
    char path[1200];
    unsigned long long hash =
        sim_hash(key_id, key_data, key_len, initial, state_len);
    sim_disk_path(path, sizeof(path), hash, step);
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    char magic[8];
    unsigned long long file_hash;
    long long file_step, file_state_len, file_key_id_len, file_key_len;
    int ok = fread(magic, 1, 8, f) == 8 &&
             memcmp(magic, "DCCSIM1\0", 8) == 0 &&
             fread(&file_hash, 8, 1, f) == 1 && file_hash == hash &&
             fread(&file_step, 8, 1, f) == 1 && file_step == step &&
             fread(&file_state_len, 8, 1, f) == 1 &&
             file_state_len == state_len &&
             fread(&file_key_id_len, 8, 1, f) == 1 &&
             file_key_id_len == (long long)strlen(key_id) &&
             fread(&file_key_len, 8, 1, f) == 1 && file_key_len == key_len;
    if (ok) {
        char *buf = malloc((size_t)(file_key_id_len + key_len +
                                    2 * state_len + 1));
        ok = fread(buf, 1,
                   (size_t)(file_key_id_len + key_len + 2 * state_len),
                   f) == (size_t)(file_key_id_len + key_len + 2 * state_len) &&
             memcmp(buf, key_id, (size_t)file_key_id_len) == 0 &&
             (key_len == 0 ||
              memcmp(buf + file_key_id_len, key_data, (size_t)key_len) == 0) &&
             memcmp(buf + file_key_id_len + key_len, initial,
                    (size_t)state_len) == 0;
        if (ok)
            memcpy(state, buf + file_key_id_len + key_len + state_len,
                   (size_t)state_len);
        free(buf);
    }
    fclose(f);
    return ok;
}

static void sim_disk_store(const char *key_id, const void *key_data,
                           long long key_len, const void *initial,
                           const void *state, long long state_len,
                           long long step) {
    sim_mkdirs(sim_cache_dir());
    unsigned long long hash =
        sim_hash(key_id, key_data, key_len, initial, state_len);
    char path[1200], tmp[1240];
    sim_disk_path(path, sizeof(path), hash, step);
    snprintf(tmp, sizeof(tmp), "%s.tmp%ld", path, (long)getpid());
    FILE *f = fopen(tmp, "wb");
    if (!f) return;
    long long key_id_len = (long long)strlen(key_id);
    fwrite("DCCSIM1\0", 1, 8, f);
    fwrite(&hash, 8, 1, f);
    fwrite(&step, 8, 1, f);
    fwrite(&state_len, 8, 1, f);
    fwrite(&key_id_len, 8, 1, f);
    fwrite(&key_len, 8, 1, f);
    fwrite(key_id, 1, (size_t)key_id_len, f);
    if (key_len) fwrite(key_data, 1, (size_t)key_len, f);
    fwrite(initial, 1, (size_t)state_len, f);
    fwrite(state, 1, (size_t)state_len, f);
    if (fclose(f) == 0)
        rename(tmp, path);
    else
        remove(tmp);
}

long long rt_sim_cache_lookup(const char *key_id, const void *key_data,
                              long long key_len, const void *initial,
                              void *state, long long state_len,
                              float target_count, long long interval) {
    if (!sim_cache_enabled()) return 0;
    long long target = sim_target_steps(target_count);
    long long best = 0;
    const unsigned char *best_state = NULL;
    for (SimEntry *e = sim_entries; e; e = e->next) {
        if (e->step > best && e->step <= target &&
            sim_key_eq(e, key_id, key_data, key_len, initial, state_len)) {
            best = e->step;
            best_state = e->state;
        }
    }
    /* disk: probe interval multiples downward from the target */
    if (interval > 0) {
        for (long long cand = (target / interval) * interval;
             cand > best; cand -= interval) {
            if (sim_disk_load(key_id, key_data, key_len, initial, state,
                              state_len, cand)) {
                sim_memory_put(key_id, key_data, key_len, initial, state,
                               state_len, cand);
                sim_hits++;
                return cand;
            }
        }
    }
    if (best > 0) {
        memcpy(state, best_state, (size_t)state_len);
        sim_hits++;
    } else {
        sim_misses++;
    }
    return best;
}

void rt_sim_cache_store_maybe(const char *key_id, const void *key_data,
                              long long key_len, const void *initial,
                              const void *state, long long state_len,
                              float completed_step, long long interval) {
    if (!sim_cache_enabled() || interval <= 0) return;
    long long step = llround((double)completed_step);
    if (step <= 0 || step % interval != 0) return;
    sim_memory_put(key_id, key_data, key_len, initial, state, state_len,
                   step);
    sim_disk_store(key_id, key_data, key_len, initial, state, state_len,
                   step);
    sim_stores++;
}

void rt_sim_cache_remember(const char *key_id, const void *key_data,
                           long long key_len, const void *initial,
                           const void *state, long long state_len,
                           float target_count) {
    if (!sim_cache_enabled()) return;
    long long step = sim_target_steps(target_count);
    if (step <= 0) return;
    /* exact final state, memory only: the next frame / a later
       arbitrary-time query in this process resumes from here */
    sim_memory_put(key_id, key_data, key_len, initial, state, state_len,
                   step);
}

void rt_sim_record_steps(float target_count, long long start_step) {
    long long target = sim_target_steps(target_count);
    sim_folds++;
    if (target > start_step) sim_recomputed += target - start_step;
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
        } else if (strcmp(argv[i], "--sim-stats") == 0) {
            sim_stats_flag = 1;
        } else if (strcmp(argv[i], "--no-sim-cache") == 0) {
            sim_no_cache = 1;
        } else {
            fprintf(stderr,
                    "usage: %s [--time <t>] [--frames <n> --dt <dt>] "
                    "[--summary] [--sim-stats] [--no-sim-cache]\n",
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
        emitted_geometries = 0;
        emitted_geometry_verts = 0;
        emitted_geometry_faces = 0;
        scene_eval((float)t);
        if (summary)
            print_summary();
    }
    if (sim_stats_flag)
        fprintf(stderr,
                "sim_stats folds=%lld recomputed_steps=%lld "
                "cache_hits=%lld cache_misses=%lld "
                "checkpoint_stores=%lld\n",
                sim_folds, sim_recomputed, sim_hits, sim_misses,
                sim_stores);
    return assert_failures ? 1 : 0;
}
