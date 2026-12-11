/* Minimal freestanding math.h for the Wasm experiment (v0.63).
 * Implementations in shim.c compute in double and round to float,
 * aiming at the correctly rounded result glibc libm returns. */
#ifndef DCC_WASM_MATH_H
#define DCC_WASM_MATH_H

#define INFINITY (__builtin_inff())
#define NAN (__builtin_nanf(""))
#define isfinite(x) __builtin_isfinite(x)
#define isnan(x) __builtin_isnan(x)
#define isinf(x) __builtin_isinf(x)

float sinf(float x);
float cosf(float x);
float tanf(float x);
float asinf(float x);
float acosf(float x);
float atan2f(float y, float x);
float powf(float x, float y);
float sqrtf(float x);
float fabsf(float x);
float floorf(float x);
float ceilf(float x);
float roundf(float x);
float truncf(float x);
float fmodf(float x, float y);
float fmaxf(float x, float y);
float fminf(float x, float y);
float expf(float x);
float logf(float x);
long lroundf(float x);
long long llround(double x);

double sin(double x);
double cos(double x);
double sqrt(double x);
double fabs(double x);
double floor(double x);
double ceil(double x);
double round(double x);
double trunc(double x);
double exp(double x);
double log(double x);
double pow(double x, double y);
double atan2(double y, double x);
#endif
