/* Minimal freestanding math.h for the Wasm build.
 * Only the IEEE-exact operations runtime.c calls by libm name
 * are declared here (implemented in shim.c); the transcendental
 * functions are rt_*f in runtime/runtime.c since v0.83. */
#ifndef DCC_WASM_MATH_H
#define DCC_WASM_MATH_H

#define INFINITY (__builtin_inff())
#define NAN (__builtin_nanf(""))
#define isfinite(x) __builtin_isfinite(x)
#define isnan(x) __builtin_isnan(x)
#define isinf(x) __builtin_isinf(x)

float sqrtf(float x);
float fabsf(float x);
float floorf(float x);
float ceilf(float x);
float roundf(float x);
float truncf(float x);
float fmaxf(float x, float y);
float fminf(float x, float y);
long lroundf(float x);
long long llround(double x);

double sqrt(double x);
double fabs(double x);
double floor(double x);
double ceil(double x);
double round(double x);
double trunc(double x);
#endif
