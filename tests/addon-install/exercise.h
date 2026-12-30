// SPDX-License-Identifier: BSD-2-Clause-Patent
// Each case drives the real install + write + re-open path against mock vnodes.
typedef struct { uint8_t *bytes; uint64_t size; } Addon;
static Addon read_addon(void) {
    Addon a={};
    assert(fread(&a.size,sizeof(a.size),1,stdin)==1 && a.size>24 && a.size<=32u*1024*1024);
    a.bytes=malloc(a.size);
    assert(a.bytes && fread(a.bytes,1,a.size,stdin)==a.size);
    return a;
}
static void clear_model(void) {
    for(size_t i=0;i<sizeof nodes/sizeof *nodes;i++)free(nodes[i].data);
    memset(nodes,0,sizeof nodes);
}
static void init_model(void) {
    clear_model();
    const char *dirs[]={"/private","/private/var","/private/etc","/Library","/Library/Audio","/Library/Preferences","/Library/LaunchDaemons","/Applications"};
    for(unsigned j=0;j<sizeof dirs/sizeof *dirs;j++)lookup(dirs[j],true)->directory=true;
    Node *unrelated=lookup(saved,true);
    unrelated->data=(uint8_t*)strdup("unchanged"); unrelated->length=9;unrelated->mode=0600;
}
static void install_image(Addon a, int expected, int writes, unsigned faults) {
    native_gpu_addon_files=-1;
    native_gpu_addon_written=native_gpu_addon_same=native_gpu_addon_failed=native_gpu_addon_error=0;
    image=a.bytes;image_len=a.size;
    syncs=removes=faults_seen=0;readback_faults=faults;
    native_gpu_addon_install(1,(uintptr_t)scratch_page);
    Node *untouched=lookup(saved,false);
    assert(untouched && untouched->mode==0600 && untouched->length==9 &&
           !memcmp(untouched->data,"unchanged",9));
    assert(!native_gpu_bundle_protect_error && native_gpu_addon_files==expected);
    if(expected<0) {
        assert(native_gpu_addon_error==EINVAL && !native_gpu_addon_written && !syncs && !removes);
        return;
    }
    printf("files=%d written=%d same=%d failed=%d mock_sync=%u mock_recreate=%u\n",expected,
        native_gpu_addon_written,native_gpu_addon_same,native_gpu_addon_failed,syncs,removes);
    assert(native_gpu_addon_written==writes);
    assert(native_gpu_addon_failed==(faults==2?1:0));
    assert(native_gpu_addon_error==(faults==2?EIO:0));
    assert(native_gpu_addon_same==expected-writes-native_gpu_addon_failed);
    assert(faults_seen==faults && removes==(faults>0));
    assert(syncs==(unsigned)writes+faults);
    if(expected==19) {
        assert(lookup(program,false) && lookup(program,false)->mode==0755);
        assert(lookup(tool,false) && lookup(tool,false)->mode==0755);
        assert(lookup(launcher,false) && lookup(launcher,false)->mode==0644);
        assert(lookup("/Applications/Fydetab.app/Contents/Resources/Sunrise.jpg",false));
        assert(lookup("/private/etc/bluetool/SkipBluetoothAutomaticFirmwareUpdate",false) &&
               lookup("/private/etc/bluetool/SkipBluetoothAutomaticFirmwareUpdate",false)->mode==0644);
        assert(lookup("/private/etc/bluetool/SkipBluetoothFirmwareBoot",false) &&
               lookup("/private/etc/bluetool/SkipBluetoothFirmwareBoot",false)->mode==0644);
        assert(lookup("/Library/Preferences/FeatureFlags/Domain/MenuBar.plist",false) &&
               lookup("/Library/Preferences/FeatureFlags/Domain/MenuBar.plist",false)->mode==0644);
        assert(lookup("/Library/FydetabDuo/org.fydetabduo.menubar-fallback.plist",false) &&
               lookup("/Library/FydetabDuo/org.fydetabduo.menubar-fallback.plist",false)->mode==0644);
        assert(lookup("/Library/LaunchDaemons/org.fydetabduo.bootfix.plist",false) &&
               lookup("/Library/LaunchDaemons/org.fydetabduo.bootfix.plist",false)->mode==0644);
        assert(!lookup("/private/var/ngpu/Library/LaunchAgents/org.fydetabduo.desktop.plist",false));
        assert(!lookup("/private/var/ngpu/private/etc/bluetool/SkipBluetoothAutomaticFirmwareUpdate",false));
    }
}
int main(void) {
    uint32_t previous_count,changes;
    assert(fread(&previous_count,4,1,stdin)==1 && fread(&changes,4,1,stdin)==1);
    assert(previous_count<=19 && changes<=19);
    Addon current=read_addon();
    init_model();
    if(previous_count) {
        Addon before=read_addon();
        install_image(before,(int)previous_count,(int)previous_count,0);
        free(before.bytes);
    }
    // Fresh or upgrade. Then ensure the second boot reuses all 19 entries.
    install_image(current,19,(int)changes,0);
    install_image(current,19,0,0);
    if(!previous_count) {
        // Same length does not imply equality. Simulate a changed last byte
        // in the multi-chunk Metal binary and a permissions-only change.
        Node *plugin=lookup("/Library/GPUBundles/NativeMaliMetal.bundle/Contents/MacOS/NativeMaliMetal",false);
        assert(plugin && plugin->length > 1024*1024);
        plugin->data[plugin->length-1]^=1;lookup(tool,false)->mode=0644;
        install_image(current,19,2,0);
        // One bad read-back retries in a fresh inode. A second must be reported.
        lookup(program,false)->mode=0644;
        install_image(current,19,1,1);
        lookup(program,false)->mode=0644;
        install_image(current,19,0,2);
        install_image(current,19,1,0);
        install_image(current,19,0,0);
        Addon truncated=current;--truncated.size;
        install_image(truncated,-1,0,0);
        // Verify native_gpu_addon_parents() handles missing directories shorter than
        // 17 bytes (avoiding the old offset-17 blind spot and stack over-read) while
        // rejecting prefixes outside the allowed Data-volume roots.
        init_model();
        assert(native_gpu_addon_parents(1,(uintptr_t)scratch_page,"/Library/BT/marker")==0);
        assert(lookup("/Library/BT",false) && lookup("/Library/BT",false)->directory);
        assert(native_gpu_addon_parents(1,(uintptr_t)scratch_page,"/Library/a/b")==0);
        assert(lookup("/Library/a",false) && lookup("/Library/a",false)->directory);
        assert(native_gpu_addon_parents(1,(uintptr_t)scratch_page,"/Library/BT/marker")==0);
        assert(native_gpu_addon_parents(1,(uintptr_t)scratch_page,"/Applications/X/f")==0);
        assert(lookup("/Applications/X",false) && lookup("/Applications/X",false)->directory);
        assert(native_gpu_addon_parents(1,(uintptr_t)scratch_page,"/private/var/db/hw/.keep")==0);
        assert(lookup("/private/var/db",false) && lookup("/private/var/db",false)->directory);
        assert(lookup("/private/var/db/hw",false) && lookup("/private/var/db/hw",false)->directory);
        assert(native_gpu_addon_parents(1,(uintptr_t)scratch_page,"/private/etc/a/f")==0);
        assert(lookup("/private/etc/a",false) && lookup("/private/etc/a",false)->directory);
        assert(native_gpu_addon_parents(1,(uintptr_t)scratch_page,"/System/Evil/f")==EACCES);
        assert(!lookup("/System/Evil",false));
        assert(native_gpu_addon_parents(1,(uintptr_t)scratch_page,"/usr/local/f")==EACCES);
        assert(!lookup("/usr/local",false));
        char too_long[220];
        memcpy(too_long,"/Library/",9);
        memset(too_long+9,'x',sizeof(too_long)-10);
        too_long[sizeof(too_long)-1]=0;
        assert(native_gpu_addon_parents(1,(uintptr_t)scratch_page,too_long)==ENAMETOOLONG);
        puts("PASS short-prefix parent creation (<17B), EEXIST idempotency, and root allowlist");
    }
    clear_model();
    free(current.bytes);
    assert(fgetc(stdin)==EOF);
    return 0;
}
