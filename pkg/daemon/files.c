// Access each component relative to an already opened directory. No path
// re-resolution between containment checks and the read, even during renames.
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#else
#define _GNU_SOURCE
#endif
#include <sys/stat.h>
#include <fcntl.h>
#include <dirent.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <errno.h>
#include <string.h>
#include <limits.h>

static int beneath(const char *root,size_t n,const char *path,size_t m,int directory) {
    char base[PATH_MAX], rel[PATH_MAX];
    if(!n || root[0]!='/' || n>=sizeof(base) || m>=sizeof(rel) || (m && path[0]=='/') ||
       memchr(root,0,n) || (m && memchr(path,0,m))) return -1;
    memcpy(base,root,n); base[n]=0;
    if(m) memcpy(rel,path,m);
    rel[m]=0;
    int fd=open(base,O_RDONLY|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    char *save=NULL, *part=strtok_r(rel,"/",&save);
    while(fd>=0 && part) {
        if(!strcmp(part,"..")) {close(fd); return -1;}
        char *next=strtok_r(NULL,"/",&save);
        int target=openat(fd,part,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK|((next || directory)?O_DIRECTORY:0));
        close(fd);
        fd=target;
        part=next;
    }
    return fd;
}

int64_t yb_list(const char *root,size_t n,const char *path,size_t m,char *out,size_t cap) {
    int fd=beneath(root,n,path,m,1);
    if(fd<0) return -1;
    DIR *dir=fdopendir(fd);
    if(!dir) {close(fd); return -1;}
    struct dirent *entry;
    size_t used=0;
    while((entry=readdir(dir))) {
        const char *name=entry->d_name;
        if(!strcmp(name,".") || !strcmp(name,"..")) continue;
        struct stat st;
        if(fstatat(fd,name,&st,AT_SYMLINK_NOFOLLOW)) continue;
        if(!S_ISREG(st.st_mode) && !S_ISDIR(st.st_mode)) continue;
        size_t len=strlen(name);
        if(len+2>cap-used) break;
        out[used++]=S_ISDIR(st.st_mode)?'d':'f';
        memcpy(out+used,name,len+1); used+=len+1;
    }
    closedir(dir);
    return used;
}

int64_t yb_file(const char *root,size_t n,const char *path,size_t m,char *out,size_t cap) {
    int fd=beneath(root,n,path,m,0);
    if(fd<0) return -1;
    struct stat st;
    if(fstat(fd,&st) || !S_ISREG(st.st_mode) || st.st_size<0 || (uint64_t)st.st_size>cap) {close(fd);return -1;}
    size_t used=0;
    while(used<(size_t)st.st_size) {
        ssize_t got=read(fd,out+used,(size_t)st.st_size-used);
        if(got<0 && errno==EINTR) continue;
        if(got<=0) break;
        used+=got;
    }
    close(fd);
    return used;
}

int32_t yb_dir(const char *p,size_t n) {
    char path[PATH_MAX];
    if(!n || p[0]!='/' || n>=sizeof(path) || memchr(p,0,n)) return 0;
    memcpy(path,p,n); path[n]=0;
    struct stat s;
    return !stat(path,&s) && S_ISDIR(s.st_mode) && !access(path,R_OK|X_OK);
}
// Guard project-local configuration against a workspace pointing at HOME.
int32_t yb_project(const char *p,size_t n) {
    char root[PATH_MAX];
    const char *home=getenv("HOME");
    if(!home || !yb_dir(p,n)) return 0;
    memcpy(root,p,n); root[n]=0;
    struct stat a,b;
    return !stat(home,&a) && !stat(root,&b) && (a.st_dev!=b.st_dev || a.st_ino!=b.st_ino);
}
// Never use a multipart filename as a path. Atomic replacement also avoids
// writing through a symlink or hard link created by a workspace command.
int32_t yb_materialize(const char *at,size_t m,const char *id,size_t n,const char *data,size_t len) {
    if(!m || m>=PATH_MAX || n!=28 || memcmp(id,"upl_",4)) return -1;
    for(size_t i=4;i<n;i++) if(!memchr("0123456789abcdef",id[i],16)) return -1;
    char name[29],base[PATH_MAX];
    memcpy(name,id,n); name[n]=0;
    memcpy(base,at,m); base[m]=0;
    int root=open(base,O_RDONLY|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    if(root<0) return -1;
    mkdirat(root,"uploads",0700);
    int dir=openat(root,"uploads",O_RDONLY|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    close(root);
    if(dir<0) return -1;
    unlinkat(dir,".incoming",0);
    int fd=openat(dir,".incoming",O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC,0600);
    int result=-1;
    if(fd>=0) {
        int ok=write(fd,data,len)==(ssize_t)len;
        if(!close(fd) && ok) result=renameat(dir,".incoming",dir,name);
        if(result) unlinkat(dir,".incoming",0);
    }
    close(dir);
    return result;
}
