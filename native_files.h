/* Optional text-file host. Only the command line supplies host paths. */
#include <errno.h>
#if !defined(_WIN32)
#include <unistd.h>
#include <fcntl.h>
#include <sys/stat.h>
#endif

static int host_argc;
static char **host_argv;
static const char *base_name(const char *path) {
    const char *slash = strrchr(path,'/');
    return slash ? slash+1 : path;
}
static void configure_files(int argc, char **argv) {
    if (argc%2 == 0) fatal("expected --allow-read PATH or --allow-write PATH");
#if !defined(O_NOFOLLOW)
    if (argc>1) fatal("file grants require POSIX O_NOFOLLOW");
#endif
    for (int i=1; i<argc; i+=2) {
        if (strcmp(argv[i],"--allow-read") && strcmp(argv[i],"--allow-write"))
            fatal("invalid file operation");
        const char *name = base_name(argv[i+1]);
        if (!*name || !strcmp(name,".") || !strcmp(name,"..")) fatal("invalid file name");
        for (int j=1; j<i; j+=2)
            if (!strcmp(argv[i],argv[j]) && !strcmp(name,base_name(argv[j+1])))
                fatal("duplicate file name for operation");
    }
    host_argc = argc;
    host_argv = argv;
}
static inline V file_error(const char *s) { return wrap(ERR,text(s,strlen(s))); }
#if defined(O_NOFOLLOW)
static const char *granted(V name,const char *flag) {
    for (int i=1; i<host_argc; i+=2) {
        const char *base = base_name(host_argv[i+1]);
        if (!strcmp(flag,host_argv[i]) && name->n == strlen(base) &&
            !memcmp(base,name->bytes,name->n)) return host_argv[i+1];
    }
    return NULL;
}
static V io_error(int code) {
    if (code == EEXIST) return file_error("AlreadyExists");
    if (code == ENOENT) return file_error("FileNotFound");
    if (code == EACCES || code == EPERM || code == ELOOP) return file_error("PermissionDenied");
    return file_error("IOError");
}
static int valid_utf8(V s) {
    for (size_t i=0; i<s->n;) {
        unsigned char c = (unsigned char)s->bytes[i++];
        if (c < 128) continue;
        if (c < 194 || c > 244) return 0;
        unsigned more = c<224 ? 1 : c<240 ? 2 : 3;
        if (more>s->n-i) return 0;
        unsigned char next = (unsigned char)s->bytes[i];
        if ((c==224 && next<160) || (c==237 && next>=160) ||
            (c==240 && next<144) || (c==244 && next>=144)) return 0;
        while (more--) if ((s->bytes[i++] & 192) != 128) return 0;
    }
    return 1;
}
#define FILE_LIMIT (4U*1024U*1024U)
static inline V read_text(V name) {
    const char *path = granted(name,"--allow-read");
    if (!path) return file_error("PermissionDenied");
    struct stat info;
    if (lstat(path,&info)) return io_error(errno);
    if (!S_ISREG(info.st_mode)) return file_error("PermissionDenied");
    int fd = open(path,O_RDONLY|O_NOFOLLOW|O_NONBLOCK);
    if (fd<0) return io_error(errno);
    if (fstat(fd,&info) || !S_ISREG(info.st_mode)) {
        close(fd);
        return file_error("PermissionDenied");
    }
    V out = fresh(TEXT);
    char buf[8192];
    for (;;) {
        ssize_t n = read(fd,buf,sizeof buf);
        if (!n) break;
        if (n<0 && errno==EINTR) continue;
        if (n<0 || out->n+(size_t)n>FILE_LIMIT) {
            int code = errno;
            release(out); close(fd);
            return n<0 ? io_error(code) : file_error("TooLarge");
        }
        append(out,buf,(size_t)n);
    }
    close(fd);
    if (!valid_utf8(out)) { release(out); return file_error("InvalidUtf8"); }
    if (out->n>=3 && !memcmp(out->bytes,"\357\273\277",3)) {
        out->n -= 3;
        memmove(out->bytes,out->bytes+3,out->n);
    }
    return wrap(OK,out);
}
static inline V write_text(V name,V data) {
    const char *path = granted(name,"--allow-write");
    if (!path) return file_error("PermissionDenied");
    if (data->n>FILE_LIMIT) return file_error("TooLarge");
    int fd = open(path,O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW,0600);
    if (fd<0) return io_error(errno);
    size_t offset = 0;
    while (offset<data->n) {
        ssize_t n = write(fd,data->bytes+offset,data->n-offset);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) { close(fd); return file_error("IOError"); }
        offset += (size_t)n;
    }
    if (close(fd)) return io_error(errno);
    return wrap(OK,integer((long)offset));
}
#else
static inline V read_text(V name) { (void)name; return file_error("PermissionDenied"); }
static inline V write_text(V name,V data) {
    (void)name; (void)data;
    return file_error("PermissionDenied");
}
#endif
