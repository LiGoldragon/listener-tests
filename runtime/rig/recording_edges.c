/* Fault boundaries for a single private Nexus process, never linked into Listener.
 * Arm only the file descriptor whose procfs path equals the test's target link.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

static int armed(int fd, const char *key) {
    const char *target = getenv(key);
    if (!target) return 0;
    char wanted[PATH_MAX], actual[PATH_MAX], descriptor[64];
    ssize_t n = readlink(target, wanted, sizeof(wanted));
    if (n <= 0 || n >= (ssize_t)sizeof(wanted)) return 0;
    snprintf(descriptor, sizeof descriptor, "/proc/self/fd/%d", fd);
    ssize_t m = readlink(descriptor, actual, sizeof(actual));
    return n == m && !memcmp(wanted, actual, (size_t)n);
}
static void observed(void) {
    const char *name = getenv("RIG_EDGE_OBSERVED");
    if (name) {
        int fd = open(name, O_WRONLY | O_CLOEXEC | O_CREAT, 0600);
        if (fd >= 0) close(fd);
    }
}
/* A private scenario arms the first Opus header sync, before Began.
 * The link is one-shot; neither another sync nor another job can take it. */
static int admitting(int fd) {
    const char *target = getenv("RIG_ADMIT_DIRECTORY");
    if (!target) return 0;
    char wanted[PATH_MAX], actual[PATH_MAX], descriptor[64];
    ssize_t n = readlink(target, wanted, sizeof(wanted));
    if (n <= 0 || n >= (ssize_t)sizeof(wanted)) return 0;
    snprintf(descriptor, sizeof descriptor, "/proc/self/fd/%d", fd);
    ssize_t m = readlink(descriptor, actual, sizeof(actual));
    return m > n + 6 && m < (ssize_t)sizeof(actual) && actual[n] == '/'
        && !memcmp(wanted, actual, (size_t)n)
        && !memchr(actual + n + 1, '/', (size_t)(m - n - 1))
        && !memcmp(actual + m - 5, ".opus", 5)
        && unlink(target) == 0;
}
ssize_t write(int fd, const void *bytes, size_t count) {
    if (armed(fd, "RIG_FULL_TARGET")) {
        observed();
        errno = ENOSPC;
        return -1;
    }
    return syscall(SYS_write, fd, bytes, count);
}
int fdatasync(int fd) {
    if (armed(fd, "RIG_FINISH_TARGET") || admitting(fd)) {
        observed();
        const char *gate = getenv("RIG_FINISH_GATE");
        if (gate) {
            int wait;
            do { wait = open(gate, O_RDONLY | O_CLOEXEC); } while (wait < 0 && errno == EINTR);
            if (wait >= 0) {
                char release;
                ssize_t received;
                do { received = read(wait, &release, 1); } while (received < 0 && errno == EINTR);
                close(wait);
            }
        }
    }
    return (int)syscall(SYS_fdatasync, fd);
}
