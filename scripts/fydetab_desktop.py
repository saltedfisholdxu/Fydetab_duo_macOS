"""Build, sign and validate the macOS Aqua controls and system support files bundled with this board."""
from __future__ import annotations
from pathlib import Path
import plistlib
import struct
import subprocess

ID = "org.fydetabduo.desktop"
APP = "Applications/Fydetab.app"
MAC = APP + "/Contents/MacOS/Fydetab"
INFO = APP + "/Contents/Info.plist"
RES = APP + "/Contents/_CodeSignature/CodeResources"
IMAGE = APP + "/Contents/Resources/Sunrise.jpg"
AGENT = f"Library/LaunchAgents/{ID}.plist"
# XNU's addon installer scans for missing parents starting at byte 17.
# Keep every first new directory long enough to create it on an unmodified Data.
WIFI = "Library/FydetabDuo/fydetab-wifi"
MENUBAR_FALLBACK = "Library/FydetabDuo/org.fydetabduo.menubar-fallback.plist"
MENUBAR_FF = "Library/Preferences/FeatureFlags/Domain/MenuBar.plist"
BOOTFIX_DAEMON = "Library/LaunchDaemons/org.fydetabduo.bootfix.plist"
BT_SKIP_AUTO = "private/etc/bluetool/SkipBluetoothAutomaticFirmwareUpdate"
BT_SKIP_BOOT = "private/etc/bluetool/SkipBluetoothFirmwareBoot"

BT_SKIP_AUTO_TEXT = b"# AP6275P BCM4362A2 RAM firmware is loaded by FydetabBluetooth.\n"
BT_SKIP_BOOT_TEXT = b"# Keep FydetabBluetooth 115200 baud H4 link without BlueTool re-flash.\n"

# One-shot root boot maintenance daemon:
#  1. Only runs on Fydetab UI boots (fyde-ui=1 in kern.bootargs).
#  2. Ensures com.apple.MenuBarAgent is not disabled in launchd's disabled.501.plist.
#  3. Clears stale Dock/IconServices caches once per NativeMaliMetal binary SHA-256
#     (strictly skipping SIP /private/var/folders/zz DataVault and symlinks, modeled
#     on upstream UniXNU scripts/build-boot-runtime.py ICON_CACHE_FUNCTION).
BOOTFIX_SCRIPT = r"""
args=$(/usr/sbin/sysctl -n kern.bootargs 2>/dev/null || true)
case " $args " in
  *" fyde-ui=1 "*) ;;
  *) exit 0 ;;
esac

# 1. Clear any stale launchd disabled override for MenuBarAgent on uid 501.
for dp in /private/var/db/com.apple.xpc.launchd/disabled.501.plist /private/var/db/com.apple.xpc.launchd/disabled.plist; do
  [ -f "$dp" ] || continue
  if /usr/bin/plutil -extract com.apple.MenuBarAgent raw "$dp" >/dev/null 2>&1; then
    /usr/bin/plutil -remove com.apple.MenuBarAgent "$dp" >/dev/null 2>&1 || true
  fi
done

# 2. One-shot IconServices cache refresh keyed by NativeMaliMetal binary digest.
metal="/Library/GPUBundles/NativeMaliMetal.bundle/Contents/MacOS/NativeMaliMetal"
state="/private/var/db/fydetabduo"
marker="$state/icon-cache-build"
[ -f "$metal" ] || exit 0
identity=$(/usr/bin/shasum -a 256 < "$metal" 2>/dev/null) || exit 0
[ "$identity" != "$(/bin/cat "$marker" 2>/dev/null)" ] || exit 0
[ ! -d "$marker" ] || exit 0
/bin/mkdir -p "$state" || exit 0
stamp=$(/usr/bin/mktemp "$state/.icon-cache-build.XXXXXXXX") || exit 0
trap '/bin/rm -f "$stamp"' EXIT
printf '%s\n' "$identity" > "$stamp" || exit 0

/bin/rm -rf /Library/Caches/com.apple.iconservices.store || true
if [ -d /private/var/folders ]; then
  for bucket in /private/var/folders/*; do
    [ -d "$bucket" ] && [ ! -L "$bucket" ] || continue
    [ "${bucket##*/}" != "zz" ] || continue
    [ -r "$bucket" ] && [ -x "$bucket" ] || continue
    for sub in "$bucket"/*; do
      [ -d "$sub" ] && [ ! -L "$sub" ] || continue
      [ -r "$sub" ] && [ -x "$sub" ] || continue
      for target in "$sub/C/com.apple.iconservices" "$sub/C/com.apple.iconservices.store"; do
        [ -e "$target" ] || [ -L "$target" ] || continue
        /bin/rm -rf -- "$target" || true
      done
    done
  done
fi
for svc in iconservicesd iconservicesagent; do
  /usr/bin/pkill -TERM -x "$svc" >/dev/null 2>&1 || true
done
/bin/mv -f "$stamp" "$marker" || true
""".strip() + "\n"

