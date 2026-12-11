/* Minimal freestanding unistd.h for the Wasm experiment (v0.63). */
#ifndef DCC_WASM_UNISTD_H
#define DCC_WASM_UNISTD_H
typedef int pid_t;
pid_t getpid(void);
#endif
