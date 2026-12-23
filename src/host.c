// Child processes for the mapper transport and compiler API fixtures.
// Pass their original argument vector directly, without a shell.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <sched.h>
#include <setjmp.h>
#include <signal.h>
#include <spawn.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <dirent.h>
#include <limits.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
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
    if (p != (void *)at) return 1;
    // Where huge pages are for everyone, asking for them again only makes the kernel stop
    // and move memory for each one when there are none left.
    char modes[32] = "";
    int file = open("/sys/kernel/mm/transparent_hugepage/enabled", O_RDONLY | O_CLOEXEC);
    if (file >= 0) {
        ssize_t n = read(file, modes, sizeof modes - 1);
        (void)n;
        close(file);
    }
    if (!strstr(modes, "[always]")) madvise(p, size, MADV_HUGEPAGE);
    return 0;
}

__asm__(".section .rodata\n.balign 16\nts_literal_data:\n.incbin \"" LITERALS "\"\nts_literal_end:\n.previous\n");
extern const char ts_literal_data[], ts_literal_end[];
size_t ts_literals(size_t at) {
    size_t size = ts_literal_end - ts_literal_data;
    memcpy((void *)at, ts_literal_data, size);
    return size;
}

// Get the pages now that are about to be used. An older system does it one by one, later.
void ts_fill(size_t at, size_t size) {
#ifdef MADV_POPULATE_WRITE
    madvise((void *)at, size, MADV_POPULATE_WRITE);
#endif
}

// The build appends a first heap to the program: its pages, those with its names, a mark
// and both sizes. Every process gets its own copy of the pages that it changes.
int ts_image(size_t at, size_t names_at) {
    struct { char mark[8]; uint64_t size, names; } last;
    struct stat info;
    int file = open("/proc/self/exe", O_RDONLY | O_CLOEXEC);
    if (file < 0) return 0;
    int found = 0;
    if (!fstat(file, &info)
        && pread(file, &last, sizeof last, info.st_size - (off_t)sizeof last) == sizeof last
        && !memcmp(last.mark, "TSHEAP02", 8)) {
        off_t from = info.st_size - (off_t)sizeof last - (off_t)(last.size + last.names);
        found = mmap((void *)at, last.size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_FIXED, file, from)
                == (void *)at
            && mmap((void *)names_at, last.names, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_FIXED, file,
                    from + (off_t)last.size) == (void *)names_at;
        // The reservation is gone where the mapping failed.
        if (!found) _exit(1);
    }
    close(file);
    return found;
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

// Files for a batch command. Paths follow symbolic links.

// 0 if nothing is there, 1 for a file, 2 for a folder, 3 for anything else.
int ts_kind(const char *path, int64_t modified[2]) {
    struct stat info;
    if (stat(path, &info)) return 0;
    if (modified) {
        modified[0] = info.st_mtim.tv_sec;
        modified[1] = info.st_mtim.tv_nsec;
    }
    return S_ISREG(info.st_mode) ? 1 : S_ISDIR(info.st_mode) ? 2 : 3;
}

int ts_open(const char *path, size_t *size) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    struct stat info;
    if (fd < 0) return -1;
    if (fstat(fd, &info) || S_ISDIR(info.st_mode)) {
        close(fd);
        return -1;
    }
    *size = info.st_size;
    return fd;
}

ssize_t ts_read(int fd, char *to, size_t size) {
    ssize_t count;
    while ((count = read(fd, to, size)) < 0 && errno == EINTR) {}
    return count;
}

void ts_close(int fd) { close(fd); }

// Each entry is a byte of flags (1 file, 2 folder, 4 link) and its name.
char *ts_list(const char *path, size_t *size) {
    DIR *dir = opendir(path);
    if (!dir) return NULL;
    size_t room = 4096, used = 0;
    char *out = malloc(room);
    struct dirent *entry;
    while (out && (entry = readdir(dir))) {
        const char *name = entry->d_name;
        if (!strcmp(name, ".") || !strcmp(name, "..")) continue;
        struct stat info;
        int type = entry->d_type, flags = 0;
        if (type == DT_UNKNOWN && !fstatat(dirfd(dir), name, &info, AT_SYMLINK_NOFOLLOW)) type = IFTODT(info.st_mode);
        if (type == DT_LNK) {
            flags = 4;
            type = fstatat(dirfd(dir), name, &info, 0) ? DT_UNKNOWN : IFTODT(info.st_mode);
        }
        flags |= type == DT_REG ? 1 : type == DT_DIR ? 2 : 0;
        size_t length = strlen(name) + 2;
        if (used + length > room) {
            room = 2 * (room + length);
            char *more = realloc(out, room);
            if (!more) free(out);
            out = more;
            if (!out) break;
        }
        out[used] = flags;
        memcpy(out + used + 1, name, length - 1);
        used += length;
    }
    closedir(dir);
    *size = used;
    return out;
}

