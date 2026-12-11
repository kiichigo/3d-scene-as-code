/* Freestanding libc shim for running a compiled scene as a Wasm
 * module (v0.63 feasibility experiment). No WASI, no Emscripten,
 * no downloads: the module imports exactly two host functions,
 * env.host_write(fd, ptr, len) and env.host_exit(code), and
 * exports main + memory + malloc/free (so the host can build
 * argv). Everything runtime/runtime.c needs from libc is here:
 *
 *   - malloc family over memory.grow (implicit free list)
 *   - printf family with exact %.9g (bignum decimal conversion,
 *     round-half-even, glibc-compatible formatting)
 *   - string/memory functions, qsort, strtod/strtol
 *   - libm: sin/cos/tan/asin/acos/atan2/pow/exp/log computed in
 *     double and rounded to float (glibc libm is ~correctly
 *     rounded for these, so results match bit for bit in the
 *     overwhelmingly common case; see DESIGN v0.63)
 *   - filesystem stubs: fopen fails, mkdir fails, getenv is
 *     empty. The checkpoint disk cache already degrades to
 *     "no disk cache" on fopen failure; the in-memory cache
 *     keeps working inside one module instance.
 */
#include <stddef.h>
#include <stdint.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <unistd.h>
#include <sys/stat.h>

#ifdef __wasm__
__attribute__((import_module("env"), import_name("host_write")))
void host_write(int fd, const char *ptr, int len);
__attribute__((import_module("env"), import_name("host_exit")))
void host_exit(int code);
#else
/* Native build (unit-testing the formatter): host hooks are
 * provided by the test program. */
void host_write(int fd, const char *ptr, int len);
void host_exit(int code);
#endif

/* ---------------- memory ---------------- */

#ifdef __wasm__
extern unsigned char __heap_base;
static unsigned char *heap_start(void) {
    uintptr_t p = (uintptr_t)&__heap_base;
    return (unsigned char *)((p + 15) & ~(uintptr_t)15);
}
static size_t heap_pages(void) {
    return __builtin_wasm_memory_size(0);
}
static int heap_grow(size_t bytes) {
    size_t pages = (bytes + 65535) / 65536;
    return __builtin_wasm_memory_grow(0, pages) != (size_t)-1;
}
#else
static unsigned char native_heap[64 * 1024 * 1024];
static unsigned char *heap_start(void) { return native_heap; }
static size_t heap_pages(void) { return sizeof(native_heap) / 65536; }
static int heap_grow(size_t bytes) {
    (void)bytes;
    return 0;
}
#endif

/* Implicit list of blocks from heap_start to heap_top.
 * Block: [u32 size|used][u32 pad x3][payload ...][u32 size]
 * footer. Sizes are multiples of 16; allocation requests add
 * header (16) + footer (4) so the footer never overlaps the
 * payload the caller asked for. */
static unsigned char *heap_top; /* one past the last block */
static unsigned char *next_fit;

#define BLK_USED 1u
static uint32_t blk_size(const unsigned char *b) {
    return *(const uint32_t *)b & ~15u;
}
static int blk_used(const unsigned char *b) {
    return *(const uint32_t *)b & BLK_USED;
}
static void blk_set(unsigned char *b, uint32_t size, int used) {
    *(uint32_t *)b = size | (used ? BLK_USED : 0);
    *(uint32_t *)(b + size - 4) = size;
}

static int heap_extend(size_t need) {
    if (!heap_top) {
        heap_top = heap_start();
        next_fit = heap_top;
    }
    size_t avail = heap_pages() * 65536 -
                   (size_t)(heap_top - (unsigned char *)0);
#ifdef __wasm__
    /* linear memory starts at address 0 */
#else
    avail = sizeof(native_heap) - (size_t)(heap_top - native_heap);
#endif
    if (avail < need) {
        size_t want = need - avail;
        if (want < 65536) want = 65536;
        if (!heap_grow(want)) return 0;
        avail = heap_pages() * 65536 -
                (size_t)(heap_top - (unsigned char *)0);
#ifdef __wasm__
#else
        avail = sizeof(native_heap) - (size_t)(heap_top - native_heap);
#endif
    }
    uint32_t size = (uint32_t)(avail & ~(size_t)15);
    if (size < 32) return 0;
    /* merge with a trailing free block if present */
    if (heap_top > heap_start()) {
        uint32_t prev_size = *(uint32_t *)(heap_top - 4);
        unsigned char *prev = heap_top - prev_size;
        if (!blk_used(prev)) {
            blk_set(prev, prev_size + size, 0);
            heap_top += size;
            next_fit = heap_start(); /* merge may strand next_fit */
            return 1;
        }
    }
    blk_set(heap_top, size, 0);
    heap_top += size;
    return 1;
}

