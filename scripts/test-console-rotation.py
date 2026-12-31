#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the board's native-GOP text operations against a full portrait framebuffer."""
from pathlib import Path
import subprocess, tempfile

directory = Path(__file__).resolve().parents[1] / "patches/xnu-12377"
name = "46-fydetab-boot-text-cw90.patch"
assert name in (directory / "series").read_text().splitlines()
patch = (directory / name).read_text()
added = "\n".join(line[1:] for line in patch.splitlines() if line.startswith("+"))
start = added.index("/* Fydetab CW90")
end = added.index("/* End Fydetab CW90")
for call in ["grid()", "paint(xx, yy, ch, attrs, 0, (attrs || attrs_previous) ? 0 : ch_previous)", "paint(xx, yy, 0, 0, 1, 0)",
             "clear(xx, yy, scrreg_top, scrreg_bottom, which)",
             "scroll(num, scrreg_top, scrreg_bottom, 0)", "scroll(num, scrreg_top, scrreg_bottom, 1)"]:
    assert "vc_fy_" + call + ";" in added, call
head = r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
#define ISO_CHAR_HEIGHT 16
#define ISO_CHAR_WIDTH 8
#define ATTR_BOLD 1
#define ATTR_UNDER 2
#define ATTR_REVERSE 4
static unsigned char iso_font[256*16];
static const uint32_t vc_color_fore = 0xffffff, vc_color_back = 0x352108;
static uint32_t fb[2560*1600];
static struct { uintptr_t v_baseaddr; unsigned v_width,v_height,v_rowbytes,v_rotate,v_depth,v_rows,v_columns; }
vinfo = {(uintptr_t)fb,1600,2560,6400,0,32,160,200};
static int calls;
static void gc_clear_line(unsigned x,unsigned y,int which) {
    assert(x==7 && y==50 && which==calls); ++calls;
}
"""
body = r"""
static uint32_t pixel(int x,int y) {return fb[x*1600+1599-y];}
static void reset(void) {
    for (unsigned i=0;i<2560*1600;i++) fb[i]=i;
}
int main(void) {
    unsigned *fields[]={&vinfo.v_width,&vinfo.v_height,&vinfo.v_rowbytes,&vinfo.v_rotate,&vinfo.v_depth};
    for(unsigned i=0;i<5;++i) {
        ++*fields[i]; assert(!vc_fy_cw()); --*fields[i];
    }
    assert(vc_fy_cw()); vc_fy_grid();
    assert(vinfo.v_rows==100 && vinfo.v_columns==320 && vinfo.v_width==1600 && vinfo.v_height==2560);
    for (int y=0;y<16;y++) iso_font[255*16+y]=(uint8_t)(1u<<(y%8));
    memset(fb,0,sizeof(fb));
    for(int x=0;x<=319;x+=319)for(int y=0;y<=99;y+=99)for(int a=0;a<8;a++){
        vc_fy_paint(x,y,255,a,0,0);
        for(int k=0;k<3;k++){
            for(int i=0;i<16;i++)for(int j=0;j<8;j++){
                int bit=(i%8==j)||((a&1)&&i%8==j-1);
                if (a&4) bit=!bit;
                if ((a&2)&&i==15) bit=!bit;
                uint32_t p=bit?vc_color_fore:vc_color_back;
                assert(pixel(x*8+j,y*16+i)==(k==1?~p:p));
            }
            if (k<2) vc_fy_paint(x,y,0,0,1,0);
        }
    }
    vc_fy_paint(~0u,0,0,0,0,0);vc_fy_paint(0,100,0,0,1,0);
    memset(fb,0,sizeof(fb));
    vc_fy_paint(0,0,255,0,0,255);
    assert(!pixel(0,0) && !pixel(1,0));
    vc_fy_paint(0,0,255,0,0,1);
    assert(pixel(0,0)==vc_color_fore && !pixel(1,0));
    vc_fy_paint(0,0,1,0,0,255);
    assert(pixel(0,0)==vc_color_back && !pixel(1,0));
    for(int down=0;down<2;down++){
        reset();vc_fy_scroll(3,5,95,down);
        for(int x=0;x<2560;x++)for(int y=0;y<1600;y++){
            int from=y;
            if (down && y>=8*16 && y<95*16) from-=48;
            if (!down && y>=5*16 && y<92*16) from+=48;
            assert(pixel(x,y)==(uint32_t)(x*1600+1599-from));
        }
    }
    vc_fy_scroll(-1,0,100,0);vc_fy_scroll(100,0,100,1);vc_fy_scroll(1,99,101,1);
    for(int mode=0;mode<=2;mode++){
        memset(fb,0,sizeof(fb));vc_fy_clear(7,50,0,100,mode);
        for(int i=0;i<2560*1600;i++){
            int r=(1599-i%1600)/16;
            int clear=(mode==2)||(mode==0?r>50:r<50);
            assert(fb[i]==(clear?vc_color_back:0u));
        }
    }
    assert(calls==2);
    return 0;
}
"""
with tempfile.TemporaryDirectory() as tmp:
    f = Path(tmp) / "text.c"
    f.write_text(head + added[start:end] + body)
    subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", str(f), "-o", str(f.with_suffix(""))], check=True)
    subprocess.run([f.with_suffix("")], check=True)
print("PASS ASan/UBSan CW90 text: four corners, attributes, cursor, both scroll directions, erase and native guard")