void ts_free(void *data) { free(data); }

ssize_t ts_real_path(const char *path, char to[PATH_MAX]) {
    return realpath(path, to) ? (ssize_t)strlen(to) : -1;
}

static int write_all(int fd, const char *data, size_t size) {
    while (size) {
        ssize_t count = write(fd, data, size);
        if (count < 0 && errno == EINTR) continue;
        if (count < 0) return errno;
        data += count;
        size -= count;
    }
    return 0;
}

// Make the folders of a path if the first attempt finds one missing.
int ts_write(const char *path, const char *data, size_t size, int append) {
    int flags = O_WRONLY | O_CREAT | O_CLOEXEC | (append ? O_APPEND : O_TRUNC);
    int fd = open(path, flags, 0666);
    if (fd < 0) {
        char folder[PATH_MAX];
        strncpy(folder, path, sizeof folder - 1);
        folder[sizeof folder - 1] = 0;
        for (char *c = folder + 1; *c; c++) {
            if (*c != '/') continue;
            *c = 0;
            if (mkdir(folder, 0777) && errno != EEXIST) return errno;
            *c = '/';
        }
        fd = open(path, flags, 0666);
        if (fd < 0) return errno;
    }
    int result = write_all(fd, data, size);
    if (close(fd) && !result) result = errno;
    return result;
}

int ts_remove(const char *path) { return unlink(path) ? errno : 0; }

int ts_set_modified(const char *path, int64_t seconds, int64_t nanoseconds) {
    struct timespec times[2] = {{0, UTIME_OMIT}, {seconds, nanoseconds < 0 ? UTIME_OMIT : nanoseconds}};
    return utimensat(AT_FDCWD, path, times, 0) ? errno : 0;
}

int ts_print(int fd, const char *data, size_t size) { return write_all(fd, data, size); }
const char *ts_environment(const char *name) { return getenv(name); }
const char *ts_reason(int code) { return strerror(code); }
int ts_is_terminal(void) { return isatty(STDOUT_FILENO); }

int ts_columns(void) {
    struct winsize size;
    return ioctl(STDOUT_FILENO, TIOCGWINSZ, &size) ? 0 : size.ws_col;
}

// Wall time in seconds and nanoseconds, monotonic nanoseconds, and a label.
size_t ts_clock(int64_t now[3], char label[32]) {
    struct timespec wall, steady;
    struct tm local;
    clock_gettime(CLOCK_REALTIME, &wall);
    clock_gettime(CLOCK_MONOTONIC, &steady);
    now[0] = wall.tv_sec;
    now[1] = wall.tv_nsec;
    now[2] = steady.tv_sec * 1000000000LL + steady.tv_nsec;
    localtime_r(&wall.tv_sec, &local);
    return strftime(label, 32, "%I:%M:%S %p", &local);
}

// The next program starts this one again by the name in TS_RATTLE_BIN.
void ts_exec(char *const args[], const char *self) {
    setenv("TS_RATTLE_BIN", self, 1);
    execvp(args[0], args);
}

// Whoever waits for a process also waits until the kernel has taken its memory apart, 4 ms
// for 150 MB. A child that shares the memory and ends after this process does that instead.
// It holds nothing open but the pipe that tells it.
static int last_user(void *pipe) {
    char none;
    dup2((int)(intptr_t)pipe, 0);
    syscall(SYS_close_range, 1, ~0U, 0);
    while (read(0, &none, 1) < 0 && errno == EINTR) {}
    _exit(0);
}

// Call this right before the exit. The child becomes one of process 1, which in a container
// can be a program that never collects it. So do this only for those known to.
void ts_leave_memory(void) {
    static const char *const collect[] = {"systemd\n", "init\n", "docker-init\n", "tini\n", "dumb-init\n",
                                          "bash\n", "sh\n"};
    static char stack[16 << 10] __attribute__((aligned(16)));
    char first[32] = "";
    int file = open("/proc/1/comm", O_RDONLY | O_CLOEXEC);
    if (file < 0) return;
    ssize_t size = read(file, first, sizeof first - 1);
    close(file);
    int known = 0;
    for (size_t i = 0; size > 0 && i < sizeof collect / sizeof *collect; i++) known |= !strcmp(first, collect[i]);
    int pipe[2];
    if (!known || pipe2(pipe, O_CLOEXEC)) return;
    // The child has no thread data of its own, so no signal handler may run in it.
    sigset_t all;
    sigfillset(&all);
    pthread_sigmask(SIG_BLOCK, &all, NULL);
    clone(last_user, stack + sizeof stack, CLONE_VM, (void *)(intptr_t)pipe[0]);
}
