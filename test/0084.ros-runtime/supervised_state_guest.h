/* Test-only PID 1 support for the signed state matrix. */
#if !defined(WROS_MATRIX_STREAM) || !defined(CONTRACT)
#error Missing test frame count or contract
#endif
#include <sys/un.h>
#include <sys/resource.h>
#define PEER_ROOT "/site/robot-state-peers"
#define PEER_SOCKET PEER_ROOT "/" CONTRACT
/* Open the immutable stream before dropping privileges. After bind, restore
   the parent directory to root ownership before the supervisor is launched. */
static pid_t start_peer(void) {
    int fd[2];
    if (pipe(fd))
        return -1;
    if (mkdir(PEER_ROOT, 0700) && errno != EEXIST)
        return -1;
    if (chown(PEER_ROOT, 24003, 24003) || chmod(PEER_ROOT, 0700))
        return -1;
    unlink(PEER_SOCKET);
    int source = open("/fixtures/14.stream", O_RDONLY | O_CLOEXEC);
    if (source < 0)
        return -1;
    pid_t pid = fork();
    if (pid < 0)
        return -1;
    if (!pid) {
        close(fd[0]);
        if (setgid(24003) || setuid(24003))
            _exit(101);
        int server = socket(AF_UNIX, SOCK_STREAM, 0);
        struct sockaddr_un address = {.sun_family = AF_UNIX, .sun_path = PEER_SOCKET};
        if (server < 0 || bind(server, (void *)&address, sizeof(address)) || listen(server, 1))
            _exit(102);
        if (write(fd[1], "R", 1) != 1)
            _exit(103);
        close(fd[1]);
        int child = accept(server, NULL, NULL);
        if (child < 0)
            _exit(104);
        int ok = relay_stream(child, source);
        if (ok) {
            char unused;
            if (read(child, &unused, 1) != 0)
                ok = 0;
        }
        close(child);
        close(server);
        close(source);
#ifdef WROS_MATRIX_TIMINGS
        if (ok && (relayed != WROS_MATRIX_STREAM || !first_request || last_reply < first_request))
            ok = 0;
        if (ok)
            printf("WINDOW first_ns=%" PRIu64 " last_ns=%" PRIu64 "\n", first_request, last_reply);
#endif
        if (ok)
            printf("SITE_READ uid=%u frames=%u\n", (unsigned)geteuid(), WROS_MATRIX_STREAM);
        _exit(ok ? 0 : 105);
    }
    close(fd[1]);
    close(source);
    char signal;
    if (read(fd[0], &signal, 1) != 1 || signal != 'R')
        return -1;
    close(fd[0]);
    if (chown(PEER_ROOT, 0, 0) || chmod(PEER_ROOT, 0755))
        return -1;
    return pid;
}

#define CG "/sys/fs/cgroup"
#define POOL CG "/qa/tasks"
static int store(const char *file, const char *data) {
    int f = open(file, O_WRONLY);
    if (f < 0 || write(f, data, strlen(data)) != (ssize_t)strlen(data) || close(f)) {
        perror(file);
        return 0;
    }
    return 1;
}
static int limits(const char *path) {
    char file[180];
    if (mkdir(path, 0755)) {
        perror(path);
        return 0;
    }
    snprintf(file, sizeof file, "%s/memory.max", path);
    if (!store(file, "939524096"))
        return 0;
    snprintf(file, sizeof file, "%s/memory.swap.max", path);
    if (!store(file, "0"))
        return 0;
    snprintf(file, sizeof file, "%s/cgroup.subtree_control", path);
    return store(file, "+memory +pids +cpu");
}
static int gate(void) {
    if (mount("none", CG, "cgroup2", 0, NULL)) {
        perror("mount cgroup2");
        return 0;
    }
    return store(CG "/cgroup.subtree_control", "+memory +pids +cpu") && limits(CG "/qa") && limits(POOL) &&
           !mkdir(CG "/qa/manager", 0755) && store(CG "/qa/manager/cgroup.procs", "0");
}
/* The disposable test authority only approves the fixed read-only fixtures
   staged by this harness. Compare both real receipts after shutdown. */
