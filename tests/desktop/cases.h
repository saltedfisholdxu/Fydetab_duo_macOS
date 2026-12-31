static void reset(void) {
    workspaceEvents=[NSNotificationCenter new];
    autoStreams=weatherStreams=weatherActivations=weatherYields=0;
    weatherInstance=nil; weatherCold=NO;
    aspectReports=aspectValue=0; secondScreen=NO; frameSize=NSMakeSize(100,100);
    toolMenus=powerRequests=terminals=weatherOpens=weatherProbes=weatherState=weatherSamples=0; weatherHang=weatherFail=NO;
    noQuartz=loggedOut=offConsole=incompleteQuartz=NO;
    fakeOptions=validOptions; helperContext=nil; resourceTime=0;
    owner=uidReal=uidEffective=501;
    readFailure=unavailableUser=noScreen=noImage=unreachable=noFrame=systemStaticMissing=NO;
    agentLive=deadAgent=failLaunch=openError=kickSignal=hang=consumeTermination=NO;
    activateOnKick=activateOnFallback=activateOnFallbackKick=noChange=didFail=switchedOnRead=switchAfterWrite=missingURL=delayOpen=NO;
    kickRC=enableRC=bootSysRC=fallbackRC=fallbackKickRC=activateOnFallbackKickAt=0;
    kick2RC=fallbackKick2RC=-999;
    lastMenuDetail=printUserCalls=detailSends=0; printUserOut=nil; printUserRC=113;
    lastMenuTrace=nativeLoads=traceSends=0; nativeKickRC=113; activateOnNativeKick=NO;
    launches=launchMenu=enableCalls=bootSysCalls=fallbackCalls=fallbackKickCalls=printSysCalls=printFbCalls=printSysRC=printFbRC=consoleCloses=0;
    taskStops=opens=imageCalls=getImageCalls=shown=hidden=alerts=0;
    paintsAfterLogout=sends=diagSends=requestsAfterLogout=appLoads=0;
    lastStatus=0; lastMenuDiag=0; printSysOut=printFbOut=lastMenuDiagFile=nil; tick=childDelay=lateSeconds=0; launchFlags=-1;
    neverOpen=switchAtResource=statusUnavailable=failWithUID=NO;statusItems=0;
    preferences=[NSMutableDictionary dictionary];queue=[NSMutableArray array];
    current=[MockURL fileURLWithPath:originalPath];lastSet=nil;
}
static unsigned cases, checks, failed;
#define VERIFY(...) do { ++checks; if (!(__VA_ARGS__)) {printf("FAIL at harness line %d\n",__LINE__); ++failed;} } while(0)
#define TARGET(name,...) do { ++checks; if (!(__VA_ARGS__)) {printf("REGRESSION %s\n",name); ++failed;} } while(0)
static FydetabDesktop *start(void) {
    reset(); ++cases;
    FydetabDesktop *app=[FydetabDesktop new];
    app->_menuInfo=[NSMenuItem new]; app->_imageInfo=[NSMenuItem new];
    app->_calendarItem=[NSMenuItem new]; app->_weatherItem=[NSMenuItem new];
    app->_menu=[NSMenu new];app->_panel=[NSPanel new];panelShows=0;
    app->_bits=FySession;
    return app;
}
static void autoPicture(FydetabDesktop *app) { [app paint:@"--first-picture"];advance(tick); }
static BOOL testBit(FydetabDesktop *app,int mask){return (app->_bits&mask)==mask;}
static int helper(const char *op){const char *argv[]={"mock",op,NULL};return helperMain(2,argv);}