void *malloc(size_t size) {
    if (size == 0) size = 1;
    size_t need = (size + 20 + 15) & ~(size_t)15;
    if (need < 32) need = 32;
    for (int attempt = 0; attempt < 2; attempt++) {
        if (!heap_top && !heap_extend(need)) return NULL;
        unsigned char *start = next_fit;
        unsigned char *b = start;
        do {
            uint32_t bs = blk_size(b);
            if (!blk_used(b) && bs >= need) {
                if (bs - need >= 32) {
                    blk_set(b, (uint32_t)need, 1);
                    blk_set(b + need, bs - (uint32_t)need, 0);
                } else {
                    blk_set(b, bs, 1);
                }
                next_fit = b + blk_size(b);
                if (next_fit >= heap_top) next_fit = heap_start();
                return b + 16;
            }
            b += bs;
            if (b >= heap_top) b = heap_start();
        } while (b != start);
        if (!heap_extend(need)) return NULL;
        next_fit = heap_start();
    }
    return NULL;
}

void free(void *ptr) {
    if (!ptr) return;
    unsigned char *b = (unsigned char *)ptr - 16;
    uint32_t size = blk_size(b);
    blk_set(b, size, 0);
    /* coalesce with next */
    unsigned char *next = b + size;
    if (next < heap_top && !blk_used(next)) {
        size += blk_size(next);
        blk_set(b, size, 0);
    }
    /* coalesce with previous */
    if (b > heap_start()) {
        uint32_t prev_size = *(uint32_t *)(b - 4);
        unsigned char *prev = b - prev_size;
        if (!blk_used(prev)) {
            blk_set(prev, prev_size + size, 0);
            b = prev;
        }
    }
    next_fit = b;
}

void *calloc(size_t nmemb, size_t size) {
    size_t total = nmemb * size;
    if (size && total / size != nmemb) return NULL;
    void *p = malloc(total);
    if (p) memset(p, 0, total);
    return p;
}

void *realloc(void *ptr, size_t size) {
    if (!ptr) return malloc(size);
    if (size == 0) {
        free(ptr);
        return NULL;
    }
    unsigned char *b = (unsigned char *)ptr - 16;
    uint32_t old = blk_size(b);
    size_t need = (size + 20 + 15) & ~(size_t)15;
    if (need < 32) need = 32;
    if (need <= old) {
        if (old - need >= 32) {
            blk_set(b, (uint32_t)need, 1);
            blk_set(b + need, old - (uint32_t)need, 0);
            /* the split-off tail may merge with a free next */
            unsigned char *tail = b + need;
            unsigned char *next = b + old;
            if (next < heap_top && !blk_used(next)) {
                blk_set(tail, blk_size(tail) + blk_size(next), 0);
                next_fit = heap_start();
            }
        }
        return ptr;
    }
    /* grow into a free next block when possible */
    unsigned char *next = b + old;
    if (next < heap_top && !blk_used(next) &&
        old + blk_size(next) >= need) {
        uint32_t total = old + blk_size(next);
        if (total - need >= 32) {
            blk_set(b, (uint32_t)need, 1);
            blk_set(b + need, total - (uint32_t)need, 0);
        } else {
            blk_set(b, total, 1);
        }
        next_fit = heap_start();
        return ptr;
    }
    void *p = malloc(size);
    if (!p) return NULL;
    memcpy(p, ptr, old - 16 < size ? old - 16 : size);
    free(ptr);
    return p;
}

/* ---------------- string / memory ---------------- */

void *memcpy(void *dst, const void *src, size_t n) {
    unsigned char *d = dst;
    const unsigned char *s = src;
    for (size_t i = 0; i < n; i++) d[i] = s[i];
    return dst;
}
void *memmove(void *dst, const void *src, size_t n) {
    unsigned char *d = dst;
    const unsigned char *s = src;
    if (d < s) {
        for (size_t i = 0; i < n; i++) d[i] = s[i];
    } else {
        for (size_t i = n; i-- > 0;) d[i] = s[i];
    }
    return dst;
}
void *memset(void *dst, int c, size_t n) {
    unsigned char *d = dst;
    for (size_t i = 0; i < n; i++) d[i] = (unsigned char)c;
    return dst;
}
int memcmp(const void *a, const void *b, size_t n) {
    const unsigned char *x = a, *y = b;
    for (size_t i = 0; i < n; i++)
        if (x[i] != y[i]) return x[i] < y[i] ? -1 : 1;
    return 0;
}
size_t strlen(const char *s) {
    size_t n = 0;
    while (s[n]) n++;
    return n;
}
int strcmp(const char *a, const char *b) {
    while (*a && *a == *b) { a++; b++; }
    return (unsigned char)*a - (unsigned char)*b;
}
int strncmp(const char *a, const char *b, size_t n) {
    for (size_t i = 0; i < n; i++) {
        if (a[i] != b[i] || !a[i])
            return (unsigned char)a[i] - (unsigned char)b[i];
    }
    return 0;
}
char *strcpy(char *dst, const char *src) {
    char *d = dst;
    while ((*d++ = *src++)) {}
    return dst;
}
char *strdup(const char *s) {
    size_t n = strlen(s) + 1;
    char *p = malloc(n);
    if (p) memcpy(p, s, n);
    return p;
}
char *strchr(const char *s, int c) {
    for (;; s++) {
        if (*s == (char)c) return (char *)s;
        if (!*s) return NULL;
    }
}
char *strrchr(const char *s, int c) {
    const char *last = NULL;
    for (;; s++) {
        if (*s == (char)c) last = s;
        if (!*s) return (char *)last;
    }
}

