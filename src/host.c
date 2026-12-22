// The Rattle stdlib has no child-process API. Only the optional content
// mapper fixture uses a subprocess. Its arguments never pass through a shell.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

int ts_wait_input(int fd) {
    struct pollfd input = { .fd = fd, .events = POLLIN };
    int result = poll(&input, 1, 20);
    return result < 0 && errno == EINTR ? 0 : result;
}

int ts_mapper_start(char *driver, char *directory, int pipes[2]) {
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
        char *args[] = { driver, "serve", directory, NULL };
        if (!posix_spawn_file_actions_adddup2(&actions, in[0], STDIN_FILENO)
            && !posix_spawn_file_actions_adddup2(&actions, out[1], STDOUT_FILENO)) {
            if (posix_spawnp(&pid, driver, &actions, NULL, args, environ)) pid = -1;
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

int ts_mapper_finish(int pid, int terminate) {
    if (pid <= 0) return -1;
    if (terminate) kill(pid, SIGKILL);
    int status;
    while (waitpid(pid, &status, 0) < 0) if (errno != EINTR) return -1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