MODES = {
    MAC: 0o755,
    INFO: 0o644,
    RES: 0o644,
    IMAGE: 0o644,
    AGENT: 0o644,
    WIFI: 0o755,
    MENUBAR_FALLBACK: 0o644,
    MENUBAR_FF: 0o644,
    BOOTFIX_DAEMON: 0o644,
    BT_SKIP_AUTO: 0o644,
    BT_SKIP_BOOT: 0o644,
}
FRAMEWORKS = ["IOKit", "CoreFoundation", "SystemConfiguration", "Security"]


def agent():
    return dict(Label=ID, ProgramArguments=["/" + MAC, "--aqua"], RunAtLoad=True,
                LimitLoadToSessionType="Aqua", ProcessType="Interactive")


def info():
    return dict(CFBundleDevelopmentRegion="zh_CN", CFBundleExecutable="Fydetab",
                CFBundleIdentifier=ID, CFBundlePackageType="APPL", CFBundleVersion="20.0",
                CFBundleShortVersionString="1.0", CFBundleName="Fydetab",
                LSMinimumSystemVersion="15.0", LSUIElement=True, NSHighResolutionCapable=True,
                NSAppleEventsUsageDescription="仅在你选择关机时，请求系统显示关机确认对话框。")


def menubar_ff():
    return dict(
        MenuBarQFA=dict(Enabled=True),
        Overflow=dict(Enabled=True),
    )


def menubar_fallback():
    return dict(
        Label="org.fydetabduo.menubar-fallback",
        # An explicitly requested Aqua agent, using the launch contract of
        # the board helper. Leave Apple's App job and LSLaunchDLabel alone.
        ProgramArguments=["/System/Library/CoreServices/MenuBarAgent.app/Contents/MacOS/MenuBarAgent"],
        MachServices={"com.apple.MenuBarAgent.systemservices": True},
        LimitLoadToSessionType="Aqua",
        ProcessType="Interactive",
        # The caller owns the bounded retries. Do not race RunAtLoad or
        # leave launchd respawning a job observed only as runs>0 on boot 70.
        RunAtLoad=False,
        KeepAlive=False,
    )


def bootfix_daemon():
    return dict(
        Label="org.fydetabduo.bootfix",
        ProgramArguments=["/bin/sh", "-c", BOOTFIX_SCRIPT],
        RunAtLoad=True,
        KeepAlive=False,
        ProcessType="Background",
        StandardOutPath="/dev/null",
        StandardErrorPath="/dev/null",
    )


def frameworks(names):
    return [s for name in names for s in ["-framework", name]]


