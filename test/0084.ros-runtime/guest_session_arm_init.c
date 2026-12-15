/* Test-only PID 1 in a disk-backed Linux guest. VM, driver and provisioner
   run with non-root identities. Never modify the SDK Wasm under test. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/vfs.h>
#include <sys/ioctl.h>
#include <sys/reboot.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <sys/utsname.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

static uint64_t now_ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return 0;
    return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;
}

static int read_bytes(int fd, void *buffer, size_t length) {
    unsigned char *p=buffer;
    size_t offset=0;
    while (offset<length) {
        ssize_t n=read(fd,p+offset,length-offset);
        if (!n) return offset ? -1 : 0;
        if (n<0) { if (errno==EINTR) continue; return -1; }
        offset+=(size_t)n;
    }
    return 1;
}

static int write_bytes(int fd, const void *buffer, size_t length) {
    const unsigned char *p=buffer;
    while (length) {
        ssize_t n=write(fd,p,length);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) return 0;
        p+=n;
        length-=(size_t)n;
    }
    return 1;
}

static int relay(int fd, unsigned index) {
    unsigned char h[64], response[16000];
    char file[80];
    snprintf(file,sizeof file,"/fixtures/%u.packet",index);
    int f=open(file,O_RDONLY);
    if(f<0)return 0;
    int n=read(f,response,sizeof response);
    close(f);
    if(n<53 || read_bytes(fd,h,64)!=1 || memcmp(h,"WRSPEER1",8) || memcmp(h+8,response,32))return 0;
    uint32_t op,size;uint64_t deadline,seq;
    memcpy(&op,h+40,4);memcpy(&size,h+44,4);memcpy(&deadline,h+48,8);memcpy(&seq,h+56,8);
    if(op!=1||size||seq!=1||deadline<=now_ns() || deadline!=INT64_MAX)return 0;
    op|=0x80000000;size=n-32;
    memcpy(h+40,&op,4);memcpy(h+44,&size,4);
    return write_bytes(fd,h,64)&&write_bytes(fd,response+32,size);
}

static int run_case(unsigned index, const char *engine, const char *key) {
    int pair[2];
    if (socketpair(AF_UNIX,SOCK_STREAM,0,pair)) return 120;
    pid_t child=fork();
    if (child<0) return 121;
    if (!child) {
        close(pair[0]);
        char fd[32],option[32],image[80];
        snprintf(image,sizeof(image),"/fixtures/%u.wasm",index);
        snprintf(fd,sizeof(fd),"%d",pair[1]);
        snprintf(option,sizeof(option),"--runtime-%s",engine);
        int log=open("/work/child.log",O_WRONLY|O_CREAT|O_TRUNC,0644);
        int null=open("/dev/null",O_RDONLY);
        if (log<0 || null<0 || dup2(log,1)<0 || dup2(log,2)<0 || dup2(null,0)<0) _exit(122);
        close(log); close(null);
        if (setenv("WROS_TEST_AIMDK_PEER_FD",fd,1) || setgid(1000) || setuid(1000)) _exit(123);
        execl("/opt/provisioner","provisioner","/opt/vm","/opt/driver",image,"success",option,key,(char*)0);
        perror("exec provisioner"); _exit(124);
    }
    close(pair[1]);
    struct timeval timeout={100,0};
    setsockopt(pair[0],SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof(timeout));
    int ok=relay(pair[0],index);
    close(pair[0]);
    int status=0;
    if (waitpid(child,&status,0)!=child) return 125;
    if (!WIFEXITED(status) || WEXITSTATUS(status) || !ok) {
        FILE *f=fopen("/work/child.log","r");
        char msg[600];
        if (f) { for (unsigned i=0;i<32 && fgets(msg,sizeof(msg),f);++i) printf("GUEST %s",msg); fclose(f); }
        return WIFEXITED(status)&&WEXITSTATUS(status) ? WEXITSTATUS(status) : 126;
    }
    return 0;
}

int main(void) {
    mount("proc","/proc","proc",0,NULL);
    mount("sysfs","/sys","sysfs",0,NULL);
    struct statfs device_fs;
    if (statfs("/dev", &device_fs) || device_fs.f_type != 0xef53 || access("/dev/shm", F_OK) == 0 || access("/tmp", F_OK) == 0) return 1;
    chmod("/work",01777);
    int console=open("/dev/console",O_RDWR);
    struct termios attr;
    if (console<0 || tcgetattr(console,&attr)) return 1;
    cfmakeraw(&attr);
    if (tcsetattr(console,TCSANOW,&attr)) return 1;
    for (int i=0;i<3;++i) if (dup2(console,i)<0) return 1;
    if (console>2) close(console);
    setvbuf(stdout,NULL,_IOLBF,0);
    signal(SIGPIPE,SIG_IGN);
    struct utsname kernel;
    int timefd=open("/proc/self/ns/time",O_RDONLY|O_CLOEXEC);
    errno=0;
    int time_type=timefd>=0 ? ioctl(timefd,0xb703) : -1;
    int time_error=errno;
    struct stat ns={0};
    if (uname(&kernel) || timefd<0 || fstat(timefd,&ns)) return 1;
    printf("LINUX %s %s time namespace type=%d errno=%d dev=%ju ino=%ju\n",
           kernel.machine,kernel.release,time_type,time_error,(uintmax_t)ns.st_dev,(uintmax_t)ns.st_ino);
    close(timefd);

    for(char **v=(char *[]){"TMPDIR","TEMP","TMP","HOME",NULL};*v;++v)setenv(*v,"/work",1);
    chdir("/work");
    setenv("WROS_TEST_SYSTEM_QEMU","1",1);
#ifdef WROS_MATRIX_AOT_POLICY
    if (setenv("WROS_TEST_STATE_AOT_POLICY", WROS_MATRIX_AOT_POLICY, 1)) return 1;
    printf("AOT_POLICY %s\n", WROS_MATRIX_AOT_POLICY);
#endif
    FILE *list=fopen("/fixtures/index","r");
    char key[256],tag[128];
    unsigned index,count=0;
    while(list && fscanf(list,"%u %255s %127s",&index,key,tag)==3) {
        for(int aot=0;aot<2;aot++) {
            const char *engine=aot?"aot":"int";
            int code=run_case(index,engine,key);
            if(code){printf("DRIVER_FAIL %u %s %s %d\n",index,engine,tag,code);goto done;}
            printf("PASS %u %s %s\n",index,engine,tag);++count;
        }
    }
    printf("STATE_DONE %u\n",count);
done:
    fflush(stdout); tcdrain(1); usleep(300000); sync(); reboot(RB_POWER_OFF);
    return 0;
}