static void menu(void) {
    FydetabDesktop *app;
    unsigned base=cases;
    for(unsigned mask=0;mask<16;++mask) {
        app=start();
        if(mask&1) owner=0;
        if(mask&2) agentLive=YES;
        if(mask&4) app->_attempts=FyMenuMaxAttempts;
        if(mask&8) app->_repairing=YES;
        [app repair];advance(30);
        VERIFY(launchMenu==(mask?0:1) && requestsAfterLogout==0);
        VERIFY(testBit(app,FyMenuProcess)==(agentLive!=NO));
    }
    for(unsigned attempt=0;attempt<=FyMenuMaxAttempts;++attempt) {
        app=start();activateOnKick=YES;app->_attempts=attempt;
        [app repair];advance(10);
        VERIFY(launchMenu==(attempt<FyMenuMaxAttempts?1:0));
    }
    app=start();unavailableUser=YES;[app repair];advance(30);VERIFY(launches==0);
    app=start();agentLive=YES;deadAgent=YES;noFrame=YES;
    [app repair];[app repairAgain:nil];advance(30);
    VERIFY(launches==0 && alerts==1 && testBit(app,FyMenuProcess) && !testBit(app,FyTopInset));
    app=start();deadAgent=YES;activateOnKick=YES;
    [app repair];[app repairAgain:nil];advance(4.999);
    VERIFY(launches==1 && opens==0 && app->_repairing);
    advance(5);VERIFY(!app->_repairing && opens==0 && testBit(app,FyMenuProcess|FyKickOK|FyKickStarted|FyTopInset));
    VERIFY(lastStatus==app->_bits);
    for(int mode=0;mode<5;++mode) {
        app=start();
        kickRC=mode==1?78:0;failLaunch=mode==2;kickSignal=mode==3;hang=mode==4;
        [app repair];
        int deadline=hang?53:5;
        advance(deadline-0.01);VERIFY(opens==0 && app->_repairing);
        advance(deadline);
        VERIFY(opens==1 && !app->_repairing && testBit(app,FyOpenMenu|FyMenuProcess));
        VERIFY(testBit(app,FyKickOK)==(mode==0) && launchFlags==0 && taskStops==(mode==4?4:0));
        int expectedKicks = (mode==0) ? 1 : 2;
        VERIFY(launchMenu==expectedKicks && enableCalls==(mode!=0) && bootSysCalls==(mode!=0));
        [app repair];advance(deadline+30);
        VERIFY(launchMenu==expectedKicks && opens==1 && requestsAfterLogout==0);
    }
    // Fallback plist bootstrap succeeds when both system kickstart and NSWorkspace open fail:
    app=start();kickRC=113;enableRC=0;bootSysRC=5;printSysRC=113;fallbackRC=0;fallbackKickRC=0;openError=YES;activateOnFallbackKick=YES;
    [app repair];advance(30);
    VERIFY(enableCalls==1 && bootSysCalls==1 && launchMenu==2 && opens==1 && fallbackCalls==1 && fallbackKickCalls==1);
    VERIFY(testBit(app,FyOpenMenu|FyMenuProcess) && diagSends>=2 && app->_fallbackLoaded);
    VERIFY((lastMenuDiag & 0xffu)==113 && ((lastMenuDiag>>8)&0xffu)==0 && ((lastMenuDiag>>16)&0xffu)==5 &&
           ((lastMenuDiag>>24)&0xffu)==0 && ((lastMenuDiag>>32)&0xffu)==113 && ((lastMenuDiag>>40)&0xffu)==0);
    // When fallback also fails, automatic retries are bounded to 3 attempts, and repairAgain retries cleanly:
    app=start();kickRC=3;printSysRC=113;fallbackRC=1;openError=YES;[app repair];advance(40);
    VERIFY(!testBit(app,FyOpenMenu) && !testBit(app,FyMenuProcess) && opens==3 && fallbackCalls==3 && app->_attempts==FyMenuMaxAttempts);
    [app repair];advance(45);VERIFY(fallbackCalls==3);
    openError=NO;[app repairAgain:nil];advance(60);
    VERIFY(opens==4 && testBit(app,FyOpenMenu|FyMenuProcess));

    // Boot #19.4 core RCA regression #1: k1=113, en=0, bs=0, k2=0 (fake success) but agentPresent()==NO
    // -> automatically runs bootstrap FallbackMenuPlist + immediate kickstart fallback and converges.
    app=start();kickRC=113;kick2RC=0;enableRC=0;bootSysRC=0;openError=YES;fallbackRC=0;fallbackKickRC=0;activateOnFallbackKick=YES;
    printSysRC=113;
    [app schedule];advance(0);VERIFY(launchMenu>0 && !imageCalls);
    advance(2.0);VERIFY(launchMenu==2 && enableCalls==1 && bootSysCalls==1 && testBit(app,FyKickOK));
    advance(10);
    TARGET("M13 k1=113 bs=0 k2=0 with missing agent runs fallback bootstrap + kickstart",
           opens==1 && fallbackCalls==1 && fallbackKickCalls==1 && agentLive && app->_fallbackLoaded &&
           app->_attempts==1 && printSysCalls==2 && printUserCalls==1 && !printFbCalls && testBit(app,FyOpenMenu|FyMenuProcess));
    VERIFY((lastMenuDiag & 0xffu)==113 && ((lastMenuDiag>>8)&0xffu)==0 && ((lastMenuDiag>>16)&0xffu)==0 &&
           ((lastMenuDiag>>24)&0xffu)==0 && ((lastMenuDiag>>32)&0xffu)==0 && ((lastMenuDiag>>40)&0xffu)==0);
    advance(100);
    TARGET("M13b converged fallback stops scheduling further retries",fallbackKickCalls==1 && app->_attempts==1 && !queue.count);

    // Boot #19.4 core RCA regression #2: fb=5 (already loaded) still calls kickstart fallback,
    // probes launchctl print + writes diag summary + packs ex=, and subsequent auto/manual retries skip SystemMenuPlist.
    app=start();kickRC=113;kick2RC=0;enableRC=0;bootSysRC=0;openError=YES;fallbackRC=5;fallbackKickRC=0;
    printSysRC=113;printSysOut=@"Could not find service \"com.apple.MenuBarAgent\" in domain for user gui: 501\n";
    printFbRC=0;printFbOut=@"\tstate = not running\n\truns = 1\n\tlast exit code = 78: EX_CONFIG\n";
    [app repair];advance(6.5);
    TARGET("M14 fb=5 still kickstarts fallback and probes launchctl print",
           fallbackCalls==1 && fallbackKickCalls==1 && app->_fallbackLoaded && testBit(app,FyOpenMenu) &&
           printSysCalls==3 && printUserCalls==1 && printFbCalls==1 && ((lastMenuDiag>>24)&0xffu)==5 &&
           ((lastMenuDiag>>40)&0xffu)==0 && ((lastMenuDiag>>48)&0xffu)==78 &&
           [lastMenuDiagFile containsString:@"state = not running"] &&
           [lastMenuDiagFile containsString:@"last exit code = 78: EX_CONFIG"]);
    advance(30);
    TARGET("M14b bounded 3 auto retries skip SystemMenuPlist once fallback loaded",
           app->_attempts==FyMenuMaxAttempts && fallbackKickCalls==3 && bootSysCalls==1 && enableCalls==1 &&
           launchMenu==2 && opens==1 && fallbackCalls==1 && !queue.count);
    activateOnFallbackKick=YES;[app repairAgain:nil];advance(40);
    TARGET("M14c manual retry also kickstarts fallback directly without reloading SystemMenuPlist",
           fallbackKickCalls==4 && bootSysCalls==1 && fallbackCalls==1 && agentLive && testBit(app,FyMenuProcess));

    // Regression #2b: if fallback returns 113 (unloaded) on a later retry, re-bootstrap fallback only (never SystemMenuPlist).
    app=start();app->_fallbackLoaded=YES;printSysRC=113;fallbackKickRC=113;fallbackKick2RC=0;fallbackRC=0;activateOnFallbackKick=YES;
    [app repair];advance(10);
    TARGET("M14d fallback kickstart 113 re-bootstraps fallback only",
           bootSysCalls==0 && enableCalls==0 && launchMenu==0 && fallbackCalls==1 && fallbackKickCalls==2 &&
           agentLive && app->_fallbackLoaded);

    // Regression #3: bounded 3 auto retries converge immediately on Attempt #2 when agentPresent() turns YES.
    app=start();kickRC=113;kick2RC=0;enableRC=0;bootSysRC=0;openError=YES;fallbackRC=0;fallbackKickRC=0;activateOnFallbackKickAt=2;printSysRC=113;
    [app schedule];advance(100);
    TARGET("M15 auto retries converge immediately once agentPresent becomes YES",
           app->_attempts==2 && fallbackKickCalls==2 && bootSysCalls==1 && agentLive &&
           app->_status!=nil && testBit(app,FyMenuProcess|FyTopInset) && !queue.count);

    // #68: the GUI service is still undiscoverable after successful bootstrap.
    app=start();kickRC=113;nativeKickRC=0;activateOnNativeKick=YES;
    [app schedule];advance(1.25);
    TARGET("M16 native Aqua load rechecks the real service immediately after 113/0/113",
           nativeLoads==1 && launchMenu==3 && !opens && !fallbackCalls && agentLive &&
           testBit(app,FyKickOK|FyMenuProcess) && !app->_repairing && !requestsAfterLogout);
    VERIFY(((lastMenuDiag>>32)&0xffu)==113 && !((lastMenuDiag>>16)&0xffu));
    advance(100);VERIFY(nativeLoads==1 && !queue.count);

    app=start();kickRC=113;openError=YES;printSysRC=113;
    printFbOut=@"\tstate = spawn scheduled\n\truns = 1\n\tpid = 684\n\texecs = 0\n\tlast exit code = (never exited)\n\t\tstate = running\n";
    [app schedule];advance(1.5);
    TARGET("M17 accepted fallback with a pid but no exec never becomes an observed menu",
           nativeLoads==1 && launchMenu==3 && !opens && fallbackCalls==1 && fallbackKickCalls==1 &&
           !testBit(app,FyMenuProcess) && ((lastMenuDiag>>48)&0xffu)==255 && traceSends &&
           lastMenuTrace==0x61a00071u);
    advance(100);
    TARGET("M17b no repeated native load and bounded probe count",
           nativeLoads==1 && app->_attempts==3 && traceSends==3 && lastMenuTrace==0x63a00071u && !queue.count);

    app=start();kickRC=113;openError=YES;printSysRC=0;printFbRC=113;
    printSysOut=@"\tstate = running\n\tpid = 966\n\texecs = 1\n\truns = 1\n";
    [app repair];advance(2);
    TARGET("M18 distinguish Apple running from fallback missing without exposing pid",
           lastMenuTrace==0x410f7100u && !opens && !fallbackCalls && !testBit(app,FyMenuProcess));

    app=start();kickRC=113;childDelay=.25;[app repair];advance(.9);owner=0;advance(40);
    TARGET("M19 changing session before the load cancels the user-domain request",
           !nativeLoads && !requestsAfterLogout && !opens && !app->_repairing);

    app=start();kickRC=113;nativeKickRC=0;openError=YES;
    printSysOut=@"\tstate = running\n\tpid = 966\n\texecs = 1\n\truns = 1\n";
    printFbRC=113;
    [app schedule];advance(3);
    TARGET("M20 own native job with PID blocks competing Mach service even before AppKit registration",
           !agentLive && !opens && !fallbackCalls && printSysCalls>0 && lastMenuTrace==0x410f7100u);
    agentLive=YES;advance(40);
    TARGET("M20b slow registration converges without another load",testBit(app,FyMenuProcess) &&
           nativeLoads==1 && !fallbackCalls && !app->_repairing);

    app=start();kickRC=113;nativeKickRC=0;openError=YES;printSysRC=113;activateOnFallbackKick=YES;
    [app schedule];advance(4);
    TARGET("M21 no native service after apparent kickstart success still recovers fallback",
           agentLive && nativeLoads==1 && fallbackCalls==1 && fallbackKickCalls==1 && !app->_repairing);

    for (int first=0; first<=1; ++first) {
        app=start();kickRC=first?0:113;kick2RC=0;openError=YES;printFbRC=113;
        printSysOut=@"\tstate = running\n\tpid = 966\n\texecs = 1\n\truns = 1\n";
        [app schedule];advance(6.25);
        TARGET("M22 already-managed native PID has priority on either initial kick",
               !agentLive && !opens && !fallbackCalls && !nativeLoads && lastMenuTrace==0x010f7100u);
        agentLive=YES;advance(100);
        VERIFY(!app->_repairing && testBit(app,FyMenuProcess) && !fallbackCalls && !queue.count);
    }
    app=start();kickRC=113;enableRC=1;[app schedule];advance(20);
    TARGET("M23 no conditional reload after enable refusal",!nativeLoads && agentLive);
    // Boot 70: all three native kicks miss, but the registered alternative
    // has a positive run count and no PID. An LS request may take 12+ seconds.
    app=start();kickRC=113;printSysRC=113;neverOpen=YES;
    printFbOut=@"\tstate = spawn scheduled\n\truns = 3\n\tlast exit code = (never exited)\n"
                "\t\tstate = running\n\t\tpid = 122\n\t\tlast exit code = 5\n";
    [app schedule];advance(1.1);
    TARGET("M24 absent Apple job starts Aqua fallback without waiting for LS",
           printUserCalls==1 && !opens && fallbackCalls==1 && fallbackKickCalls==1 &&
           lastMenuTrace==0x61800071u && !testBit(app,FyMenuProcess) && ((lastMenuDiag>>48)&255)==255);
    TARGET("M24b no fabricated exit code or PID, state and no-exit sentinel reach host",
           detailSends==1 && lastMenuDetail==0x70012071u);
    advance(40);
    TARGET("M24c no endless retries or duplicate detail",
           fallbackCalls==1 && fallbackKickCalls==3 && !opens && detailSends==1 && traceSends==3);
    printSysRC=0;printSysOut=@"\tstate = spawning\n\tpid = 500\n";
    [app repairAgain:nil];advance(50);
    TARGET("M24d re-check recovered native service before manual retry",
           fallbackKickCalls==3 && !app->_repairing && fallbackCalls==1 && !agentLive);
    app=start();kickRC=113;printSysRC=113;printUserRC=0;printUserOut=@"\tstate = running\n\tpid = 502\n";
    [app schedule];advance(2);
    TARGET("M25 user-domain process guards the shared Mach namespace",
           printUserCalls==1 && !opens && !fallbackCalls && !fallbackKickCalls && !app->_repairing && !agentLive);
    advance(40);
    TARGET("M25b user-domain guard survives bounded automatic retries",
           printUserCalls==3 && !opens && !fallbackCalls && !fallbackKickCalls && !app->_repairing);
    app=start();kickRC=113;printSysRC=113;childDelay=.25;[app repair];advance(1.9);owner=0;advance(30);
    TARGET("M26 user switched during last native check prevents bootstrap",
           printUserCalls==1 && !requestsAfterLogout && !fallbackCalls && !app->_repairing);
    app=start();kickRC=113;printSysRC=113;activateOnFallbackKick=YES;
    [app schedule];advance(.5);
    TARGET("M27 immediate kick succeeds and is observed, no competing service",
           testBit(app,FyMenuProcess) && !opens && fallbackCalls==1 && fallbackKickCalls==1 && !app->_repairing);
    app=start();kickRC=113;printSysRC=113;activateOnFallback=YES;
    [app schedule];advance(40);
    TARGET("M28 app registering between bootstrap and kick suppresses the kick",
           testBit(app,FyMenuProcess) && fallbackCalls==1 && !fallbackKickCalls && !app->_repairing &&
           ((lastMenuDiag>>40)&255)==255);
    app=start();kickRC=113;printSysRC=113;fallbackKickRC=113;
    [app schedule];advance(40);
    TARGET("M29 registration race cannot trigger unbounded loads",
           !app->_fallbackLoaded && !app->_repairing && fallbackCalls==3 && fallbackKickCalls==3 && !opens);
    app=start();kickRC=113;printSysRC=113;
    printFbOut=@"\tstate = spawning\n\tpended spawn = IPC\n\tstarted suspended = 1\n"
                "\tproxy started suspended = 1\n\tsuccessive crashes = 1\n\tlast terminating signal = Killed: 9\n";
    [app schedule];advance(2);
    TARGET("M30 independent flags and exit signal",
           detailSends==1 && lastMenuDetail==0x70f63071u && ((lastMenuDiag>>48)&255)==137);
    app=start();kickRC=113;printSysRC=113;childDelay=.25;
    [app repair];advance(.3);owner=0;advance(35);
    TARGET("M31 switching user during enable prevents later bootstrap",
           !requestsAfterLogout && !bootSysCalls && !app->_repairing);
    app=start();kickRC=113;kick2RC=0;openError=YES;delayOpen=YES;printSysRC=113;
    [app schedule];advance(6);
    printSysRC=0;printSysOut=@"\tstate = spawning\n\tpid = 588\n";
    advance(16.5);
    TARGET("M32 slow LaunchServices failure cannot claim a newly recovered endpoint",
           opens==1 && !fallbackCalls && !fallbackKickCalls && printSysCalls>=2 && !app->_repairing);
    app=start();kickRC=113;printSysRC=113;printUserRC=1;
    [app schedule];advance(40);
    TARGET("M33 user job inspection denied is not absence",
           printUserCalls==3 && !opens && !fallbackCalls && !app->_repairing);
    // Parser coverage for launchctl print exit codes and terminating signals.
    int parsed=-1;
    VERIFY(!parseMenuDiagExitCode(@"\tlast exit code = (never exited)\n", &parsed));
    VERIFY(parseMenuDiagExitCode(@"\tlast exit code = 0\n", &parsed) && parsed==0);
    VERIFY(parseMenuDiagExitCode(@"\tlast exit code = 78: EX_CONFIG\n", &parsed) && parsed==78);
    VERIFY(parseMenuDiagExitCode(@"\tlast terminating signal = Terminated: 15\n", &parsed) && parsed==143);
    VERIFY(parseMenuDiagExitCode(@"\tlast terminating signal = Segmentation fault: 11\n", &parsed) && parsed==139);

    app=start();[app repair];advance(4.9);owner=0;advance(30);
    VERIFY(!opens && !requestsAfterLogout && !app->_repairing);
    app=start();[app repair];advance(4.9);agentLive=YES;advance(30);
    VERIFY(!opens && testBit(app,FyMenuProcess));

    app=start();[app schedule];advance(0);VERIFY(launchMenu>0 && !imageCalls);
    advance(2);VERIFY(launchMenu==1 && !imageCalls);
    advance(8);VERIFY(imageCalls==1);
    advance(18);VERIFY(app->_status!=nil && testBit(app,FyMenuProcess|FyTopInset));
    advance(35);VERIFY(launchMenu==1 && sends>0 && lastStatus==app->_bits);
    app=start();owner=0;[app schedule];advance(40);VERIFY(!launches && !opens && !imageCalls);
    app=start();owner=0;[app schedule];advance(9);owner=501;activateOnKick=YES;advance(40);
    VERIFY(launchMenu==1 && agentLive);
    TARGET("M1 delayed active session and menu",app->_status && statusItems==1 && testBit(app,FyMenuProcess|FyTopInset));
    app=start();hang=YES;[app schedule];advance(50);
    VERIFY(taskStops==5 && !app->_status && app->_repairing);
    advance(59);VERIFY(opens==1 && agentLive && !app->_repairing && taskStops==5);
    advance(80);
    TARGET("M2 late agent after kick timeout",app->_status && statusItems==1 && testBit(app,FyOpenMenu|FyMenuProcess|FyTopInset));
    NSStatusItem *first=app->_status;
    for(int i=0;i<10;++i) [app report];
    advance(95);
    TARGET("M2b reports are idempotent",statusItems==1 && app->_status==first);
    app=start();delayOpen=YES;kickRC=1;[app repair];advance(5);
    VERIFY(opens==1 && !agentLive);
    [app repairAgain:nil];advance(10);TARGET("M3 no overlapping kick during an outstanding open",launchMenu==2 && opens==1 && app->_repairing);
    advance(40);
    app=start();neverOpen=YES;[app repair];advance(16.99);
    TARGET("M4 preserve in-flight guard before workspace timeout",app->_repairing);
    advance(17);VERIFY(!app->_repairing && opens==1);
    neverOpen=NO;[app repairAgain:nil];advance(25);
    VERIFY(launchMenu==2 && opens==2 && agentLive && testBit(app,FyOpenMenu));
    app=start();lateSeconds=13;openError=YES;[app repair];advance(17);
    VERIFY(!app->_repairing && !agentLive && opens==1);
    neverOpen=YES;[app repairAgain:nil];advance(18);
    VERIFY(app->_repairing && launchMenu==2);
    advance(22.5);[app repairAgain:nil];
    TARGET("M5 old callback cannot unlock a newer in-flight attempt",launchMenu==2 && opens==2 && app->_repairing);
    advance(34.1);VERIFY(!app->_repairing);

    app=start();agentLive=YES;owner=0;[app repairAgain:nil];
    TARGET("M6 inactive manual retry stays silent",!alerts && !launches);
    app=start();owner=0;agentLive=YES;[app schedule];advance(19);
    TARGET("M7 inactive status item deferred",!app->_status && !statusItems);
    owner=501;advance(35);VERIFY(app->_status && statusItems==1);
    app=start();agentLive=YES;noFrame=YES;[app schedule];advance(18);
    VERIFY(!statusItems);noFrame=NO;advance(35);
    TARGET("M8 top inset appears after launch",statusItems==1 && app->_status);

    app=start();agentLive=YES;statusUnavailable=YES;[app schedule];advance(18);
    VERIFY(!app->_status && !statusItems);statusUnavailable=NO;advance(40);
    TARGET("M9 creation returned nil once",app->_status && statusItems==1);
    app=start();lateSeconds=35;[app schedule];advance(39); // 1s before the reply at +5+35
    VERIFY(!agentLive && !app->_status && !app->_repairing);
    advance(50);
    TARGET("M10 agent appears beyond final timer",app->_status && statusItems==1 && agentLive && !app->_repairing);
    app=start();failWithUID=YES;[app repair];advance(40);
    TARGET("M11 nil console owner fails closed even if UID output was set",!launchMenu && !opens);
    app=start();noScreen=YES;agentLive=YES;[app schedule];advance(19);
    VERIFY(!app->_status); noScreen=NO; advance(35);
    TARGET("M12 delayed screen detection",app->_status && statusItems==1);
    printf("Checked %u menu scenarios\n",cases-base);
}

