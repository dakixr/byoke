// What needs code between fork and exec, or a thread of its own.
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#include <sys/event.h>
#else
#define _GNU_SOURCE
#include <sys/prctl.h>
#endif
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

// The daemon holds back the signals it watches. Programs it opens expect them.
static void usual_signals(void) {
    sigset_t none;
    sigemptyset(&none);
    sigprocmask(SIG_SETMASK,&none,NULL);
    signal(SIGINT,SIG_DFL); signal(SIGTERM,SIG_DFL); signal(SIGHUP,SIG_DFL);
}

int32_t yb_autostart(const char *path,size_t len,const char *env,size_t n) {
    char exe[PATH_MAX];
    if(!len || len>=sizeof(exe) || !n || env[n-1]) return -1;
    memcpy(exe,path,len); exe[len]=0;
    char *vars[64]={0};
    size_t count=0;
    for(size_t j=0;j<n && count<63;j+=strlen(env+j)+1) if(env[j]) vars[count++]=(char*)env+j;
    pid_t pid=fork();
    if(pid<0) return -1;
    if(pid==0) {
        if(setsid()<0) _exit(1);
        pid_t child=fork();
        if(child!=0) _exit(child<0?1:0);
        int fd=open("/dev/null",O_RDWR);
        if(fd<0 || chdir("/")) _exit(1);
        for(int i=0;i<3;i++) if(dup2(fd,i)<0) _exit(1);
        if(fd>2) close(fd);
        usual_signals();
        char *argv[]={exe,"serve","--daemon",NULL};
        execve(exe,argv,vars);
        _exit(127);
    }
    int status=0;
    while(waitpid(pid,&status,0)<0 && errno==EINTR) {}
    return status;
}

int32_t yb_browser(const char *url,size_t n) {
    char address[256];
    if(n>=sizeof(address)) return -1;
    memcpy(address,url,n);
    address[n]=0;
#ifdef __APPLE__
    const char *program="open";
#else
    const char *program="xdg-open";
#endif
    pid_t pid=fork();
    if(pid<0) return -1;
    if(!pid) {
        usual_signals();
        execlp(program,program,address,(char*)NULL);
        _exit(127);
    }
    int status;
    while(waitpid(pid,&status,0)<0) if(errno!=EINTR) return -1;
    return status;
}

// Open a document in its default app. 1: missing, 2: a link to another type, -1: no opener.
int32_t yb_document(const char *path,size_t n) {
    char name[PATH_MAX],real[PATH_MAX];
    struct stat st;
    if(n>=sizeof(name)) return 1;
    memcpy(name,path,n);
    name[n]=0;
    if(!realpath(name,real) || stat(real,&st) || !S_ISREG(st.st_mode)) return 1;
    const char *want=strrchr(name,'.'),*have=strrchr(real,'.');
    if(!want || !have || strcasecmp(want,have)) return 2;
#ifdef __APPLE__
    const char *program="/usr/bin/open";
#else
    const char *program="xdg-open";
#endif
    int failed[2];
    if(pipe(failed)) return -1;
    fcntl(failed[0],F_SETFD,FD_CLOEXEC); fcntl(failed[1],F_SETFD,FD_CLOEXEC);
    pid_t pid=fork();
    if(!pid) {
        // The opener outlives this call, so it must not become the daemon's child.
        if(fork()) _exit(0);
        setsid();
        usual_signals();
        execlp(program,program,real,(char*)NULL);
        ssize_t ignored=write(failed[1],"x",1); (void)ignored;
        _exit(127);
    }
    close(failed[1]);
    char byte; ssize_t got=0;
    if(pid>0) {
        while(waitpid(pid,NULL,0)<0 && errno==EINTR);
        while((got=read(failed[0],&byte,1))<0 && errno==EINTR);
    }
    close(failed[0]);
    return pid<0 || got ? -1 : 0;
}

#ifdef __APPLE__
static void *watch_parent(void *parent) {
    int k=kqueue();
    pid_t pid=(pid_t)(intptr_t)parent;
    struct kevent change, event;
    EV_SET(&change,pid,EVFILT_PROC,EV_ADD,NOTE_EXIT,0,NULL);
    if(pid<=1 || k<0 || kevent(k,&change,1,NULL,0,NULL)<0 || pid!=getppid()) _exit(1);
    while(kevent(k,NULL,0,&event,1,NULL)<0 && errno==EINTR) {}
    _exit(1);
}
#endif
// A worker must not outlive its daemon, whatever it is doing.
int32_t yb_follow_parent(int32_t parent) {
    if(!parent) parent=getppid();
#ifdef __APPLE__
    pthread_t watcher;
    if(pthread_create(&watcher,NULL,watch_parent,(void*)(intptr_t)parent)) return -1;
    pthread_detach(watcher);
#else
    prctl(PR_SET_PDEATHSIG,SIGKILL);
#endif
    // It may have ended before this call.
    return getppid()==parent ? 0 : -1;
}