/* ---------------- stdlib misc ---------------- */

void exit(int code) {
    host_exit(code);
    __builtin_trap();
}
void abort(void) {
    host_exit(134);
    __builtin_trap();
}
char *getenv(const char *name) {
    (void)name;
    return NULL;
}
int abs(int x) { return x < 0 ? -x : x; }
long labs(long x) { return x < 0 ? -x : x; }
long long llabs(long long x) { return x < 0 ? -x : x; }

long strtol(const char *s, char **end, int base) {
    (void)base;
    while (*s == ' ' || *s == '\t' || *s == '\n') s++;
    int neg = 0;
    if (*s == '+' || *s == '-') neg = (*s++ == '-');
    long v = 0;
    int any = 0;
    while (*s >= '0' && *s <= '9') {
        v = v * 10 + (*s++ - '0');
        any = 1;
    }
    if (end) *end = (char *)(any ? s : s);
    return neg ? -v : v;
}

/* Decimal strtod, enough for argv numbers (--time/--dt). The
 * mantissa is accumulated exactly in a u64 while it fits, then
 * scaled by a power of ten in double; results match glibc for
 * the short decimal strings argv carries. */
double strtod(const char *s, char **end) {
    const char *start = s;
    while (*s == ' ' || *s == '\t' || *s == '\n') s++;
    int neg = 0;
    if (*s == '+' || *s == '-') neg = (*s++ == '-');
    unsigned long long mant = 0;
    int digits = 0, exp10 = 0, any = 0;
    while (*s >= '0' && *s <= '9') {
        any = 1;
        if (digits < 19) {
            mant = mant * 10 + (unsigned)(*s - '0');
            digits++;
        } else {
            exp10++;
        }
        s++;
    }
    if (*s == '.') {
        s++;
        while (*s >= '0' && *s <= '9') {
            any = 1;
            if (digits < 19) {
                mant = mant * 10 + (unsigned)(*s - '0');
                digits++;
                exp10--;
            }
            s++;
        }
    }
    if (!any) {
        if (end) *end = (char *)start;
        return 0.0;
    }
    if (*s == 'e' || *s == 'E') {
        const char *save = s;
        s++;
        int eneg = 0;
        if (*s == '+' || *s == '-') eneg = (*s++ == '-');
        if (*s >= '0' && *s <= '9') {
            int e = 0;
            while (*s >= '0' && *s <= '9') e = e * 10 + (*s++ - '0');
            exp10 += eneg ? -e : e;
        } else {
            s = save;
        }
    }
    if (end) *end = (char *)s;
    double v = (double)mant;
    /* scale by 10^exp10 in chunks that are exact powers */
    static const double pow10tab[] = {
        1e1, 1e2, 1e4, 1e8, 1e16, 1e32, 1e64, 1e128, 1e256
    };
    int e = exp10 < 0 ? -exp10 : exp10;
    for (int i = 0; e; i++, e >>= 1) {
        if (e & 1) {
            if (exp10 > 0) v *= pow10tab[i];
            else v /= pow10tab[i];
        }
    }
    return neg ? -v : v;
}

