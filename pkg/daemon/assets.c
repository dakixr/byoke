// The web client, bundled into the program by gen_assets.py.
#include <stddef.h>
#include <stdint.h>
#include <string.h>

struct asset { const char *path, *mime, *data; size_t len; };
#include "assets.h"

enum { ASSETS=sizeof(assets)/sizeof(*assets) };

int32_t yb_asset(const char *path,size_t n) {
    for(int i=0;i<ASSETS;i++) if(n==strlen(assets[i].path) && !memcmp(path,assets[i].path,n)) return i;
    return -1;
}
uint64_t yb_asset_size(int32_t i) { return i>=0 && i<ASSETS ? assets[i].len : 0; }

static uint64_t copy(const char *from,size_t len,char *out,size_t cap) {
    if(len>cap) len=cap;
    memcpy(out,from,len);
    return len;
}
uint64_t yb_asset_type(int32_t i,char *out,size_t cap) {
    return i>=0 && i<ASSETS ? copy(assets[i].mime,strlen(assets[i].mime),out,cap) : 0;
}
uint64_t yb_asset_read(int32_t i,uint64_t from,char *out,size_t cap) {
    return i>=0 && i<ASSETS && from<assets[i].len ? copy(assets[i].data+from,assets[i].len-from,out,cap) : 0;
}
