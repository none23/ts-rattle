// Child processes for the mapper transport and compiler API fixtures.
// Pass their original argument vector directly, without a shell.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <setjmp.h>
#include <signal.h>
#include <spawn.h>
#include <stddef.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

int ts_wait_input(int fd) {
    struct pollfd input = { .fd = fd, .events = POLLIN };
    int result = poll(&input, 1, 20);
    return result < 0 && errno == EINTR ? 0 : result;
}

int ts_child_start(char *const args[], int pipes[2]) {
    int in[2], out[2];
    if (pipe2(in, O_CLOEXEC)) return -1;
    if (pipe2(out, O_CLOEXEC)) {
        close(in[0]);
        close(in[1]);
        return -1;
    }
    posix_spawn_file_actions_t actions;
    pid_t pid = -1;
    if (!posix_spawn_file_actions_init(&actions)) {
        if (!posix_spawn_file_actions_adddup2(&actions, in[0], STDIN_FILENO)
            && !posix_spawn_file_actions_adddup2(&actions, out[1], STDOUT_FILENO)) {
            if (posix_spawnp(&pid, args[0], &actions, NULL, args, environ)) pid = -1;
        }
        posix_spawn_file_actions_destroy(&actions);
    }
    close(in[0]);
    close(out[1]);
    if (pid < 0) {
        close(in[1]);
        close(out[0]);
    } else {
        pipes[0] = in[1];
        pipes[1] = out[0];
    }
    return pid;
}

int ts_child_finish(int pid, int terminate) {
    if (pid <= 0) return -1;
    if (terminate) kill(pid, SIGKILL);
    int status;
    while (waitpid(pid, &status, 0) < 0) if (errno != EINTR) return -1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}

// The compiler heap has a fixed address so a handle needs no base. It
// reserves address space only. Pages arrive as they are first written.
int ts_map(size_t at, size_t size) {
    void *p = mmap((void *)at, size, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_FIXED_NOREPLACE, -1, 0);
    return p == (void *)at ? 0 : 1;
}

__asm__(".section .rodata\n.balign 16\nts_literal_data:\n.incbin \"" LITERALS "\"\nts_literal_end:\n.previous\n");
extern const char ts_literal_data[], ts_literal_end[];
size_t ts_literals(size_t at) {
    size_t size = ts_literal_end - ts_literal_data;
    memcpy((void *)at, ts_literal_data, size);
    return size;
}

// Rattle has no unwinding. An error jumps back to the catch that handles it.
int ts_protect(void (*call)(void *), void *data, void **place) {
    jmp_buf here;
    *place = here;
    if (setjmp(here)) return 1;
    call(data);
    return 0;
}

void ts_leave(void *place) {
    longjmp(place, 1);
}

// The catch and defer scopes of a thread, and its cancellation flag.
void *ts_context(void) {
    static _Thread_local void *context[2];
    return context;
}