static void swap_bytes(unsigned char *a, unsigned char *b, size_t n) {
    for (size_t i = 0; i < n; i++) {
        unsigned char t = a[i];
        a[i] = b[i];
        b[i] = t;
    }
}
static void qsort_rec(unsigned char *base, size_t nmemb, size_t size,
                      int (*cmp)(const void *, const void *)) {
    while (nmemb > 1) {
        /* median-of-three pivot, moved to the end */
        unsigned char *lo = base;
        unsigned char *mid = base + (nmemb / 2) * size;
        unsigned char *hi = base + (nmemb - 1) * size;
        if (cmp(mid, lo) < 0) swap_bytes(mid, lo, size);
        if (cmp(hi, mid) < 0) swap_bytes(hi, mid, size);
        if (cmp(mid, lo) < 0) swap_bytes(mid, lo, size);
        swap_bytes(mid, hi, size);
        size_t i = 0;
        for (size_t j = 0; j + 1 < nmemb; j++) {
            if (cmp(base + j * size, hi) < 0) {
                swap_bytes(base + i * size, base + j * size, size);
                i++;
            }
        }
        swap_bytes(base + i * size, hi, size);
        /* recurse on the smaller side */
        if (i < nmemb - i - 1) {
            qsort_rec(base, i, size, cmp);
            base += (i + 1) * size;
            nmemb -= i + 1;
        } else {
            qsort_rec(base + (i + 1) * size, nmemb - i - 1, size, cmp);
            nmemb = i;
        }
    }
}
void qsort(void *base, size_t nmemb, size_t size,
           int (*cmp)(const void *, const void *)) {
    if (nmemb > 1) qsort_rec(base, nmemb, size, cmp);
}

/* ---------------- filesystem stubs ---------------- */

static FILE stdout_file = {1};
static FILE stderr_file = {2};
FILE *stdout = &stdout_file;
FILE *stderr = &stderr_file;

FILE *fopen(const char *path, const char *mode) {
    (void)path;
    (void)mode;
    return NULL;
}
int fclose(FILE *f) {
    (void)f;
    return 0;
}
int fflush(FILE *f) {
    (void)f;
    return 0;
}
size_t fread(void *ptr, size_t size, size_t nmemb, FILE *f) {
    (void)ptr;
    (void)size;
    (void)nmemb;
    (void)f;
    return 0;
}
size_t fwrite(const void *ptr, size_t size, size_t nmemb, FILE *f) {
    if (f == stdout || f == stderr)
        host_write(f->fd, ptr, (int)(size * nmemb));
    return nmemb;
}
int remove(const char *path) {
    (void)path;
    return -1;
}
int rename(const char *old_path, const char *new_path) {
    (void)old_path;
    (void)new_path;
    return -1;
}
int mkdir(const char *path, mode_t mode) {
    (void)path;
    (void)mode;
    return -1;
}
pid_t getpid(void) { return 1; }

/* ---------------- exact %g formatting ----------------
 * value = m * 2^e exactly. Build the exact decimal digit string
 * with a bignum (base 1e9): for e >= 0 multiply m by 2^e; for
 * e < 0 multiply m by 5^-e and track exp10 = e. Then round to
 * the requested significant digits, half-even on exact ties,
 * which is what glibc printf does under the default rounding
 * mode. This makes %.9g byte-identical to the native build. */

#define BIG_LIMBS 128 /* 128*9 = 1152 decimal digits, plenty */
typedef struct {
    uint32_t limb[BIG_LIMBS];
    int n;
} Big;

static void big_mul_small(Big *b, uint32_t m) {
    uint64_t carry = 0;
    for (int i = 0; i < b->n; i++) {
        uint64_t cur = (uint64_t)b->limb[i] * m + carry;
        b->limb[i] = (uint32_t)(cur % 1000000000u);
        carry = cur / 1000000000u;
    }
    while (carry && b->n < BIG_LIMBS) {
        b->limb[b->n++] = (uint32_t)(carry % 1000000000u);
        carry /= 1000000000u;
    }
}