def validate(files):
    if set(files) != MODES.keys():
        raise ValueError("unexpected desktop payload paths")
    for name, (mode, value) in files.items():
        parts = name.split("/")
        first = ("/" + "/".join(parts[:2])).encode("ascii")
        bt_path = name.startswith("private/etc/bluetool/") and len(parts) == 4
        if (not bt_path and (parts[0] not in ("Applications", "Library") or len(parts) < 3
                or len(first) < len(b"/private/var/ngpu"))
                or len(name) >= 160 or ".." in name or "" in parts):
            raise ValueError(f"uninstallable desktop path: {name}")
        if not value or mode != MODES[name]:
            raise ValueError(f"invalid desktop file or permissions: {name}")
    for name, expected in (
        (AGENT, agent()),
        (INFO, info()),
        (MENUBAR_FF, menubar_ff()),
        (MENUBAR_FALLBACK, menubar_fallback()),
        (BOOTFIX_DAEMON, bootfix_daemon()),
    ):
        if plistlib.loads(files[name][1]) != expected:
            raise ValueError(f"wrong desktop launch policy: {name}")
    if files[BT_SKIP_AUTO][1] != BT_SKIP_AUTO_TEXT or files[BT_SKIP_BOOT][1] != BT_SKIP_BOOT_TEXT:
        raise ValueError("unexpected bluetool skip marker contents")
    resources = plistlib.loads(files[RES][1]).get("files2", {})
    import hashlib
    if resources.get("Resources/Sunrise.jpg", {}).get("hash2") != hashlib.sha256(files[IMAGE][1]).digest():
        raise ValueError("desktop image does not match sealed resources")
    image = files[IMAGE][1]
    if not image.startswith(b"\xff\xd8") or not image.endswith(b"\xff\xd9"):
        raise ValueError("wrong static image format")
    for name, markers in ((MAC, (b"FydetabDesktopStatus", b"FydetabMenuDiag", b"FydetabMenuTrace",
                                 b"FydetabConsoleStage", b"FydetabWidgetTrace", b"FydetabWidgetState",
                                 b"com.apple.widgetkit-extension", b"FydetabWidgetLog", b"FydetabWeatherState", b"timelines",
                                 b"-StartupAction", b"-NSWindowAllowsDeepBackingStores", b"-NSViewUseViewBackingStore",
                                 b"-Startup Window Settings", b"-Default Window Settings", b"Grass",
                                 b"fydetab-usb=5", b"fyde-ui=1",
                                 b"--first-picture", b"com.apple.MenuBarAgent", b"kickstart",
                                 b"org.fydetabduo.menubar-fallback.plist", b"DefaultAerial.jpg",
                                 b"FydetabBattery", b"FydetabBrightness", b"InstantAmperage", b"AudioQueueStart",
                                 b"/dev/cu.BLTH", b"FydetabEthernetController")),
                          (WIFI, (b"FydetabEthernetController", b"FydetabWifiScanList", b"join-open", b"disconnect"))):
        value = files[name][1]
        if struct.unpack_from("<4I", value) != (0xfeedfacf, 0x100000c, 0, 2):
            raise ValueError(f"expected plain arm64 Mach-O executable: {name}")
        if not all(key in value for key in markers):
            raise ValueError(f"missing markers in {name}: {[m for m in markers if m not in value]}")


def build(device: Path, work: Path, sdk, sign, pagesize=4096):
    if pagesize != 4096:
        raise ValueError("incorrect signing page size")
    src = device / "desktop"
    wifi = device / "package/FydetabWifi/tools"
    root = work / "desktop"
    for path in MODES:
        (root / path).parent.mkdir(exist_ok=True, parents=True)
    for path, obj in (
        (INFO, info()),
        (AGENT, agent()),
        (MENUBAR_FF, menubar_ff()),
        (MENUBAR_FALLBACK, menubar_fallback()),
        (BOOTFIX_DAEMON, bootfix_daemon()),
    ):
        (root / path).write_bytes(plistlib.dumps(obj, fmt=plistlib.FMT_XML))
    (root / BT_SKIP_AUTO).write_bytes(BT_SKIP_AUTO_TEXT)
    (root / BT_SKIP_BOOT).write_bytes(BT_SKIP_BOOT_TEXT)
    cc = ["xcrun", "--sdk", "macosx", "clang", "-isysroot", sdk,
          "-O2", "-Wall", "-Wextra", "-Werror"]
    host = work / "draw-fydetab-background"
    subprocess.run([*cc, "-std=c11", src / "Backdrop.c", "-o", host,
                    *frameworks(["CoreFoundation", "ImageIO", "CoreGraphics"])], check=True)
    subprocess.run([host, (root / IMAGE).resolve()], check=True)
    target = [*cc, "-target", "arm64-apple-macos15.0", "-I", wifi, "-Wl,-fixup_chains"]
    subprocess.run([*target, "-fobjc-arc", "-Wno-deprecated-declarations", src / "Fydetab.m",
                    src / "LocalConsole.m", src / "BoardControls.m", wifi / "WifiPanel.m", "-o", root / MAC,
                    "-lutil", *frameworks([*FRAMEWORKS, "AppKit", "Carbon", "CoreGraphics", "QuartzCore",
                                          "CoreAudio", "AudioToolbox"])], check=True)
    subprocess.run([*target, wifi / "fydetab-wifi.c", "-o", root / WIFI, *frameworks(FRAMEWORKS)], check=True)
    hashes = {"Fydetab": sign(root / APP, ID, pagesize),
              "fydetab-wifi": sign(root / WIFI, "org.fydetabduo.wifi", pagesize)}
    files = {p.relative_to(root).as_posix(): (MODES[p.relative_to(root).as_posix()], p.read_bytes())
             for p in root.rglob("*") if p.is_file()}
    validate(files)
    return [(name, *files[name]) for name in sorted(files)], hashes
