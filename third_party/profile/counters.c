// In a counting build (tools/profile/README.md), keeps the counters in a file.
//
// The variable COUNTERS is "START END PATH": the counters' addresses, in hexadecimal, and the file. A run adds to the counts
// that are in it. The kernel writes the pages, so it doesn't matter how the process ends, and several may run at once.
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

__attribute__((constructor)) static void keep_counters(void) {
    const char *where = getenv("COUNTERS");
    unsigned long start, end;
    int path = 0;
    if (!where) {
        return;
    }
    if (sscanf(where, "%lx %lx %n", &start, &end, &path) != 2) {
        dprintf(2, "COUNTERS is not START END PATH\n");
        _exit(70);
    }
    int file = open(where + path, O_RDWR | O_CREAT, 0644);
    if (file < 0 || ftruncate(file, end - start) ||
        mmap((void *)start, end - start, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED, file, 0) ==
            MAP_FAILED) {
        perror("COUNTERS");
        _exit(70);
    }
    close(file);
}
