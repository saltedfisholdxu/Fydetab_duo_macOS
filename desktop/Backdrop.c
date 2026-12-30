// SPDX-License-Identifier: BSD-2-Clause-Patent
// Build-time sRGB image. No network, video codec or Metal dependency on the tablet.
#include <CoreGraphics/CoreGraphics.h>
#include <ImageIO/ImageIO.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { width = 1600, height = 2560 };
typedef struct { double r, g, b; } Color;
static double clamp(double t) { return t < 0 ? 0 : t > 1 ? 1 : t; }
static double smooth(double t) { t = clamp(t); return t*t*(3-2*t); }
static Color mix(Color a, Color b, double t) {
    return (Color){a.r+t*(b.r-a.r), a.g+t*(b.g-a.g), a.b+t*(b.b-a.b)};
}
static double noise(unsigned x, unsigned y) {
    uint32_t n = x * 374761393U + y * 668265263U;
    n = (n ^ (n >> 13)) * 1274126177U;
    return ((n ^ (n >> 16)) & 65535) / 65535. - .5;
}
static double ridge(double x, int layer) {
    double v = .414 + layer * .079 + .067*sin(4.23*x + 3.02*layer)
               + .031*sin(8.7*x - 0.91*layer) + .018*cos(12.4*x + 1.9*layer);
    double amplitude = .018;
    for (unsigned k=8;k<=2048;k*=2,amplitude*=.58) {
        double z = k*(x+2.);
        v += amplitude*((1.-smooth(z-floor(z)))*noise((unsigned)z,layer)
                     + smooth(z-floor(z))*noise((unsigned)z+1,layer));
    }
    return v;
}
static void render(uint8_t *out) {
    const Color sky = {36,60,109}, dawn = {255,193,146}, fog = {175,204,205};
    const Color peaks[] = {{194,152,159},{159,139,160},{110,115,151},{65,97,133},
                           {33,74,105},{18,53,78},{11,37,57},{6,23,40},{4,16,30}};
    for (unsigned i=0; i<width; i++) {
        double x = (i+.5)/width, r[9];
        for (unsigned k=0; k<9; k++) r[k]=ridge(x,k);
        for (unsigned j=0; j<height; j++) {
            double y = (j+.5)/height;
            double d = hypot((x-.682)*width/height,y-.296);
            Color c = mix(sky, (Color){119,164,197},smooth((y+.04)/.28));
            c = mix(c,dawn,smooth((y-.171)/.26));
            c = mix(c,(Color){255,213,161},.56*exp(-d*d/.018));
            c = mix(c,(Color){255,242,202},1.-smooth((d-.034)*1300));
            for (unsigned k=0;k<9;k++) {
                if (y < r[k]) continue;
                double depth = smooth((y-r[k])/.132);
                Color mountain = mix(peaks[k],fog,depth*(.39-.046*k));
                double mist = smooth((y-.50)*4)*exp(-pow((y-.68)/.11,2));
                mountain = mix(mountain, (Color){106,162,180}, .28*mist);
                c = mix(c,mountain,smooth((y-r[k])*1300));
            }
            const double grain = noise(i,j)*2.6;
            uint8_t *p = out+4*(j*width+i);
            p[0]=(uint8_t)(255*clamp((c.r+grain)/255));
            p[1]=(uint8_t)(255*clamp((c.g+grain)/255));
            p[2]=(uint8_t)(255*clamp((c.b+grain)/255)); p[3]=255;
        }
    }
}
int main(int argc, const char *argv[]) {
    if (argc != 2) return 64;
    uint8_t *pixels = malloc(width*height*4);
    if (!pixels) return 1;
    render(pixels);
    CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGDataProviderRef p = CGDataProviderCreateWithData(NULL,pixels,width*height*4,NULL);
    CGImageRef img=CGImageCreate(width,height,8,32,width*4,cs,kCGImageAlphaNoneSkipLast,
                                 p,NULL,false,kCGRenderingIntentDefault);
    CFURLRef url=CFURLCreateFromFileSystemRepresentation(NULL,(const UInt8 *)argv[1],strlen(argv[1]),false);
    CGImageDestinationRef dst=CGImageDestinationCreateWithURL(url,CFSTR("public.jpeg"),1,NULL);
    if (!img || !dst) return 1;
    float quality=.92f;
    CFNumberRef q = CFNumberCreate(NULL,kCFNumberFloat32Type,&quality);
    const void *keys[]={kCGImageDestinationLossyCompressionQuality}, *values[]={q};
    CFDictionaryRef opt=CFDictionaryCreate(NULL,keys,values,1,&kCFTypeDictionaryKeyCallBacks,
                                          &kCFTypeDictionaryValueCallBacks);
    CGImageDestinationAddImage(dst,img,opt);
    int ok=CGImageDestinationFinalize(dst);
    CFRelease(opt); CFRelease(q); CFRelease(dst); CFRelease(url); CGImageRelease(img);
    CGDataProviderRelease(p); CGColorSpaceRelease(cs); free(pixels);
    return !ok;
}