static void key(FydetabDesktop *app,unsigned id) {
    EventHotKeyID event={Signature,id};
    VERIFY(hotkey(NULL,&event,(__bridge void *)app)==noErr);
}
static void startup(void) {
    unsigned base=cases;
    FydetabDesktop *app;
    app=start();owner=0;[app schedule];advance(9);owner=501;advance(45);
    TARGET("D1 pending wallpaper after login at +9 s",imageCalls==1);
    app=start();owner=0;[app schedule];advance(22);owner=501;advance(45);
    TARGET("D2 pending menu after login at +22 s",launchMenu==1 && agentLive && app->_status);
    TARGET("D3 pending wallpaper after login at +22 s",imageCalls==1);
    app=start();noScreen=YES;[app schedule];advance(9);noScreen=NO;advance(45);
    TARGET("D4 delayed display gets a floating power button",panelShows==1 && app->_panel.isVisible);
    TARGET("D5 delayed display gets wallpaper",imageCalls==1);
    app=start();owner=0;[app schedule];advance(45);
    TARGET("D6 no panel for an inactive session",!panelShows);
    app=start();[app schedule];advance(2);[app toggleBackdrop:nil];advance(45);
    TARGET("D7 explicit local background wins over late startup",!imageCalls && app->_desktop && shown==1 && !hidden);
    app=start();owner=0;[app schedule];advance(57);owner=501;advance(100);
    TARGET("D8 finite fallback with no notifications",panelShows==1 && launchMenu==1 && imageCalls==1 && !queue.count);

    for(int event=0;event<3;event++) {
        app=start();noScreen=YES;[app schedule];advance(100);
        VERIFY(!launches && !panelShows && !queue.count);
        for(int i=0;i<256;i++) {
            if(event==0) [workspaceEvents postNotificationName:NSWorkspaceSessionDidBecomeActiveNotification object:nil];
            if(event==1) [workspaceEvents postNotificationName:NSWorkspaceScreensDidWakeNotification object:nil];
            if(event==2) [app applicationDidChangeScreenParameters:nil];
        }
        TARGET("D9 coalesce bursts of activation, wake and screen changes",queue.count==1);
        advance(101);VERIFY(!launches && !panelShows);
        noScreen=NO;advance(125);
        TARGET("D10 event precedes screen publication",panelShows==1 && imageCalls==1 && launchMenu==1 &&
               opens==1 && statusItems==1 && !queue.count);
        [app hide:nil];
        for(int i=0;i<256;i++) [app applicationDidChangeScreenParameters:nil];
        advance(140);
        TARGET("D11 honor explicitly hidden controls",panelShows==1 && !app->_panel.isVisible &&
               launches==3 && printSysCalls==1 && opens==1 && statusItems==1 && !queue.count);
        key(app,1);
        TARGET("D12 explicit hotkey reopens the hidden panel",panelShows==2 && toolMenus==1 && app->_panel.isVisible);
    }
    app=start();owner=0;[app schedule];advance(100);[app desktopChanged:nil];advance(120);
    TARGET("D13 inactive retry terminates",!queue.count && !launches && !panelShows);
    owner=501;current=[MockURL fileURLWithPath:customPath];[app desktopChanged:nil];advance(150);
    TARGET("D14 delayed personal picture is preserved",!imageCalls && !shown && panelShows==1 && testBit(app,FyWallpaperKept));

    for(int mode=0;mode<2;mode++) {
        app=start();[app schedule];advance(1);
        if(mode==0) [app picture:nil];
        else {preferences[Previous]=originalPath;[app restore:nil];}
        advance(100);
        TARGET("D15 never launch automatic task after a manual action",launches==3 && printSysCalls==1 && imageCalls==1);
    }
    app=start(); agentLive=YES;
    frameSize=NSMakeSize(90,140); loggedOut=YES;
    [app resumeDesktop]; loggedOut=NO; noScreen=YES;
    [app resumeDesktop]; noScreen=NO; secondScreen=YES;
    [app resumeDesktop]; secondScreen=NO;
    frameSize=NSMakeSize(0,100); [app resumeDesktop];
    frameSize=NSMakeSize(100,100); [app resumeDesktop];
    TARGET("Ignore absent, inactive, multiple, empty and square screens", !aspectReports);
    frameSize=NSMakeSize(90,100); [app resumeDesktop];
    TARGET("Use the frame even when the visible frame is landscape", aspectReports==1 && aspectValue==1);
    frameSize=NSMakeSize(70,100); [app resumeDesktop];
    TARGET("Ignore size changes within one aspect", aspectReports==1);
    frameSize=NSMakeSize(140,100); [app applicationDidChangeScreenParameters:nil]; advance(1);
    TARGET("Report a desktop switch to landscape", aspectReports==2 && aspectValue==2);
    for (int i=0;i<30;i++) {
        frameSize=NSMakeSize((i&1)?140:70,100);
        [app resumeDesktop];
    }
    TARGET("Bound orientation reports", aspectReports==8 && aspectValue==2);
    app=start(); agentLive=YES; frameSize=NSMakeSize(140,100); [app schedule]; advance(80);
    TARGET("Initial landscape reports once", aspectReports==1 && aspectValue==2);
    [app applicationWillTerminate:nil]; frameSize=NSMakeSize(70,100); [app resumeDesktop];
    TARGET("No reports after termination", aspectReports==1 && aspectValue==2);

    app=start();agentLive=YES;childDelay=5;[app schedule];advance(9);
    VERIFY(app->_painting);[app toggleBackdrop:nil];advance(90);
    TARGET("D16 manual overlay survives late auto completion",shown==1 && !hidden && app->_desktop);

    for(int mode=0;mode<5;mode++) {
        app=start();noScreen=mode==0;offConsole=mode==1;loggedOut=mode==2;
        if(mode==3) owner=502;
        unavailableUser=mode==4;
        [app schedule];advance(100);
        key(app,1);key(app,2);[app showTools:nil];[app power:nil];[app terminal:nil];[app checkWeather:nil];advance(101);
        TARGET("No Weather outside active session", !weatherOpens && !weatherProbes && !weatherStreams && !autoStreams);
        TARGET("D17 unavailable display or session blocks keys and buttons",!toolMenus && !powerRequests &&
               !terminals && !panelShows && !launches && !testBit(app,FyPowerRequested));
        owner=501;noScreen=offConsole=loggedOut=unavailableUser=NO;
        [workspaceEvents postNotificationName:NSWorkspaceSessionDidBecomeActiveNotification object:nil];
        advance(120);
        key(app,1);key(app,2);[app terminal:nil];advance(121);
        TARGET("D18 active user gets both keys and Terminal",toolMenus==1 && powerRequests==1 && terminals==1 &&
               testBit(app,FyPowerRequested|FyPowerSent|FyTerminalOpened) && panelShows==1 && imageCalls==1 && launchMenu==1);
        [app terminal:nil];advance(122);
        TARGET("D18b next click reuses Terminal",terminals==2);
        advance(123);[app showTools:nil];[app power:nil];advance(124);
        TARGET("D19 buttons use the same foreground policy",toolMenus==2 && powerRequests==2);
        TARGET("D19a Calendar enabled when idle",app->_calendarItem.enabled &&
               [app->_calendarItem.title isEqual:@"检查并补齐日历注册"]);
        FyWidgetBusy=YES;[app showTools:nil];
        TARGET("D19b Calendar disabled while checking",!app->_calendarItem.enabled);
        FyWidgetBusy=NO;FyWidgetManualUsed=YES;[app showTools:nil];
        TARGET("D19c Calendar request limited to one",!app->_calendarItem.enabled &&
               [app->_calendarItem.title isEqual:@"本次登录已检查日历"]);
        FyWidgetManualUsed=NO;
        TARGET("Weather never opens automatically", !weatherOpens && app->_weatherItem.enabled && !weatherStreams && autoStreams==1);
        weatherFail=YES; [app checkWeather:nil]; advance(125);
        TARGET("Allow retry on failed Weather launch", weatherOpens==1 && !app->_weatherRequested);
        weatherFail=NO; [app checkWeather:nil]; [app checkWeather:nil]; advance(144);
        TARGET("One active login and one manual stream even after launch failure", autoStreams==1 && weatherStreams==1);
        TARGET("Weather waits and resists re-entry", weatherOpens==2 && !weatherProbes);
        loggedOut=mode==1;
        advance(146);
        TARGET("Weather callback checks session", weatherProbes==(mode==1 ? 0 : 1));
        TARGET("Weather tracks a short-lived instance across its launch callback",
               weatherSamples==(mode==1 ? 0u : 1u) && weatherState==(mode==1 ? 0u : 15u));
    }
    {
        app=start(); advance(30); weatherHang=YES;
        [app checkWeather:nil]; advance(51);
        TARGET("Missing NSWorkspace callback cannot stall the check",
               weatherStreams==1 && weatherState==32 && weatherSamples==1 && weatherProbes==1 && !app->_weatherRequested);
    }
    // A first foreground event can precede the first frame by tens of
    // seconds. A user clicking again after visiting Notification Center
    // must be able to return to that same now-warm Weather instance.
    {
        app=start(); weatherCold=YES;
        [app checkWeather:nil]; advance(1); weatherInstance.active=YES;
        advance(22); [app showTools:nil];
        TARGET("Foreground Weather does not reactivate itself", !app->_weatherItem.enabled);
        [app checkWeather:nil]; advance(54);
        TARGET("No timed focus shift while waiting for first frames", !weatherActivations);
        weatherInstance.active=NO; [app showTools:nil];
        TARGET("Previously active Weather can return from Notification Center", app->_weatherItem.enabled);
        [app checkWeather:nil]; advance(56);
        weatherInstance.active=NO; [app checkWeather:nil]; advance(66);
        TARGET("Already observed Weather gets one warm request and no relaunch",
               weatherYields==1 && weatherActivations==1 && weatherOpens==1 && weatherStreams==1 &&
               weatherSamples==1 && weatherState==7 && weatherProbes==2);
    }
    // boot-82: launch finished, no foreground by +20, first frames only near +48.
    for (int mode=0; mode<6; ++mode) {
        app=start(); weatherCold=YES;
        [app checkWeather:nil]; advance(19);
        [app checkWeather:nil]; advance(21);
        TARGET("Weather stays single-flight until first directory snapshot",
               weatherOpens==1 && weatherStreams==1 && weatherProbes==1 && !weatherSamples);
        [app showTools:nil];
        TARGET("Boot-82 inactive Weather can be brought forward once", app->_weatherItem.enabled);
        advance(48);
        TARGET("No timed focus change", !weatherActivations);
        if (mode==1) weatherInstance.active=YES;
        if (mode==2) weatherInstance.terminated=YES;
        if (mode==3) loggedOut=YES;
        if (mode==4) [app applicationWillTerminate:nil];
        if (mode!=5) { [app checkWeather:nil]; [app checkWeather:nil]; }
        advance(51);
        weatherInstance.active=NO;
        advance(66);
        TARGET("Warm activation is explicit, bounded and instance specific",
               weatherActivations==(mode==0 ? 1u : 0u) && weatherYields==weatherActivations && weatherOpens==1 && weatherStreams==1);
        const BOOL ended=mode==3 || mode==4;
        TARGET("Late directory and foreground probes respect session lifetime",
               weatherProbes==(ended?1:2) && weatherSamples==(ended?0u:1u) &&
               weatherState==(ended?0u:mode==2?11u:mode==5?3u:7u));
        if (!ended) {
            [app checkWeather:nil];
            TARGET("Expired opportunity never reopens Weather",
                   weatherOpens==1 && weatherActivations==(mode==0 ? 1u : 0u));
        }
    }
    for(int mode=0;mode<2;mode++) {
        app=start();noQuartz=mode==0;incompleteQuartz=mode==1;[app schedule];advance(40);
        key(app,1);key(app,2);advance(42);
        TARGET("D20 optional Quartz metadata missing",powerRequests==1 && toolMenus==1 && panelShows==1);
    }
    app=start();advance(5);key(app,2);owner=0;advance(10);
    TARGET("D21 owner switches before dispatch",!powerRequests && !alerts && !testBit(app,FyPowerSent));

    app=start();owner=0;[app schedule];[app desktopChanged:nil];[app applicationWillTerminate:nil];owner=501;
    advance(100);[workspaceEvents postNotificationName:NSWorkspaceScreensDidWakeNotification object:nil];
    key(app,1);key(app,2);advance(110);
    TARGET("D22 termination cancels pending work",!panelShows && !launches && !toolMenus && !powerRequests && !queue.count);
    app=start();[app schedule];advance(4);[app applicationWillTerminate:nil];advance(100);
    TARGET("D23 termination cancels second-stage menu open",launchMenu==1 && !opens && !imageCalls && !queue.count);
    app=start();[app schedule];advance(3);
    TARGET("D23b applicationShouldTerminate closes LocalConsole and returns NSTerminateNow",
           [app applicationShouldTerminate:nil]==NSTerminateNow && consoleCloses==1 && app->_ending);
    advance(100);
    TARGET("D23c applicationShouldTerminate prevents later menu/wallpaper work",
           launchMenu==1 && !opens && !imageCalls && !printSysCalls && !queue.count);
    for(int mode=0;mode<2;mode++) {
        app=start();[app schedule];advance(4);
        if(mode) owner=502;
        else noScreen=YES;
        advance(12);
        TARGET("D24 defer second-stage launch until display and user return",!opens && !imageCalls);
        owner=501;noScreen=NO;[app desktopChanged:nil];advance(100);
        TARGET("D25 resume interrupted repair without repeating kick",opens==1 && launchMenu==1 && agentLive &&
               statusItems==1 && panelShows==1 && imageCalls==1);
    }
    printf("Checked %u startup and controls scenarios\n",cases-base);
}

