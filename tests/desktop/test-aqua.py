#!/usr/bin/env python3
"""Exercise the Aqua menu and wallpaper helpers with an isolated virtual clock."""
from pathlib import Path
import hashlib
import subprocess as sp
import tempfile

base = Path(__file__).resolve().parent
desktop = base.parents[1] / "desktop"
source = (desktop / "Fydetab.m").read_text()
policy = (desktop / "DesktopPolicy.h").read_text()

def span(a,b):
    assert source.count(a)==1 and source.count(b)==1,(a,b)
    beg=source.index(a)
    end=source.index(b,beg)
    return f'#line {1+source.count(chr(10),0,beg)} "Fydetab.m"\n' + source[beg:end] + '\n'

# The only substitutions are mocked framework/service names, no code reimplementation.
chunks=[
    span('static NSString *const BoardMenuAgentID', 'static BOOL activeSession('),
    span('static BOOL activeSession(', '// Use the native dialog event'),
    span('enum { SetOK', 'static void after('),
    span('static void runChild(', '@interface FydetabDesktop :'),
    'static int helperMain(int argc, const char *argv[]) {\n',
    span('    @autoreleasepool {','        [NSApp setActivationPolicy:'),
    '        abort(); } }\n',
    '@interface FydetabDesktop : NSObject { @public\n',
    span('    NSPanel *_panel;', '}\n\n- (void)report'),
    '}\n@end\n@implementation FydetabDesktop\n',
    span('- (void)report {', '- (void)power:(id)sender {'),
    span('- (void)power:(id)sender {', '- (void)toggleBackdrop:').replace('AESendMessage(', 'mockRequest('),
    span('- (void)toggleBackdrop:', '- (void)wifi:'),
    span('- (void)terminal:', '- (void)console:'),
    span('- (void)showTools:(id)sender {', '- (void)installKeys {'),
    span('- (BOOL)resumeDesktop {', '- (BOOL)applicationShouldHandleReopen:'),
    span('- (void)applicationWillTerminate:', '    for (unsigned i=0;i<2;++i) if (_keys[i])'),
    '}\n',
    '@end\n',
    span('static OSStatus hotkey(', '@implementation FydetabDesktop')
]
fragment=''.join(chunks)
# Keep all GUI, event sending, actual helper launch and local preferences APIs out.
for forbidden in ['NSApp ', 'AESend', 'RegisterEventHotKey', 'IOService', 'FydetabShow', 'NSFileManager', 'NSHomeDirectory', 'system(', 'popen(', 'fork(', 'posix_spawn(', 'execve(']:
    assert forbidden not in fragment
assert fragment.count('static int wallpaper(')==1 and fragment.count('static void runChild(')==1
print('Source hashes',*(hashlib.sha256(x.encode()).hexdigest()[:12] for x in (source,policy)),flush=True)
with tempfile.TemporaryDirectory(prefix='fydetab-aqua-') as tmp:
    d=Path(tmp)
    env=dict(PATH='/usr/bin:/bin',LC_ALL='C',HOME=tmp,TMPDIR=tmp,CFFIXED_USER_HOME=tmp,
             CLANG_MODULE_CACHE_PATH=str(d/'cache'),XDG_CACHE_HOME=tmp,
             ASAN_OPTIONS='abort_on_error=1:symbolize=0',UBSAN_OPTIONS='halt_on_error=1:print_stacktrace=0')
    (d/'DesktopPolicy.h').write_text(policy)
    (d/'policy.m').write_text('#include "mocks.h"\n' + fragment + '\n#include "cases.h"\n')
    exe=d/'probe'
    sp.run(['/usr/bin/clang',
            '-O1','-Wall','-Wextra','-Werror','-Wno-unused-parameter','-fobjc-arc','-fblocks','-fno-modules',
            '-fsanitize=address,undefined','-fno-sanitize-recover=all','-fno-omit-frame-pointer',
            '-I',d,'-I',base,d/'policy.m','-framework','Foundation','-o',exe],env=env,check=True)
    lib=sp.check_output(['/usr/bin/otool','-L',exe],text=True,env=env)
    imports=sp.check_output(['/usr/bin/nm','-u',exe],text=True,env=env)
    for x in ['AppKit','Carbon.framework','IOKit.framework','SystemConfiguration.framework']:
        assert x not in lib,x
    assert 'asan' in lib and 'ubsan' in imports
    for x in ['_getuid','_geteuid','_sysctlbyname','_SCDynamicStoreCopyConsoleUser','_IORegistryEntrySetCFProperty',
              '_CGSessionCopyCurrentDictionary','_dispatch_async','_dispatch_after','_posix_spawn','_kill','_AESend','_NSHomeDirectory',
              '_$_NSWorkspace','_$_NSUserDefaults','_$_NSTask','_$_NSBundle','_$_NSURL','_$_NSFileHandle','_$_NSApplication']:
        assert x not in imports, x
    print('PASS ASan + UBSan build, Foundation only, external effects redirected',flush=True)
    raise SystemExit(sp.run([exe],env=env).returncode)
