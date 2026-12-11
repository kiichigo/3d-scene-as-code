/* Minimal freestanding sys/stat.h for the Wasm experiment (v0.63).
 * mkdir always fails: there is no filesystem behind the module,
 * and the checkpoint cache treats that as "disk cache absent". */
#ifndef DCC_WASM_SYS_STAT_H
#define DCC_WASM_SYS_STAT_H
#include <sys/types.h>
int mkdir(const char *path, mode_t mode);
#endif
