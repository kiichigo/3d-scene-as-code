/* Minimal freestanding stdio for the Wasm feasibility experiment
 * (v0.63). Only what runtime/runtime.c uses. stdout/stderr go to
 * the host via env.host_write; fopen always fails, which the
 * checkpoint disk cache already treats as "no cache on disk". */
#ifndef DCC_WASM_STDIO_H
#define DCC_WASM_STDIO_H
#include <stddef.h>
#include <stdarg.h>

typedef struct DccFile { int fd; } FILE;
extern FILE *stdout;
extern FILE *stderr;
extern FILE *stdin; /* stub: fgets reads EOF at once (v1.34) */
#define EOF (-1)

int printf(const char *fmt, ...);
int fprintf(FILE *f, const char *fmt, ...);
int snprintf(char *buf, size_t cap, const char *fmt, ...);
int vsnprintf(char *buf, size_t cap, const char *fmt, va_list ap);
int putchar(int c);
int fputs(const char *s, FILE *f);
size_t fwrite(const void *ptr, size_t size, size_t nmemb, FILE *f);
size_t fread(void *ptr, size_t size, size_t nmemb, FILE *f);
char *fgets(char *s, int n, FILE *f);
FILE *fopen(const char *path, const char *mode);
int fclose(FILE *f);
int fflush(FILE *f);
int remove(const char *path);
int rename(const char *old_path, const char *new_path);
#endif