/* Format v like printf("%.*g", prec, v). Returns length. */
int dcc_fmt_g(char *out, double v, int prec) {
    if (prec <= 0) prec = 1;
    uint64_t bits;
    memcpy(&bits, &v, 8);
    int neg = (int)(bits >> 63);
    int exp = (int)((bits >> 52) & 0x7ff);
    uint64_t frac = bits & ((1ull << 52) - 1);
    char *o = out;
    if (exp == 0x7ff) {
        const char *s = frac ? "nan" : (neg ? "-inf" : "inf");
        while (*s) *o++ = *s++;
        *o = 0;
        return (int)(o - out);
    }
    if (exp == 0 && frac == 0) {
        if (neg) *o++ = '-';
        *o++ = '0';
        *o = 0;
        return (int)(o - out);
    }
    uint64_t m;
    int e;
    if (exp == 0) {
        m = frac;
        e = -1074;
    } else {
        m = frac | (1ull << 52);
        e = exp - 1075;
    }
    Big b;
    b.n = 0;
    uint64_t mm = m;
    while (mm) {
        b.limb[b.n++] = (uint32_t)(mm % 1000000000u);
        mm /= 1000000000u;
    }
    int exp10 = 0;
    if (e > 0) {
        while (e >= 29) { big_mul_small(&b, 1u << 29); e -= 29; }
        if (e) big_mul_small(&b, 1u << e);
    } else if (e < 0) {
        int k = -e;
        exp10 = e;
        while (k >= 13) { big_mul_small(&b, 1220703125u); k -= 13; }
        uint32_t p5 = 1;
        while (k-- > 0) p5 *= 5;
        if (p5 > 1) big_mul_small(&b, p5);
    }
    /* exact decimal digits, most significant first */
    char digits[BIG_LIMBS * 9 + 1];
    int nd = 0;
    {
        uint32_t top = b.limb[b.n - 1];
        char tmp[10];
        int tn = 0;
        while (top) {
            tmp[tn++] = (char)('0' + top % 10);
            top /= 10;
        }
        while (tn) digits[nd++] = tmp[--tn];
        for (int i = b.n - 2; i >= 0; i--) {
            uint32_t limb = b.limb[i];
            for (int j = 8; j >= 0; j--) {
                digits[nd + j] = (char)('0' + limb % 10);
                limb /= 10;
            }
            nd += 9;
        }
    }
    /* value = digits[0].digits[1..] * 10^X */
    int X = nd - 1 + exp10;
    /* round to prec significant digits, half-even */
    if (nd > prec) {
        int round_up = 0;
        if (digits[prec] > '5') {
            round_up = 1;
        } else if (digits[prec] == '5') {
            int rest = 0;
            for (int i = prec + 1; i < nd; i++)
                if (digits[i] != '0') rest = 1;
            round_up = rest || ((digits[prec - 1] - '0') & 1);
        }
        nd = prec;
        if (round_up) {
            int i = nd - 1;
            while (i >= 0 && digits[i] == '9') digits[i--] = '0';
            if (i < 0) {
                digits[0] = '1';
                X++;
            } else {
                digits[i]++;
            }
        }
    }
    while (nd > 1 && digits[nd - 1] == '0') nd--;
    if (neg) *o++ = '-';
    if (X < -4 || X >= prec) {
        /* scientific */
        *o++ = digits[0];
        if (nd > 1) {
            *o++ = '.';
            for (int i = 1; i < nd; i++) *o++ = digits[i];
        }
        *o++ = 'e';
        *o++ = X < 0 ? '-' : '+';
        int ax = X < 0 ? -X : X;
        if (ax < 10) *o++ = '0';
        char tmp[8];
        int tn = 0;
        while (ax) {
            tmp[tn++] = (char)('0' + ax % 10);
            ax /= 10;
        }
        while (tn) *o++ = tmp[--tn];
    } else if (X >= 0) {
        int int_digits = X + 1;
        for (int i = 0; i < int_digits; i++)
            *o++ = i < nd ? digits[i] : '0';
        if (nd > int_digits) {
            *o++ = '.';
            for (int i = int_digits; i < nd; i++) *o++ = digits[i];
        }
    } else {
        *o++ = '0';
        *o++ = '.';
        for (int i = 0; i < -X - 1; i++) *o++ = '0';
        for (int i = 0; i < nd; i++) *o++ = digits[i];
    }
    *o = 0;
    return (int)(o - out);
}

/* ---------------- printf engine ---------------- */

typedef struct {
    char *buf;    /* snprintf target, or NULL for stream */
    size_t cap;
    size_t len;   /* would-be length */
    int fd;       /* stream fd when buf == NULL */
    char chunk[512];
    int chunk_len;
} Out;

static void out_flush(Out *o) {
    if (!o->buf && o->chunk_len) {
        host_write(o->fd, o->chunk, o->chunk_len);
        o->chunk_len = 0;
    }
}
static void out_char(Out *o, char c) {
    if (o->buf) {
        if (o->len + 1 < o->cap) o->buf[o->len] = c;
    } else {
        o->chunk[o->chunk_len++] = c;
        if (o->chunk_len == (int)sizeof(o->chunk)) out_flush(o);
    }
    o->len++;
}
static void out_strn(Out *o, const char *s, size_t n) {
    for (size_t i = 0; i < n; i++) out_char(o, s[i]);
}
static void out_pad(Out *o, char c, int n) {
    while (n-- > 0) out_char(o, c);
}