static int step(const char *dir, const char *engine, const char *approval, char *out) {
    char xml[224], pol[224], receipt[224], scratch[224];
    snprintf(xml, sizeof xml, "%s/bundle/supervised-%s.xml", dir, engine);
    snprintf(pol, sizeof pol, "%s/policies", dir);
    snprintf(scratch, sizeof scratch, "%s/scratch", dir);
    snprintf(receipt, sizeof receipt, "%s/%s-%s.json", dir, engine, approval ? "deploy" : "preview");
    int f = open("/work/capture", O_RDWR | O_CREAT | O_TRUNC, 0600);
    if (f < 0)
        return 0;
    uint64_t start = now_ns();
    pid_t pid = fork();
    if (pid < 0) {
        close(f);
        return 0;
    }
    if (!pid) {
        if (dup2(f, 1) < 0 || dup2(f, 2) < 0)
            _exit(125);
        close(f);
        char *argv[] = {"/opt/deployer",
                        "deploy",
                        xml,
                        "--policy-root",
                        pol,
                        "--cosign",
                        "/cell/cosign",
                        "--scratch-directory",
                        scratch,
                        "--runtime",
                        "/opt/vm",
                        "--runtime-elf-signer",
                        "/cell/approver.pem",
                        "--cgroup-parent",
                        POOL,
                        "--require-signed",
                        "--driver-root",
                        "/site",
                        "--max-risk",
                        "6",
                        "--audit-output",
                        receipt,
                        approval ? "--confirm-manifest" : "--print-approval",
                        (char *)approval,
                        NULL};
        execv(argv[0], argv);
        perror("exec");
        _exit(126);
    }
    int status = 0;
    struct rusage usage;
    if (wait4(pid, &status, 0, &usage) != pid)
        return 0;
    uint64_t end = now_ns();
    if (!start || end < start)
        return 0;
    lseek(f, 0, SEEK_SET);
    static char text[65536];
    ssize_t n = read(f, text, sizeof(text) - 1);
    close(f);
    if (n < 0)
        return 0;
    text[n] = 0;
    if (!WIFEXITED(status) || WEXITSTATUS(status)) {
        printf("FAILED %d %s\n", status, text);
        return 0;
    }
    /* Keep only the deployer's stage records. The next command truncates
       /work/capture. The independent verifier binds each record to its
       persisted attempt ID. Serial logging is outside the measured interval. */
    if ((size_t)n == sizeof(text) - 1)
        return 0;
    for (char *p = text, *nl; (nl = strchr(p, '\n')) != NULL; p = nl + 1) {
        if (!strncmp(p, "INFO deployment ", sizeof("INFO deployment ") - 1))
            printf("TRACE %.*s\n", (int)(nl - p), p);
    }
    printf("MEASURE %s %s %s begin_ns=%" PRIu64 " wall_ns=%" PRIu64 " user_us=%" PRIu64 " sys_us=%" PRIu64 "\n",
           dir, engine, approval ? "deploy" : "preview", start, end - start,
           (uint64_t)usage.ru_utime.tv_sec * 1000000 + usage.ru_utime.tv_usec,
           (uint64_t)usage.ru_stime.tv_sec * 1000000 + usage.ru_stime.tv_usec);
    if (!approval) {
        char *start = strstr(text, "\nAPPROVAL cell=");
        if (!start || sscanf(start, "\nAPPROVAL %79s", out) != 1 || strlen(out) != 69)
            return 0;
    } else
        printf("DEPLOYED %s %s %s\n", dir, engine, approval);
    return 1;
}
static int deploy(void) {
    umask(077);
    if (mkdir("/run", 0755) && errno != EEXIST)
        return 0;
    if (!gate())
        return 0;
    if (mkdir("/site/tracker/proc", 0755))
        return 0;
    puts("CGROUP_READY");
    FILE *index = fopen("/fixtures/index", "r");
    char key[72], dir[128], file[200], approval[80], engine[12];
    if (!index)
        return 0;
    int count = 0;
    while (fscanf(index, "%71s %11s", key, engine) == 2) {
        if (strspn(key, "abcdefghijklmnopqrstuvwxyz0123456789-_") != strlen(key) ||
            (strcmp(engine, "aot") && strcmp(engine, "int")))
            return 0;
        snprintf(dir, sizeof dir, "/cell/partners/%s", key);
        snprintf(file, sizeof file, "%s/scratch", dir);
        if (mkdir(file, 0700) && errno != EEXIST)
            return 0;
        for (int vm = 0; vm <= 1; vm++) {
            int uid = vm ? 10001 : 0;
            snprintf(file, sizeof file, "%s/%s", dir, vm ? "runtime-state" : "state");
            if (chown(file, uid, uid) || chmod(file, 0700))
                return 0;
            strcat(file, "/state");
            if (chown(file, uid, uid) || chmod(file, 0600))
                return 0;
        }
        pid_t peer = start_peer();
        if (peer < 0) {
            perror("peer");
            return 0;
        }
        if (!step(dir, engine, NULL, approval))
            return 0;
#ifdef WROS_MATRIX_STALE_APPROVAL
        /* Negative control: a different, well-formed approval must fail. */
        approval[5] = approval[5] == '0' ? '1' : '0';
#endif
        if (!step(dir, engine, approval, NULL))
            return 0;
        int status = 0;
        if (waitpid(peer, &status, 0) != peer || !WIFEXITED(status) || WEXITSTATUS(status))
            return 0;
        count++;
    }
    printf("DEPLOY_COMPLETE %d\n", count);
    return !ferror(index) && count == 6;
}
