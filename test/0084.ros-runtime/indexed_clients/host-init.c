/* Minimal disk-backed test guest. Only local SDK fixtures are executed. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/utsname.h>
#include <sys/vfs.h>
#include <sys/wait.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

int main(void) {
    mount("proc", "/proc", "proc", 0, NULL);
    mount("sysfs", "/sys", "sysfs", 0, NULL);
    struct statfs device_fs;
    if (statfs("/dev", &device_fs) || device_fs.f_type != 0xef53 || access("/dev/shm", F_OK) == 0 ||
        access("/tmp", F_OK) == 0)
        return 1;
    chmod("/work", 01777);
    int console = open("/dev/console", O_RDWR);
    struct termios attr;
    if (console < 0 || tcgetattr(console, &attr))
        return 1;
    cfmakeraw(&attr);
    if (tcsetattr(console, TCSANOW, &attr))
        return 1;
    for (int i = 0; i < 3; ++i)
        if (dup2(console, i) < 0)
            return 1;
    if (console > 2)
        close(console);
    setvbuf(stdout, NULL, _IOLBF, 0);
    signal(SIGPIPE, SIG_IGN);
    struct utsname kernel;
    int timefd = open("/proc/self/ns/time", O_RDONLY | O_CLOEXEC);
    errno = 0;
    int time_type = timefd >= 0 ? ioctl(timefd, 0xb703) : -1;
    int time_error = errno;
    struct stat ns = {0};
    if (uname(&kernel) || timefd < 0 || fstat(timefd, &ns))
        return 1;
    printf("LINUX %s %s time namespace type=%d errno=%d dev=%ju ino=%ju\n", kernel.machine, kernel.release,
           time_type, time_error, (uintmax_t)ns.st_dev, (uintmax_t)ns.st_ino);
    close(timefd);

    for (char **v = (char *[]){"TMPDIR", "TEMP", "TMP", "HOME", NULL}; *v; ++v)
        setenv(*v, "/work", 1);
    chdir("/work");
    setenv("WROS_TEST_SYSTEM_QEMU", "1", 1);
    if (chdir("/fixtures"))
        return 1;
    FILE *jobs = fopen("index", "r");
    char row[32768];
    static char buf[262144], oracle[262144];
    int passed = 0, failed = 0;
    while (jobs && fgets(row, sizeof(row), jobs)) {
        char *key = strtok(row, " \n"), *want = strtok(NULL, " \n");
        if (!key || !want)
            return 2;
        int expected = atoi(want);
        char *args[1100] = {"/opt/vm"};
        for (int i = 1; i < 1099; i++)
            if (!(args[i] = strtok(NULL, " \n")))
                break;
        int output = !strncmp(key, "send-", 5), count = 1;
        while (args[count])
            count++;
        if (!args[1] || !args[count - 1])
            return 2;
        int err = open("/work/stderr", O_RDWR | O_CREAT | O_TRUNC, 0600);
        int f = open("/work/capture", O_RDWR | O_CREAT | O_TRUNC, 0600);
        int pid = fork();
        if (!pid) {
            if (setgid(1000) || setuid(1000) || dup2(output ? err : f, 2) < 0 || dup2(f, 1) < 0)
                _exit(126);
            close(f);
            close(err);
            alarm(2700);
            execv(args[0], args);
            _exit(127);
        }
        int status = 0;
        if (pid < 1 || waitpid(pid, &status, 0) != pid)
            return 3;
        lseek(f, 0, SEEK_SET);
        int n = read(f, buf, sizeof(buf) - 1);
        close(f);
        if (n < 0)
            return 4;
        buf[n] = 0;
        int ok = WIFEXITED(status) && WEXITSTATUS(status) == expected;
        close(err);
        if (output) {
            char path[256];
            snprintf(path, sizeof path, "%s.out", args[count - 1]);
            int ref = open(path, O_RDONLY);
            int len = read(ref, oracle, sizeof(oracle));
            close(ref);
            ok = ok && len > 0 && len == n && n < (int)sizeof(buf) - 1 && !memcmp(oracle, buf, n);
        }
        int wasi = !strncmp(key, "wasi__", 6);
        if (expected == 122) {
            const char *target = wasi                        ? "Memory tag mismatch in memory 0"
                                 : strstr(key, "second-tag") ? "Memory tag mismatch in memory 2"
                                                             : "Memory tag mismatch in memory 1";
            ok = ok && strstr(buf, target) && strstr(buf, "Exit status: 122") &&
                 strstr(buf, "[crash] memory-protection");
        }
        if (!strncmp(key, "state-tag-", 10)) {
            const char *addr = !strncmp(key + 10, "32-", 3) ?
                "Pointer: 251659273\n" : "Pointer: 1152640029630137353\n";
            ok = ok && expected == 122 && strstr(buf, "Reason: memory tag mismatch\n") &&
                 strstr(buf, "Memory index: 1\n") && strstr(buf, addr) &&
                 strstr(buf, "Granule: 1040\n") && strstr(buf, "Pointer tag: 0\n") &&
                 strstr(buf, "Allocation tag: 1\n");
        }
        if (wasi) {
            if (strstr(key, "-0-"))
                ok = ok && n == 8 && !memcmp(buf, "MT-WASI\n", 8);
            else
                ok = ok && !strstr(buf, "MT-WASI");
            if (expected == 122)
                ok = ok && strstr(buf, "Memory index: 0\n") &&
                     (strstr(buf, "Reason: host interface memory tag mismatch\n") ||
                      strstr(buf, "Reason: memory tag mismatch\n"));
        }
        if (expected == 0 || expected == 37)
            ok = ok && !strstr(buf, "[crash]");

        if (expected == 121)
            ok = ok && strstr(buf, "Exit status: 121") &&
                 strstr(buf, strstr(key, "unaligned") ? "unaligned atomic memory access"
                                                      : "memory access out of bounds");
        if (ok) {
            passed++;
            printf("PASS %s %d\n", key, expected);
        } else {
            failed++;
            printf("FAIL %s %d %d %.384s\n", key, status, expected, buf);
        }
    }
    printf("MATRIX_DONE %d %d\n", passed, failed);
    fflush(stdout);
    sync();
    reboot(RB_POWER_OFF);
    return 0;
}
