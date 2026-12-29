/* Integration-test init for an isolated guest. The production VM, native driver
   and WrosDeployer all run on the guest kernel and retain their own checks. */
#define _GNU_SOURCE
#include <asm/hwcap.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/auxv.h>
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
    if (statfs("/dev", &device_fs) || device_fs.f_type != 0xef53 || access("/dev/shm", F_OK) == 0)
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
#if defined(__aarch64__)
    printf("HWCAP2_MTE %d\n", !!(getauxval(AT_HWCAP2) & HWCAP2_MTE));
#endif
    FILE *jobs = fopen("index", "r");
    char row[16384];
    while (jobs && fgets(row, sizeof row, jobs)) {
        char *mode = strtok(row, " \n");
        unsigned count = atoi(strtok(NULL, " \n"));
        char *args[256] = {"/opt/vm"};
        for (int i = 1; i < 255; i++)
            if (!(args[i] = strtok(NULL, " \n")))
                break;
        int in[2], out[2];
        if (pipe(in) || pipe(out))
            return 2;
        int pid = fork();
        if (!pid) {
            if (setgid(1000) || setuid(1000) || dup2(in[0], 0) < 0 || dup2(out[1], 1) < 0)
                _exit(125);
            close(in[0]);
            close(in[1]);
            close(out[0]);
            close(out[1]);
            alarm(900);
            execv(args[0], args);
            _exit(127);
        }
        close(in[0]);
        close(out[1]);
        printf("READY %s %u\n", mode, count);
        for (unsigned i = 0; i < count; ++i) {
            uint8_t packet[52];
            uint32_t result;
            char line[120];
            if (!fgets(line, sizeof line, stdin) || strlen(line) != 105)
                return 3;
            for (unsigned j = 0; j < 52; j++)
                if (sscanf(line + 2 * j, "%2hhx", &packet[j]) != 1)
                    return 4;
            if (write(in[1], packet, 52) != 52 || read(out[0], &result, 4) != 4)
                return 5;
            printf("REPLY %u %u\n", i, result);
        }
        close(in[1]);
        close(out[0]);
        int status;
        if (waitpid(pid, &status, 0) != pid || !WIFEXITED(status) || WEXITSTATUS(status) != 0)
            return 6;
        printf("DONE %s\n", mode);
    }
    printf("RELAY_PASS\n");
    fflush(stdout);
    sync();
    reboot(RB_POWER_OFF);
    return 0;
}