static void picture(void) {
    unsigned base=cases;
    FydetabDesktop *app;
    for(NSString *path in @[originalPath,@"/System/Library/CoreServices/DefaultDesktop.heic",
           @"/System/Library/Desktop Pictures/Default.heic",@"/System/Library/Wallpaper/Image.png",
           @"/System/Library/PrivateFrameworks/WallpaperKit.framework/Default.heic",
           @"/Library/Application Support/com.apple.idleassetsd/Customer/Default.jpg"]) {
        app=start(); current=[MockURL fileURLWithPath:path];
        autoPicture(app);
        VERIFY([current.path isEqual:boardPath] && imageCalls==1 && getImageCalls==2);
        VERIFY([preferences[Previous] isEqual:path] && [preferences[AlreadyTried] boolValue]);
        VERIFY(testBit(app,FyWallpaperSet|FyWallpaperMatch) && !shown);
        [app restore:nil];advance(tick);
        VERIFY([current.path isEqual:path] && testBit(app,FyWallpaperSet|FyWallpaperMatch) && !shown);
        autoPicture(app);
        VERIFY(testBit(app,FyWallpaperKept) && !testBit(app,FyWallpaperSet) && imageCalls==2);
        advance(20);VERIFY(!taskStops);
    }
    for(NSString *path in @[customPath,@"/System/Library/CoreServices/DefaultDesktop.heic2",
             @"/System/Library/Wallpapers/.default2/Custom.jpg",@"/System/Library/Wallpapers/.default/../Other.jpg",
             @"/System/Library/Desktop Pictures/../../../mock/test.png"]) {
        app=start(); current=[MockURL fileURLWithPath:path];autoPicture(app);
        VERIFY(!imageCalls && !shown && !preferences.count && testBit(app,FyWallpaperKept));
        [app picture:nil];advance(tick);
        VERIFY(imageCalls==1 && [current.path isEqual:boardPath] && !preferences[Previous]);
        [app restore:nil];advance(tick);VERIFY(alerts==1 && imageCalls==1);
    }
    app=start();current.host=@"other";autoPicture(app);VERIFY(!imageCalls && !shown && testBit(app,FyWallpaperKept));
    app=start();current.host=@"LOCALHOST";autoPicture(app);VERIFY(imageCalls==1 && testBit(app,FyWallpaperMatch));
    app=start();current.isFileURL=NO;autoPicture(app);VERIFY(!imageCalls && testBit(app,FyWallpaperKept));
    app=start();current=[MockURL fileURLWithPath:boardPath];autoPicture(app);
    VERIFY(!imageCalls && !shown && testBit(app,FyWallpaperMatch));
    app=start();preferences[AlreadyTried]=@YES;autoPicture(app);
    VERIFY(!imageCalls && !shown && testBit(app,FyWallpaperKept));
    app=start();preferences[Previous]=customPath;[app restore:nil];advance(tick);
    VERIFY(!imageCalls && !shown && alerts==1 && !testBit(app,FyWallpaperSet));
    app=start();preferences[Previous]=originalPath;unreachable=YES;
    [app restore:nil];advance(tick);VERIFY(!imageCalls && alerts==1 && !preferences[AlreadyTried]);
    app=start();preferences[Previous]=originalPath;didFail=YES;
    [app restore:nil];advance(tick);VERIFY(imageCalls==1 && alerts==1 && !preferences[AlreadyTried]);

    app=start();noChange=YES;autoPicture(app);
    VERIFY([current.path isEqual:originalPath] && [lastSet.path isEqual:boardPath]);
    VERIFY(shown==1 && testBit(app,FyWallpaperSet|FyWallpaperFallback) && !testBit(app,FyWallpaperMatch));
    VERIFY(!preferences[AlreadyTried] && [preferences[Previous] isEqual:originalPath]);
    noChange=NO;autoPicture(app);
    VERIFY(hidden==1 && !app->_desktop && [preferences[AlreadyTried] boolValue] && testBit(app,FyWallpaperMatch));
    noChange=YES;[app toggleBackdrop:nil];[app restore:nil];advance(tick);
    VERIFY([current.path isEqual:boardPath] && [lastSet.path isEqual:originalPath]);
    VERIFY(!app->_desktop && testBit(app,FyWallpaperSet) && !testBit(app,FyWallpaperMatch));
    VERIFY([app->_imageInfo.title isEqual:@"已请求恢复系统背景"]);

    for(int mode=0;mode<4;++mode) {
        app=start(); noImage=mode==0; noScreen=mode==1; unreachable=mode==2; didFail=mode==3;
        autoPicture(app);VERIFY(imageCalls==(mode==3) && !testBit(app,FyWallpaperSet) && !preferences.count);
        VERIFY(shown==(mode>=2));
    }
    app=start();autoPicture(app);[app toggleBackdrop:nil];[app toggleBackdrop:nil];
    VERIFY(shown==1 && hidden==1 && !testBit(app,FyWallpaperFallback));
    app=start();owner=0;autoPicture(app);VERIFY(!launches && !imageCalls && !shown);
    app=start();childDelay=2;[app picture:nil];[app picture:nil];advance(1);owner=0;advance(3);
    VERIFY(launches==1 && !imageCalls && !shown && testBit(app,FyWallpaperKept));
    app=start();current=[MockURL fileURLWithPath:customPath];hang=YES;autoPicture(app);
    VERIFY(app->_painting);advance(11.99);VERIFY(app->_painting && !taskStops);
    advance(12);VERIFY(!app->_painting && !shown && !imageCalls && taskStops==1 && sends==1);
    advance(25);VERIFY(sends==1 && !alerts);
    app=start();hang=YES;[app picture:nil];advance(12);
    VERIFY(shown==1 && taskStops==1 && testBit(app,FyWallpaperFallback));
    [app restore:nil];advance(24);VERIFY(shown==1 && hidden==0 && taskStops==2 && alerts==1);
    app=start();failLaunch=YES;autoPicture(app);VERIFY(!shown && !imageCalls && !app->_painting);
    [app picture:nil];advance(tick);VERIFY(shown==1 && !imageCalls);
    app=start();kickSignal=YES;autoPicture(app);VERIFY(!testBit(app,FyWallpaperSet) && !shown);
    app=start();readFailure=YES;current=[MockURL fileURLWithPath:customPath];autoPicture(app);
    TARGET("P1 rejected child must preserve personal picture",!appLoads && !imageCalls && !shown &&
        !testBit(app,FyWallpaperSet) && testBit(app,FyWallpaperKept));
    app=start();switchedOnRead=YES;autoPicture(app);
    VERIFY(!imageCalls && !requestsAfterLogout);
    TARGET("P2 inactive during read",!paintsAfterLogout && !shown && !alerts);
    app=start();switchAfterWrite=YES;noChange=YES;autoPicture(app);
    TARGET("P2b inactive after accepted set",!paintsAfterLogout && !shown && !alerts);
    app=start();current=[MockURL fileURLWithPath:customPath];missingURL=YES;autoPicture(app);
    TARGET("P3 unknown current URL uses layer only",!imageCalls && [current.path isEqual:customPath]
        && !preferences.count && shown==1 && testBit(app,FyWallpaperFallback) && !testBit(app,FyWallpaperSet));
    [app toggleBackdrop:nil];advance(tick);
    TARGET("P3b layer reversible without preference writes",hidden==1 && !app->_desktop && !preferences.count);
    app=start();missingURL=YES;preferences[AlreadyTried]=@YES;autoPicture(app);
    VERIFY(!shown && !imageCalls && testBit(app,FyWallpaperKept));
    app=start();missingURL=YES;[app picture:nil];advance(tick);
    VERIFY(imageCalls==1 && [lastSet.path isEqual:boardPath]);
    app=start();childDelay=14;consumeTermination=YES;autoPicture(app);advance(12);
    VERIFY(taskStops==1 && !shown && !imageCalls);
    advance(15);
    TARGET("P4 delayed helper after timeout must not start a wallpaper write",
        !imageCalls && !testBit(app,FyWallpaperSet) && sends==1 && !preferences.count);
    for (int i=0; i<3; i++) {
        app=start();
        // Model a slow lookup before a still-unsubmitted request. The child
        // sees 12 seconds elapse while resolving the target file.
        resourceTime=-12;
        if(i==0) autoPicture(app);
        if(i==1) [app picture:nil];
        if(i==2) {preferences[Previous]=originalPath; [app restore:nil];}
        advance(13);
        TARGET("P4b deadline during lookup",!imageCalls && !testBit(app,FyWallpaperSet));
    }
    app=start();noChange=YES;autoPicture(app);current=[MockURL fileURLWithPath:customPath];autoPicture(app);
    TARGET("P5 remove automatic layer on positive personal readback",
        !app->_desktop && testBit(app,FyWallpaperKept) && !testBit(app,FyWallpaperFallback));
    app=start();current=[MockURL fileURLWithPath:customPath];[app toggleBackdrop:nil];autoPicture(app);
    VERIFY(app->_desktop && testBit(app,FyWallpaperFallback) && !imageCalls && !hidden);
    app=start();owner=0;[app toggleBackdrop:nil];
    TARGET("P6 inactive overlay request ignored",!shown && !paintsAfterLogout);
    app=start();switchAtResource=YES;autoPicture(app);
    TARGET("P7 switch during resource check cancels write",!imageCalls && !requestsAfterLogout && !shown && !alerts);
    app=start();hang=YES;[app restore:nil];advance(5);owner=0;advance(12);
    TARGET("P8 inactive restore timeout stays silent",!alerts && !app->_painting && !shown);
    app=start();hang=YES;[app picture:nil];advance(5);owner=0;advance(12);
    TARGET("P9 inactive image timeout stays silent",!paintsAfterLogout && !shown && !app->_painting);
    app=start();missingURL=YES;preferences[Previous]=originalPath;autoPicture(app);
    TARGET("P10 missing URL retains restore path",!imageCalls && shown==1 &&
        [preferences[Previous] isEqual:originalPath] && !preferences[AlreadyTried]);
    missingURL=NO;[app restore:nil];advance(tick);
    TARGET("P10b restore known path after unknown image",[lastSet.path isEqual:originalPath]
        && testBit(app,FyWallpaperMatch) && hidden==1);
    app=start();current=[MockURL fileURLWithPath:customPath];missingURL=YES;autoPicture(app);
    missingURL=NO;autoPicture(app);
    TARGET("P11 authoritative personal URL later replaces only automatic layer",!imageCalls && shown==1 &&
        hidden==1 && !preferences.count && !app->_desktop && testBit(app,FyWallpaperKept));
    app=start();noChange=YES;autoPicture(app);[app picture:nil];advance(tick);
    current=[MockURL fileURLWithPath:customPath];autoPicture(app);
    VERIFY(app->_desktop && !hidden);
    app=start();current=[MockURL fileURLWithPath:customPath];didFail=YES;autoPicture(app);
    VERIFY(!imageCalls && !preferences.count && !shown && testBit(app,FyWallpaperKept));
    // Legacy Sunrise.jpg from Boot #19.3 upgrades automatically once to official DefaultAerial.jpg:
    app=start();current=[MockURL fileURLWithPath:LegacySunrisePath];autoPicture(app);
    TARGET("P12 legacy Sunrise.jpg upgrades to official static wallpaper",
        [current.path isEqual:boardPath] && imageCalls==1 && [preferences[AlreadyTried] boolValue] && testBit(app,FyWallpaperMatch));
    // Fallback to bundle Sunrise.jpg when official system static image is absent:
    app=start();systemStaticMissing=YES;autoPicture(app);
    TARGET("P13 fallback to bundle Sunrise.jpg when system static missing",
        [current.path isEqual:fallbackBoardPath] && imageCalls==1 && testBit(app,FyWallpaperMatch));
    printf("Checked %u wallpaper scenarios\n",cases-base);
}
static void edgeCases(void) {
    unsigned base=cases;
    start(); VERIFY(helper("--picture")==Confirmed && imageCalls==1);
    start(); VERIFY(helper("--other")==64 && !imageCalls && !appLoads);
    start();owner=0;VERIFY(helper("--first-picture")==Kept && !imageCalls);
    for(int mode=0;mode<4;++mode) {
        start();
        if(mode==0) readFailure=YES;
        if(mode==1) fakeOptions="fyde-ui=0";
        if(mode==2) uidEffective=0;
        if(mode==3) fakeOptions="fydetab-usb=5 fyde-ui=1 fyde-ui=1";
        int code=helper("--first-picture");
        VERIFY(!appLoads && !imageCalls && !preferences.count);
        TARGET("P1 helper boot/session guard",code==Kept);
        TARGET("P1 quiet launch on denied session",helper("--aqua")==0);
        TARGET("P1 manual set and restore rejected",helper("--picture")==Kept && helper("--restore")==Kept);
    }
    printf("Checked %u helper dispatch scenarios\n",cases-base);
}
int main(void) {
    @autoreleasepool {
        menu(); startup(); picture(); edgeCases(); reset();
        printf("%u scenarios, %u checks, %u unexpected failures\n",cases,checks,failed);
    }
    return failed!=0;
}
