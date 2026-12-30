// SPDX-License-Identifier: BSD-2-Clause-Patent
// Heap-only vnode model used by the addon installation regression.
// No host paths are opened. Absolute strings here are keys in the table.
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <zlib.h>
#define XNU_TARGET_OS_OSX 1
#define Z_WAITOK 0
#define Z_ZERO 1
#define kalloc_data(n, flags) ((flags)&Z_ZERO ? calloc(1,(n)) : malloc(n))
#define kfree_data(p, n) do { assert((n)>0); free(p); } while(0)
#define NULLVP NULL
#define IO_NOAUTH 1
#define IO_UNIT 2
#define MNT_WAIT 1
#define FREAD 1
#define FWRITE 2
#define O_CREAT 4
#define O_TRUNC 8
#define O_NOFOLLOW 16
#ifndef CAST_USER_ADDR_T
typedef uintptr_t user_addr_t;
#define CAST_USER_ADDR_T(p) ((uintptr_t)(p))
#endif
#define VATTR_INIT(p) memset(p,0,sizeof(*(p)))
#define VATTR_SET(p,k,n) ((p)->k=(n))
#define VATTR_WANTED(p,k) ((void)0)
#define vfs_context_ucred(c) (c)
#define vfs_context_proc(c) (c)
#define vfs_context_current() 1
#define vfs_context_kernel() 2
typedef int proc_t;
typedef int vfs_context_t;
enum uio_seg { UIO_SYSSPACE };
enum { UIO_READ, UIO_WRITE };
struct vnode_attr { uint32_t va_mode; uint64_t va_data_size; };
struct mkdir_args { user_addr_t path; unsigned mode; };
typedef struct Node {
    char key[192];
    uint8_t *data;
    size_t length;
    unsigned mode;
    bool directory;
} Node;
typedef Node *vnode_t;
static Node nodes[96];
static const uint8_t *image;
static uint64_t image_len;
static const char *const program="/Applications/Fydetab.app/Contents/MacOS/Fydetab";
static const char *const launcher="/Library/LaunchAgents/org.fydetabduo.desktop.plist";
static const char *const tool="/Library/FydetabDuo/fydetab-wifi";
static const char *const saved="/Users/sample/Documents/untouched";
static uint8_t scratch_page[4096];
static unsigned syncs, removes, readback_faults, faults_seen;
static int native_gpu_bundle_protect_error;
static Node *lookup(const char *key, bool create) {
    assert(key && *key=='/' && !strstr(key,".."));
    Node *slot=NULL;
    for(size_t i=0;i<sizeof nodes/sizeof *nodes;i++) {
        if (!nodes[i].key[0]) { if (!slot) slot=&nodes[i]; }
        else if (!strcmp(nodes[i].key,key)) return &nodes[i];
    }
    if(!create) return NULL;
    assert(slot && strlcpy(slot->key,key,sizeof slot->key)<sizeof slot->key);
    return slot;
}
static bool has_parent(const char *key) {
    char name[192];
    assert(strlcpy(name,key,sizeof name)<sizeof name);
    char *end=strrchr(name,'/');
    if(!end || end==name) return false;
    *end=0; Node *n=lookup(name,false); return n && n->directory;
}
static int copyout(const char *s,user_addr_t addr,size_t n) {
    assert(addr==(uintptr_t)scratch_page+0xc00 && n<=192 && n==strlen(s)+1);
    memcpy((void *)addr,s,n); return 0;
}
static int mock_mkdir(proc_t p, const struct mkdir_args *a, int32_t *result) {
    const char *name=(const char *)a->path;
    assert(p==1 && a->mode==0755);
    if(lookup(name,false)) return EEXIST;
    if(!has_parent(name)) return ENOENT;
    lookup(name,true)->directory=true;
    *result=0;return 0;
}
#define mkdir mock_mkdir
static int vnode_open(const char *name,int flags,unsigned mode,int unused,vnode_t *out,vfs_context_t context) {
    const bool privateFile=!strncmp(name,"/private/var/ngpu/",18);
    assert(unused==0 && (flags&O_NOFOLLOW));
    assert(privateFile || !strncmp(name,"/Library/",9) || !strncmp(name,"/Applications/Fydetab.app/",26) || !strncmp(name,"/private/etc/bluetool/",22));
    assert(context==(privateFile?1:2));
    if(!has_parent(name))return ENOENT;
    Node *n=lookup(name,(flags&O_CREAT)!=0);
    if(!n)return ENOENT;
    assert(!n->directory);
    if(flags&FWRITE)assert(mode==0755 || mode==0644);
    // Leave old contents in place until the caller explicitly sets va_data_size.
    *out=n;return 0;
}
static int vnode_close(vnode_t n,int flags,int ctx) {
    assert(n && (flags==FREAD||flags==FWRITE) && ctx);return 0;
}
static int vnode_getattr(vnode_t n,struct vnode_attr *a,int ctx) {
    assert(ctx);a->va_data_size=n->length;a->va_mode=n->mode;return 0;
}
static int vnode_setattr(vnode_t n,struct vnode_attr *a,int ctx){
    assert(ctx && a->va_data_size<=n->length);
    n->length=a->va_data_size;n->mode=a->va_mode;return 0;
}
static int vn_rdwr(int rw,vnode_t n,caddr_t p,int length,off_t at,enum uio_seg u,
                   int flags,int cred,int *resid,int proc) {
    assert(at>=0 && length>0 && length<=1024*1024 && u==UIO_SYSSPACE && proc==cred);
    size_t end=(size_t)at+(unsigned)length;
    assert(end<=64u*1024*1024 && (flags&IO_NOAUTH));
    if(rw==UIO_WRITE) {
        assert((size_t)at<=n->length && (flags&IO_UNIT));
        if(end>n->length){ n->data=realloc(n->data,end);assert(n->data);n->length=end; }
        memcpy(n->data+at,p,(size_t)length);
    } else {
        assert(rw==UIO_READ && end<=n->length);
        memcpy(p,n->data+at,(size_t)length);
    }
    *resid=0;return 0;
}
static int VNOP_FSYNC(vnode_t n,int type,int ctx) {
    assert(type==MNT_WAIT && ctx);++syncs;
    if(!strcmp(n->key,program) && readback_faults) {
        assert(n->length);n->data[n->length-1]^=1;--readback_faults;++faults_seen;
    }
    return 0;
}
int unlink1(int ctx,vnode_t vp,user_addr_t address,enum uio_seg s,int flags) {
    assert(ctx && !vp && s==UIO_SYSSPACE && !flags);
    const char *key=(const char*)address;
    Node *n=lookup(key,false);
    if(!n)return ENOENT;
    assert(!n->directory && strcmp(key,saved));
    free(n->data);memset(n,0,sizeof *n);++removes;return 0;
}
static int native_gpu_bundle_protect(const char *path) {
    assert(!strncmp(path,"/Library/GPUBundles/",20) && lookup(path,false));return 0;
}
static int native_gpu_bundle_remove_stale_dylib(void) { abort(); }
static bool read_memory(const uint8_t **data,uint64_t *len) {
    *data=image;*len=image_len;return true;
}
static bool (*native_ram_block_gpu_addon)(const uint8_t **,uint64_t *)=read_memory;
