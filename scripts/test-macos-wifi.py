#!/usr/bin/env python3
"""Host regression for the AP6275P station / en0 bridge. No real Wi-Fi device or user profile."""
from pathlib import Path
import runpy
import subprocess
import tempfile
import struct

ROOT = Path(__file__).resolve().parents[1]
WIFI = ROOT / "package/FydetabWifi"
TESTS = WIFI / "tests"
FLAGS = ["-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-g"]


def section(src, start, end):
    assert src.count(start) == 1, start
    at = src.index(start)
    return src[at:src.index(end, at)]


def main(tmp):
    w = (WIFI / "FydetabWifi.cpp").read_text()
    e = (ROOT / "package/FydetabEthernet/FydetabEthernet.cpp").read_text()
    gen = runpy.run_path(str(ROOT / "scripts/build-macos-wifi.py"))
    assert len(gen["BLOBS"]) == 3
    assert "kWifiJoin" not in w and "dumpFwConsole" not in w and "%.*s" not in w
    assert "fydetab_wifi_tx_mbuf" not in e and "fydetab_wifi_start();" in e
    assert "kInputOptionQueuePacket" not in e
    assert 'extern "C" void fydetab_hid_screen_aspect(unsigned) __attribute__((weak_import));' in e
    assert "readpassphrase(" in (WIFI / "tools/fydetab-wifi.c").read_text()
    assert "NSSecureTextField" in (WIFI / "tools/WifiPanel.m").read_text()
    blob = gen["nvram_blob"](b" #ignored\n a=b # trailing\nx=y\n")
    assert blob[:-4] == b"a=b\0x=y\0\0\0\0\0" and blob[-4:] == struct.pack("<I", 0xfffc0003)
    for malformed in (b"\x00", b"#", b"x=" + b"1" * 40000):
        try:
            gen["nvram_blob"](malformed)
        except ValueError:
            continue
        raise AssertionError("malformed NVRAM accepted")
    # Reject wrong vendor inputs without publishing a stale or partial include.
    (tmp / gen["BLOBS"][0][1]).write_bytes(b"bad")
    try:
        gen["build"](tmp, tmp / "wifi_fw.inc")
    except ValueError:
        assert not (tmp / "wifi_fw.inc").exists()
    else:
        raise AssertionError("unexpected firmware accepted")
    print("PASS firmware allowlist, NVRAM framing and malformed input rejection")
    fragments = [
        section(w, "inline uint16_t le16(", "uint64_t nowUs()"),
        section(w, "struct BssInfoLe {", "IOLock *gLock;"),
        section(w, "void addBss(", "// ---- Station queues"),
        section(w, "constexpr unsigned kTxSlots", "void deleteTxFlowRing() {"),
        section(w, "void finishConnect(int result) {", "bool queueFrame("),
        section(w, "bool queueFrame(", "int allocTxSlot("),
        section(w, "void onData(const uint8_t *eth, unsigned length) {", "void refreshStatus("),
        section(w, "bool handleRequests() {", "void scanOnce("),
        section(w, "int nw_wifi_scan(", "int nw_wifi_bss_count("),
        section(w, "int nw_wifi_connect(", "void nw_wifi_tx_reasons("),
        section(e, "volatile uint32_t gEthTxAccepted", "}  // namespace"),
        section(e, "UInt32 FydetabEthernetController::outputPacket(", "const OSString *FydetabEthernetController::newVendorString"),
        section(e, "IOReturn FydetabEthernetController::setProperties(", "void FydetabEthernetController::updateMacProperty("),
    ]
    (tmp / "station.inc").write_text("\n".join(fragments))
    # Compile only the real IOCTL and control ring paths. The test supplies
    # memory instead of PCIe, a monotonic clock and synthetic completions.
    wire = [
        section(w, "enum : uint8_t {\n  kMsgGenStatus", "// ---- Little/Big endian"),
        section(w, "constexpr unsigned kRingCtrlSubDepth", "uint16_t readRingIdx("),
        section(w, "uint16_t ringAvailWrite(", "void sendMbData("),
        section(w, "bool postIoctlRespBuf(", "bool postEventBuf("),
        section(w, "uint16_t gTransId;", "// The station has one hardware TX flow."),
        section(w, "uint32_t gStatEvents,", "    case kMsgWlEvent: {"),
        "    default: assert(false); } }",
        section(w, "bool drainD2hRing(", "void idle("),
        section(w, "constexpr int kErrTimeout", "int iovarGet("),
    ]
    (tmp / "ioctl.inc").write_text("\n".join(wire))
    (tmp / "layout.inc").write_text(section(w, "  const uint16_t depths[5]", "  for (unsigned i = 0; i < 5;"))
    ethernet = [
        section(e, "volatile uint32_t gEthRxEnqueued", "}  // namespace"),
        section(e, "void FydetabEthernetController::deliverRxMbuf(", "void FydetabEthernetController::refreshLink("),
        section(e, 'extern "C" void fydetab_eth_rx_frame(', 'extern "C" bool fydetab_eth_sync_mac('),
    ]
    (tmp / "ethernet.inc").write_text("\n".join(ethernet))
    for name, compiler, args in (
        ("Ethernet.cpp", "clang++", ["-std=c++17"]),
        ("Station.cpp", "clang++", ["-std=c++17"]),
        ("Ioctl.cpp", "clang++", ["-std=c++17", "-Wno-unused-const-variable"]),
        ("WifiAddress.m", "clang", ["-fobjc-arc", "-I", WIFI / "tools",
                                     "-framework", "Foundation", "-framework", "CoreFoundation", "-framework", "SystemConfiguration"]),
        ("User.m", "clang", ["-fobjc-arc", "-framework", "AppKit", "-framework", "IOKit",
                             "-framework", "CoreFoundation", "-framework", "SystemConfiguration", "-framework", "Security"]),
    ):
        binary = tmp / Path(name).stem
        subprocess.run([compiler, *FLAGS, *args, "-I", WIFI, "-I", tmp, TESTS / name, "-o", binary], check=True)
        if name == "WifiAddress.m":
            imports = subprocess.check_output(["nm", "-u", binary], text=True)
            for prefix in ("_SCDynamicStore", "_SCNetwork", "_SCPreferences", "_IORegistry", "_IOService",
                           "_DHCPInfo", "_Authorization", "_socket", "_connect", "_getifaddrs"):
                assert prefix not in imports, f"live device or network access in mock test: {prefix}"
        subprocess.run([binary], check=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        main(Path(temp))