static int fmt_vsnprintf(Out *o, const char *fmt, va_list ap) {
    for (const char *f = fmt; *f; f++) {
        if (*f != '%') {
            out_char(o, *f);
            continue;
        }
        f++;
        if (*f == '%') {
            out_char(o, '%');
            continue;
        }
        int flag_zero = 0, flag_minus = 0, flag_plus = 0, flag_space = 0;
        for (;; f++) {
            if (*f == '0') flag_zero = 1;
            else if (*f == '-') flag_minus = 1;
            else if (*f == '+') flag_plus = 1;
            else if (*f == ' ') flag_space = 1;
            else break;
        }
        int width = 0;
        while (*f >= '0' && *f <= '9') width = width * 10 + (*f++ - '0');
        int prec = -1;
        if (*f == '.') {
            f++;
            prec = 0;
            while (*f >= '0' && *f <= '9')
                prec = prec * 10 + (*f++ - '0');
        }
        int lenmod = 0; /* 1=l, 2=ll, 3=z */
        if (*f == 'l') {
            lenmod = 1;
            f++;
            if (*f == 'l') {
                lenmod = 2;
                f++;
            }
        } else if (*f == 'z') {
            lenmod = 3;
            f++;
        } else if (*f == 'h') {
            f++;
            if (*f == 'h') f++;
        }
        char conv = *f;
        char tmp[128];
        const char *piece = tmp;
        size_t piece_len = 0;
        char sign = 0;
        int zero_pad_ok = 0;
        if (conv == 's') {
            const char *s = va_arg(ap, const char *);
            if (!s) s = "(null)";
            piece = s;
            piece_len = strlen(s);
            if (prec >= 0 && piece_len > (size_t)prec)
                piece_len = (size_t)prec;
        } else if (conv == 'c') {
            tmp[0] = (char)va_arg(ap, int);
            piece_len = 1;
        } else if (conv == 'd' || conv == 'i') {
            long long v = lenmod == 2 ? va_arg(ap, long long)
                          : lenmod == 1 ? va_arg(ap, long)
                                        : va_arg(ap, int);
            unsigned long long uv;
            if (v < 0) {
                sign = '-';
                uv = (unsigned long long)(-(v + 1)) + 1;
            } else {
                uv = (unsigned long long)v;
                if (flag_plus) sign = '+';
                else if (flag_space) sign = ' ';
            }
            int n = 0;
            if (uv == 0) tmp[n++] = '0';
            char rev[24];
            int rn = 0;
            while (uv) {
                rev[rn++] = (char)('0' + uv % 10);
                uv /= 10;
            }
            while (rn) tmp[n++] = rev[--rn];
            piece_len = (size_t)n;
            zero_pad_ok = 1;
        } else if (conv == 'u' || conv == 'x' || conv == 'X' ||
                   conv == 'o') {
            unsigned long long uv =
                lenmod == 2 ? va_arg(ap, unsigned long long)
                : lenmod == 1 ? va_arg(ap, unsigned long)
                : lenmod == 3 ? va_arg(ap, size_t)
                              : va_arg(ap, unsigned int);
            unsigned base = conv == 'u' ? 10 : conv == 'o' ? 8 : 16;
            const char *digs = conv == 'X' ? "0123456789ABCDEF"
                                           : "0123456789abcdef";
            int n = 0;
            if (uv == 0) tmp[n++] = '0';
            char rev[24];
            int rn = 0;
            while (uv) {
                rev[rn++] = digs[uv % base];
                uv /= base;
            }
            while (rn) tmp[n++] = rev[--rn];
            piece_len = (size_t)n;
            zero_pad_ok = 1;
        } else if (conv == 'g' || conv == 'G') {
            double v = va_arg(ap, double);
            int n = dcc_fmt_g(tmp, v, prec < 0 ? 6 : prec);
            piece_len = (size_t)n;
            if (tmp[0] == '-') {
                sign = '-';
                piece = tmp + 1;
                piece_len--;
            } else if (flag_plus) {
                sign = '+';
            } else if (flag_space) {
                sign = ' ';
            }
            zero_pad_ok = 1;
        } else if (conv == 'p') {
            void *p = va_arg(ap, void *);
            uintptr_t uv = (uintptr_t)p;
            int n = 0;
            tmp[n++] = '0';
            tmp[n++] = 'x';
            char rev[16];
            int rn = 0;
            if (uv == 0) rev[rn++] = '0';
            while (uv) {
                rev[rn++] = "0123456789abcdef"[uv & 15];
                uv >>= 4;
            }
            while (rn) tmp[n++] = rev[--rn];
            piece_len = (size_t)n;
        } else {
            /* unknown conversion: emit literally */
            out_char(o, '%');
            if (conv) out_char(o, conv);
            continue;
        }
        int total = (int)piece_len + (sign ? 1 : 0);
        int pad = width > total ? width - total : 0;
        if (!flag_minus && !(flag_zero && zero_pad_ok))
            out_pad(o, ' ', pad);
        if (sign) out_char(o, sign);
        if (!flag_minus && flag_zero && zero_pad_ok)
            out_pad(o, '0', pad);
        out_strn(o, piece, piece_len);
        if (flag_minus) out_pad(o, ' ', pad);
    }
    out_flush(o);
    if (o->buf && o->cap) {
        size_t end = o->len < o->cap ? o->len : o->cap - 1;
        o->buf[end] = 0;
    }
    return (int)o->len;
}

