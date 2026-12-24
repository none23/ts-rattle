// Child processes for the mapper transport and compiler API fixtures.
// Pass their original argument vector directly, without a shell.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/futex.h>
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
#include <sys/prctl.h>
#include <sys/socket.h>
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

static int ts_read_text(const char *path, char *text, size_t size) {
    int file = open(path, O_RDONLY | O_CLOEXEC);
    if (file < 0) return -1;
    ssize_t count = read(file, text, size - 1);
    close(file);
    text[count > 0 ? count : 0] = 0;
    return count > 0 ? 0 : -1;
}

// The compiler heap has a fixed address so a handle needs no base. It
// reserves address space only. Pages arrive as they are first written.
int ts_map(size_t at, size_t size) {
    void *p = mmap((void *)at, size, PROT_READ | PROT_WRITE,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_FIXED_NOREPLACE, -1, 0);
    if (p != (void *)at) return 1;
    // Where huge pages are for everyone, asking for them again only makes the kernel stop
    // and move memory for each one when there are none left.
    static char modes[32];
    if (!modes[0]) ts_read_text("/sys/kernel/mm/transparent_hugepage/enabled", modes, sizeof modes);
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

// Put a copy of these pages in their place, in huge pages.
void ts_own(size_t from, size_t to) {
    size_t size = to - from, huge = 2 << 20;
    char *room = mmap(NULL, size + huge, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (room == MAP_FAILED) return;
    size_t before = -(size_t)room & (huge - 1);
    char *copy = room + before;
    madvise(copy, size, MADV_HUGEPAGE);
    memcpy(copy, (void *)from, size);
    // The old pages may be gone if this fails.
    if (mremap(copy, size, size, MREMAP_MAYMOVE | MREMAP_FIXED, (void *)from) != (void *)from) _exit(1);
    if (before) munmap(room, before);
    munmap(copy + size, huge - before);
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

// Some machines have cores that are much slower than others, and Linux runs a process on any of
// them. Stay on the fast ones while they have room for this many more, and also what starts from
// here. When the machine is busy, all others are of use too.
void ts_prefer_fast_cores(int count) {
    static cpu_set_t all, fast;
    static int found = -1;
    char text[1024];
    if (found < 0) {
        found = 0;
        // Such as 0-7,16-23
        if (ts_read_text("/sys/devices/cpu_core/cpus", text, sizeof text) || sched_getaffinity(0, sizeof all, &all)) return;
        for (char *at = text; *at >= '0' && *at <= '9'; at += *at == ',') {
            long first = strtol(at, &at, 10), last = *at == '-' ? strtol(at + 1, &at, 10) : first;
            for (; first <= last; first++) CPU_SET(first, &fast);
        }
        CPU_AND(&fast, &fast, &all);
        if (!CPU_EQUAL(&fast, &all)) found = CPU_COUNT(&fast);
    }
    // Such as 0.20 0.18 0.12 1/800, with how many run now, and this one is one of them.
    char *running;
    if (!found || ts_read_text("/proc/loadavg", text, sizeof text) || !(running = strchr(text, '/'))) return;
    while (running > text && running[-1] != ' ') running--;
    sched_setaffinity(0, sizeof all, atoi(running) - 1 + count <= found ? &fast : &all);
}

// Continue in copies of this process too, and return the number of each: 0 in the first one,
// or -1 if it stays alone. A copy writes its results to a room of its own, and the first process
// sees them there. A page that the first process changes is its own from then on. A channel goes
// both ways between the first process and a copy, and ends with the copy. The first process makes
// a few itself. It only makes one of many, which makes the others with their help.
// The heap has nothing from `free` to `end` yet, but there may be pages. They stay with the first
// process, and a copy gets new ones: to change a page that both have takes a copy of it.
int ts_start_workers(size_t at, size_t size, int count, int *channels, size_t free, size_t end) {
    int memories[count], ends[count][2], number = 0, ready = 0, started = 0;
    for (int i = 1; i < count; i++, ready++) {
        void *room = (void *)(at + (i - 1) * size);
        if ((memories[i] = memfd_create("ts-rattle", MFD_CLOEXEC)) < 0) break;
        if (ftruncate(memories[i], size)
            || mmap(room, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_NORESERVE | MAP_FIXED, memories[i], 0) != room
            || socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, ends[i])) {
            close(memories[i]);
            break;
        }
    }
    ts_prefer_fast_cores(count);
    madvise((void *)free, end - free, MADV_DONTFORK);
    // This process still has to start those before number + left.
    for (int left = ready + 1 == count ? count : 1; left > 1;) {
        int theirs = number ? left / 2 : count > 4 ? left - 1 : 1, parent = getpid(), pid = fork();
        if (pid) {
            left -= theirs;
            started |= pid > 0;
            continue;
        }
        // It ends with its parent, whatever happens to that one.
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != parent || (!number && ts_map(free, end - free))) _exit(1);
        number += left - theirs;
        left = theirs;
        started = 0;
    }
    if (!number) madvise((void *)free, end - free, MADV_DOFORK);
    for (int i = 1; i <= ready; i++) {
        void *room = (void *)(at + (i - 1) * size);
        if (i == number
            && mmap(room, size, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_NORESERVE | MAP_FIXED, memories[i], 0) != room) {
            _exit(1);
        }
        close(memories[i]);
        // The one of the first process, and the one of the worker.
        if (number) close(ends[i][0]);
        if (i != number) close(ends[i][1]);
        channels[i - 1] = ends[i][number != 0];
    }
    if (number) {
        // The first process does the work of a worker that fails, and then reports the failure.
        int none = open("/dev/null", O_RDWR | O_CLOEXEC);
        for (int i = 0; i < 3; i++) dup2(none, i);
    } else if (!started) {
        for (int i = 1; i <= ready; i++) close(ends[i][0]);
        return -1;
    }
    return number;
}

// Whether the other end of a worker's channel is gone.
int ts_ended(int channel) {
    struct pollfd end = { .fd = channel };
    return poll(&end, 1, 0) > 0;
}

unsigned ts_process(void) { return getpid(); }

// Whether a process has ended, even if nobody has asked for its result yet.
int ts_process_ended(unsigned pid) {
    int process = syscall(SYS_pidfd_open, pid, 0);
    if (process < 0) return errno == ESRCH;
    struct pollfd end = { .fd = process, .events = POLLIN };
    int ended = poll(&end, 1, 0) > 0;
    close(process);
    return ended;
}

// The other end reads no more after this, even if a later copy of this process has it too.
void ts_end_writes(int channel) { shutdown(channel, SHUT_WR); }

// Memory that is the same for this process and its later copies. It starts with what is there.
int ts_share(size_t at, size_t used, size_t size) {
    void *p = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (p == MAP_FAILED) return 0;
    if (used) {
        ts_fill((size_t)p, used);
        memcpy(p, (void *)at, used);
    }
    return mremap(p, size, size, MREMAP_MAYMOVE | MREMAP_FIXED, (void *)at) == (void *)at;
}

// Sleep while a shared word has this value, for some milliseconds at most.
void ts_sleep(uint32_t *word, uint32_t value, int most) {
    struct timespec time = { .tv_nsec = most * 1000000L };
    syscall(SYS_futex, word, FUTEX_WAIT, value, &time, NULL, 0);
}
void ts_wake(uint32_t *word) { syscall(SYS_futex, word, FUTEX_WAKE, INT_MAX, NULL, NULL, 0); }

// Nothing that somebody may wait for stays open while the kernel takes the memory apart.
void ts_end_worker(void) {
    syscall(SYS_close_range, 0, ~0U, 0);
    // Those that it started would end with it.
    while (wait(NULL) > 0 || errno == EINTR) {}
    _exit(0);
}

// A second process with the same memory. It asks for the next pages of the heap before the
// compiler gets to them: a page takes 0.5 us, and 150 MB have 38,000. It ends after this
// process, so that the kernel takes the memory apart when nobody waits for it any more.
struct pages { _Atomic size_t used, ready; };
static struct { struct pages *heap; int end; pid_t id; } helper;

static int stay_ahead(void *stack) {
    (void)stack;
    enum { AHEAD = 4 << 20, STEP = 512 << 10 };
    // It holds nothing open but the pipe that ends with the compiler.
    struct pollfd end = { .fd = 0 };
    dup2(helper.end, 0);
    syscall(SYS_close_range, 1, ~0U, 0);
    size_t ready = helper.heap->ready;
    do {
        size_t used;
        while (ready < (used = helper.heap->used) + AHEAD) {
            if (ready < used) ready = used & ~(size_t)4095;
            ts_fill(ready, STEP);
            helper.heap->ready = ready += STEP;
        }
    } while (poll(&end, 1, 1) == 0 || errno == EINTR);
    _exit(0);
}

int ts_start_helper(struct pages *heap) {
    static char stack[16 << 10] __attribute__((aligned(16)));
    int ends[2];
    if (pipe2(ends, O_CLOEXEC)) return 0;
    helper.heap = heap;
    helper.end = ends[0];
    // It has no thread data of its own, so no signal handler may run in it.
    sigset_t all, before;
    sigfillset(&all);
    pthread_sigmask(SIG_BLOCK, &all, &before);
    helper.id = clone(stay_ahead, stack + sizeof stack, CLONE_VM, NULL);
    pthread_sigmask(SIG_SETMASK, &before, NULL);
    // This end stays open until the exit.
    close(helper.id < 0 ? ends[1] : ends[0]);
    return helper.id > 0;
}

// Call this right before the exit. The helper becomes a child of process 1, which in a
// container can be a program that never collects it. So only those known to get it.
void ts_leave_helper(void) {
    static const char *const collect[] = {"systemd\n", "init\n", "docker-init\n", "tini\n", "dumb-init\n",
                                          "bash\n", "sh\n"};
    if (helper.id <= 0) return;
    char first[32] = "";
    int file = open("/proc/1/comm", O_RDONLY | O_CLOEXEC);
    ssize_t size = file < 0 ? 0 : read(file, first, sizeof first - 1);
    for (size_t i = 0; size > 0 && i < sizeof collect / sizeof *collect; i++) if (!strcmp(first, collect[i])) return;
    kill(helper.id, SIGKILL);
    waitpid(helper.id, NULL, __WALL);
}
