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
        scene_eval((float)t);
        if (summary)
            print_summary();
    }
    return assert_failures ? 1 : 0;
}
