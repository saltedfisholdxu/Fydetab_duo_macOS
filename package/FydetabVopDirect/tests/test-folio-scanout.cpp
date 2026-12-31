// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "FolioScanout.h"
#include <cassert>
#include <cstdio>
#include <vector>

int main() {
    using namespace folio;
    assert(enabled(1,1600,2560,6400,32,0));
    assert(!enabled(0,1600,2560,6400,32,0));
    assert(!enabled(1,2560,1600,10240,32,0));
    assert(!enabled(1,1600,2560,6404,32,0));
    assert(!enabled(1,1600,2560,6400,32,1));
    assert(!enabled(1,1600,2560,6400,16,0));
    assert(!enabled(2,1600,2560,6400,32,0));

    // Compare against the existing landscape blit for both formats and cropping/scaling.
    const uint32_t W=2560,H=1600,full[]={0,0,W,H};
    const uint32_t crop[]={5,17,123,246}, box[]={3,7,401,89};
    std::vector<uint32_t> output(W*H+2,0xdeadbeef), reference(W*H);
    uint8_t lut[32768];
    for(unsigned i=0;i<32768;i++)lut[i]=i%251;
    for(bool half : {false,true}) {
        const uint32_t pitch=W*(half?8:4)+20;
        std::vector<uint8_t> input(pitch*H);
        for(size_t i=0;i<input.size();i++)input[i]=uint8_t(i*17+(i>>12)+(i>>19));
        auto rotate=[&](unsigned available,unsigned room,const uint32_t *src,const uint32_t *dst) {
            return rotateCW(output.data()+1,room,input.data(),available,pitch,src,dst,half,half?lut:nullptr);
        };
        for(const auto *dest : {full,box}) {
            const auto *src=dest==box?crop:full;
            assert(native_legacy_blit_scaled(reference.data(),W*H*4,W*4,W,H,input.data(),input.size(),
                                             pitch,src,dest,half,lut,0xff000000));
            assert(rotate(input.size(),W*H*4,src,dest));
            for(unsigned y=0;y<H;y++)for(unsigned x=0;x<W;x++)
                assert(output[1+x*H+H-1-y]==reference[y*W+x]);
            assert(output.front()==0xdeadbeef && output.back()==0xdeadbeef);
        }
        const auto good=output;
        const uint32_t invalid[]={0,1599,4,2}, wrap[]={~0u,0,1,1};
        assert(!rotate(input.size()-1,W*H*4,full,full));
        assert(!rotate(input.size(),W*H*4-1,full,full));
        assert(!rotate(input.size(),W*H*4,full,invalid));
        assert(!rotate(input.size(),W*H*4,wrap,full));
        assert(!rotateCW(output.data()+1,W*H*4,input.data(),input.size(),pitch,full,full,true,nullptr));
        assert(!rotateCW(output.data()+1,W*H*4,output.data()+1,W*H*4,W*4,full,full,false,nullptr));
        assert(output==good);
    }
    puts("PASS ASan/UBSan CW90 scanout: 2560x1600, BGRA, RGhA, crop, scale, margins, bounds and aliasing");
}
