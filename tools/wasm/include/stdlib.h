/* Minimal freestanding stdlib for the Wasm experiment (v0.63). */
#ifndef DCC_WASM_STDLIB_H
#define DCC_WASM_STDLIB_H
#include <stddef.h>

#define EXIT_SUCCESS 0
#define EXIT_FAILURE 1

void *malloc(size_t size);
void *calloc(size_t nmemb, size_t size);
void *realloc(void *ptr, size_t size);
void free(void *ptr);
void exit(int code);
void abort(void);
char *getenv(const char *name);
double strtod(const char *s, char **end);
long strtol(const char *s, char **end, int base);
int abs(int x);
long labs(long x);
long long llabs(long long x);
void qsort(void *base, size_t nmemb, size_t size,
           int (*cmp)(const void *, const void *));
#endif