int vsnprintf(char *buf, size_t cap, const char *fmt, va_list ap) {
    Out o = {buf, cap, 0, -1, {0}, 0};
    return fmt_vsnprintf(&o, fmt, ap);
}
int snprintf(char *buf, size_t cap, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    int r = vsnprintf(buf, cap, fmt, ap);
    va_end(ap);
    return r;
}
int printf(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    Out o = {NULL, 0, 0, 1, {0}, 0};
    int r = fmt_vsnprintf(&o, fmt, ap);
    va_end(ap);
    return r;
}
int fprintf(FILE *f, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    Out o = {NULL, 0, 0, f ? f->fd : 2, {0}, 0};
    int r = fmt_vsnprintf(&o, fmt, ap);
    va_end(ap);
    return r;
}
int putchar(int c) {
    char ch = (char)c;
    host_write(1, &ch, 1);
    return c;
}
int fputs(const char *s, FILE *f) {
    host_write(f ? f->fd : 1, s, (int)strlen(s));
    return 0;
}

/* ---------------- libm ----------------
 * Computed in double, rounded to float. Argument reduction for
 * sin/cos uses a 3-part pi/2 (about 159 bits), so reduction is
 * exact enough for any float argument a scene plausibly feeds
 * (angles from parameters and time). Polynomials are plain
 * Taylor series on the reduced range, carried far enough that
 * truncation is below double epsilon. */

static const double PI = 3.141592653589793;
static const double PI_LO = 1.2246467991473532e-16;
static const double PIO2_HI = 1.5707963267948966;
static const double PIO2_LO = 6.123233995736766e-17;
static const double PIO2_LO2 = -1.4973849048591698e-33;
static const double TWO_OVER_PI = 0.6366197723675814;
static const double LN2_HI = 0.6931471805599453;
static const double LN2_LO = 2.3190468138462996e-17;
static const double INV_LN2 = 1.4426950408889634;

static double dabs(double x) { return x < 0 ? -x : x; }
static int disnan(double x) { return x != x; }
static int disinf(double x) {
    uint64_t b;
    memcpy(&b, &x, 8);
    return (b & 0x7fffffffffffffffull) == 0x7ff0000000000000ull;
}

/* reduce x modulo pi/2: returns quadrant, *r in [-pi/4, pi/4] */
static int reduce_pio2(double x, double *r) {
    double kd = x * TWO_OVER_PI;
    long long k = llround(kd);
    double dk = (double)k;
    double rem = x - dk * PIO2_HI;
    rem -= dk * PIO2_LO;
    rem -= dk * PIO2_LO2;
    *r = rem;
    return (int)(k & 3);
}

static double sin_poly(double x) {
    double x2 = x * x;
    double s = x;
    double term = x;
    for (int i = 1; i <= 10; i++) {
        term *= -x2 / ((2 * i) * (2 * i + 1));
        s += term;
    }
    return s;
}
static double cos_poly(double x) {
    double x2 = x * x;
    double s = 1.0;
    double term = 1.0;
    for (int i = 1; i <= 10; i++) {
        term *= -x2 / ((2 * i - 1) * (2 * i));
        s += term;
    }
    return s;
}

double sin(double x) {
    if (disnan(x) || disinf(x)) return NAN;
    double r;
    int q = reduce_pio2(x, &r);
    switch (q) {
    case 0: return sin_poly(r);
    case 1: return cos_poly(r);
    case 2: return -sin_poly(r);
    default: return -cos_poly(r);
    }
}
double cos(double x) {
    if (disnan(x) || disinf(x)) return NAN;
    double r;
    int q = reduce_pio2(x, &r);
    switch (q) {
    case 0: return cos_poly(r);
    case 1: return -sin_poly(r);
    case 2: return -cos_poly(r);
    default: return sin_poly(r);
    }
}
float sinf(float x) { return (float)sin((double)x); }
float cosf(float x) { return (float)cos((double)x); }
float tanf(float x) {
    if (isnan(x) || isinf(x)) return NAN;
    double r;
    int q = reduce_pio2((double)x, &r);
    double s = sin_poly(r), c = cos_poly(r);
    double t = (q & 1) ? -c / s : s / c;
    return (float)t;
}

static double atan_poly(double x) {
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
static double datan(double x) {
    if (disnan(x)) return NAN;
    int neg = x < 0;
    x = dabs(x);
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
        add = PI / 6.0;
    }
    double r = add + atan_poly(x);
    if (invert) r = (PI / 2.0 + PIO2_LO) - r;
    return neg ? -r : r;
}
double atan2(double y, double x) {
    if (disnan(y) || disnan(x)) return NAN;
    if (x > 0) return datan(y / x);
    if (x < 0) {
        double r = datan(y / x);
        return y >= 0 ? r + PI + PI_LO : r - PI - PI_LO;
    }
    if (y > 0) return PI / 2.0;
    if (y < 0) return -PI / 2.0;
    return y; /* atan2(+-0, +0) = +-0; x<0 handled above for -0 */
}
float atan2f(float y, float x) {
    return (float)atan2((double)y, (double)x);
}
float asinf(float x) {
    if (isnan(x) || x > 1.0f || x < -1.0f) return NAN;
    double xd = x;
    return (float)atan2(xd, __builtin_sqrt(1.0 - xd * xd));
}
float acosf(float x) {
    if (isnan(x) || x > 1.0f || x < -1.0f) return NAN;
    double xd = x;
    return (float)atan2(__builtin_sqrt(1.0 - xd * xd), xd);
}

double log(double x) {
    if (disnan(x) || x < 0) return NAN;
    if (x == 0) return -INFINITY;
    if (disinf(x)) return INFINITY;
    uint64_t bits;
    memcpy(&bits, &x, 8);
    int e = (int)((bits >> 52) & 0x7ff) - 1023;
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
    return e * LN2_HI + (2.0 * s + e * LN2_LO);
}
double exp(double x) {
    if (disnan(x)) return NAN;
    if (x > 709.782712893384) return INFINITY;
    if (x < -745.1332191019411) return 0.0;
    long long k = llround(x * INV_LN2);
    double r = x - (double)k * LN2_HI - (double)k * LN2_LO;
    double s = 1.0;
    double term = 1.0;
    for (int i = 1; i <= 16; i++) {
        term *= r / i;
        s += term;
    }
    /* scale by 2^k */
    uint64_t bits = (uint64_t)(k + 1023) << 52;
    double scale;
    memcpy(&scale, &bits, 8);
    return s * scale;
}
double pow(double x, double y) {
    if (y == 0) return 1.0;
    if (x == 1.0) return 1.0;
    if (disnan(x) || disnan(y)) return NAN;
    if (x == 0) return y > 0 ? 0.0 : INFINITY;
    if (x < 0) {
        /* integer exponent? */
        double iy = y < 0 ? -y : y;
        if (iy == (double)(long long)iy && iy < 9.0e15) {
            double r = exp(y * log(-x));
            return ((long long)iy & 1) ? -r : r;
        }
        return NAN;
    }
    return exp(y * log(x));
}
float powf(float x, float y) {
    return (float)pow((double)x, (double)y);
}
float expf(float x) { return (float)exp((double)x); }
float logf(float x) { return (float)log((double)x); }

float sqrtf(float x) { return __builtin_sqrtf(x); }
double sqrt(double x) { return __builtin_sqrt(x); }
float fabsf(float x) { return __builtin_fabsf(x); }
double fabs(double x) { return __builtin_fabs(x); }
float floorf(float x) { return __builtin_floorf(x); }
float ceilf(float x) { return __builtin_ceilf(x); }
float roundf(float x) {
    /* no wasm round-half-away instruction; __builtin_roundf would
     * lower to a libcall to roundf itself under -fno-builtin */
    if (isnan(x) || isinf(x) || x == 0) return x;
    double t = trunc((double)x);
    double frac = dabs((double)x - t);
    if (frac >= 0.5) t += x < 0 ? -1.0 : 1.0;
    return (float)t;
}
float truncf(float x) { return __builtin_truncf(x); }
float fmaxf(float x, float y) {
    if (isnan(x)) return y;
    if (isnan(y)) return x;
    return x > y ? x : y;
}
float fminf(float x, float y) {
    if (isnan(x)) return y;
    if (isnan(y)) return x;
    return x < y ? x : y;
}
float fmodf(float x, float y) {
    if (isnan(x) || isnan(y) || isinf(x) || y == 0) return NAN;
    double q = (double)x / (double)y;
    double t = __builtin_trunc(q);
    return (float)((double)x - t * (double)y);
}
long lroundf(float x) {
    return (long)roundf(x);
}
long long llround(double x) {
    return (long long)round(x);
}

/* double rounding helpers implemented manually: with -fno-builtin
 * __builtin_round lowers to a libcall to round itself. */
double trunc(double x) {
    if (disnan(x) || disinf(x) || x == 0) return x;
    double ax = dabs(x);
    if (ax >= 4503599627370496.0) return x; /* already integral */
    unsigned long long i = (unsigned long long)ax;
    double r = (double)i;
    return x < 0 ? -r : r;
}
double round(double x) {
    if (disnan(x) || disinf(x) || x == 0) return x;
    double t = trunc(x);
    double frac = dabs(x - t);
    if (frac >= 0.5) t += x < 0 ? -1.0 : 1.0;
    return t;
}
double floor(double x) {
    double t = trunc(x);
    if (t > x) t -= 1.0;
    return t;
}
double ceil(double x) {
    double t = trunc(x);
    if (t < x) t += 1.0;
    return t;
}
