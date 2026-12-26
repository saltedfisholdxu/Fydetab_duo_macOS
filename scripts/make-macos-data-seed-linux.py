#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Linux-native APFS macOS Data seed (`data.dbr`) builder for UniXNU (Fydetab Duo / RK3588S).

Creates a clean, apfsck-verified sparse APFS container (`Data` volume) packed into DarwinBoot's
`DBRDISK1` format without requiring macOS or sudo:

  1. Formats a sparse raw APFS container of `--gib` GiB (default 64 GiB for the 100 GiB
     `macos_userdata` partition) via `mkapfs` (from `linux-apfs/apfsprogs`) on a sparse temp file
     (uses minimal host disk space regardless of virtual GiB size).
  2. Populates a multi-level APFS Catalog B-Tree, Volume OMAP, ExtentRef B-Tree, and Spaceman
     allocation bitmaps/CIB/header directly from `/System/Library/Templates/Data` inside the
     macOS OS APFS/SHNGROOT image (preserving real uid/gid/mode and decompressing `decmpfs`),
     plus `--skip-setup`, local admin user (`--user`), default timezone (`--timezone`), and
     ANSI keyboard type (`--keyboard-type`).
  3. Verifies the raw APFS image with `apfsck` (exit 0 required).
  4. Packs the sparse raw image with UniXNU's `packed_ramdisk.py` (`DBRDISK1`), verifies
     `packed_ramdisk.inspect()` and `runtime.py:seed_uuid()`, and removes the temporary raw file.

Safety guarantees:
  - Strictly offline file creation: NEVER opens or writes `/dev/*`.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import plistlib
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BLOCK_SIZE = 4096
MKFS_XID = 1

# APFS object / B-Tree / catalog constants (from Apple APFS spec & apfsprogs/include/apfs/raw.h)
APFS_NX_MAGIC = b"NXSB"
APFS_VOL_MAGIC = b"APSB"

APFS_OBJ_VIRTUAL = 0x00000000
APFS_OBJ_PHYSICAL = 0x40000000
APFS_OBJ_EPHEMERAL = 0x80000000

APFS_OBJECT_TYPE_INVALID = 0x00000000
APFS_OBJECT_TYPE_BTREE = 0x00000002
APFS_OBJECT_TYPE_BTREE_NODE = 0x00000003
APFS_OBJECT_TYPE_SPACEMAN = 0x00000005
APFS_OBJECT_TYPE_SPACEMAN_CIB = 0x00000007
APFS_OBJECT_TYPE_OMAP = 0x0000000B
APFS_OBJECT_TYPE_FS = 0x0000000D
APFS_OBJECT_TYPE_FSTREE = 0x0000000E
APFS_OBJECT_TYPE_BLOCKREFTREE = 0x0000000F

APFS_BTNODE_ROOT = 0x0001
APFS_BTNODE_LEAF = 0x0002
APFS_BTNODE_FIXED_KV_SIZE = 0x0004
APFS_BTOFF_INVALID = 0xFFFF

APFS_BTREE_PHYSICAL = 0x00000010
APFS_BTREE_KV_NONALIGNED = 0x00000040

APFS_TYPE_EXTENT = 2
APFS_TYPE_INODE = 3
APFS_TYPE_XATTR = 4
APFS_TYPE_DSTREAM_ID = 6
APFS_TYPE_FILE_EXTENT = 8
APFS_TYPE_DIR_REC = 9

APFS_KIND_NEW = 1

APFS_ROOT_DIR_PARENT = 1
APFS_ROOT_DIR_INO_NUM = 2
APFS_PRIV_DIR_INO_NUM = 3
APFS_MIN_USER_INO_NUM = 16

APFS_INODE_NO_RSRC_FORK = 0x00008000
APFS_INO_EXT_TYPE_NAME = 4
APFS_INO_EXT_TYPE_DSTREAM = 8
APFS_XF_DO_NOT_COPY = 0x02
APFS_XF_SYSTEM_FIELD = 0x20

APFS_XATTR_DATA_EMBEDDED = 0x0002
APFS_XATTR_FILE_SYSTEM_OWNED = 0x0004
APFS_XATTR_NAME_SYMLINK = "com.apple.fs.symlink"

APFS_PROTECTION_CLASS_DIR_NONE = 0
APFS_CRYPTO_SW_ID = 4

DT_DIR = stat.S_IFDIR >> 12   # 4
DT_REG = stat.S_IFREG >> 12   # 8
DT_LNK = stat.S_IFLNK >> 12   # 10

BTREE_NODE_HDR_SIZE = 56
BTREE_INFO_SIZE = 40
INODE_VAL_HDR_SIZE = 92

FORBIDDEN_WRITE_PREFIXES = (
    "/dev",
)

TEMPLATE = "System/Library/Templates/Data"

# Matches UniXNU/scripts/make-macos-data-seed.py SkipSetupItems
SETUP_SKIP_ITEMS = [
    "Accessibility", "AdditionalPrivacySettings", "Appearance", "AppleID", "AppStore",
    "Biometric", "Diagnostics", "DisplayTone", "EnableLockdownMode", "FileVault",
    "iCloudDiagnostics", "iCloudStorage", "Intelligence", "Location", "OSShowcase",
    "Privacy", "Restore", "Safety", "ScreenTime", "Siri", "SoftwareUpdate",
    "TermsOfAddress", "TextSize", "TOS", "TouchIDPrompt", "UnlockWithWatch",
    "Wallpaper", "Welcome",
]

# Standard macOS /usr/share/firmlinks & runtime Data directories (mode, uid, gid)
MACOS_DATA_DIRS: List[Tuple[str, int, int, int]] = [
    ("Applications", 0o775, 0, 80),
    ("Applications/Utilities", 0o755, 0, 0),
    ("Library", 0o755, 0, 0),
    ("Library/Application Support", 0o755, 0, 0),
    ("Library/Caches", 0o1777, 0, 0),
    ("Library/Extensions", 0o755, 0, 0),
    ("Library/Filesystems", 0o755, 0, 0),
    ("Library/Keychains", 0o755, 0, 0),
    ("Library/LaunchAgents", 0o755, 0, 0),
    ("Library/LaunchDaemons", 0o755, 0, 0),
    ("Library/Logs", 0o755, 0, 0),
    ("Library/Managed Preferences", 0o755, 0, 0),
    ("Library/Preferences", 0o755, 0, 0),
    ("Library/Preferences/SystemConfiguration", 0o755, 0, 0),
    ("Library/Security", 0o755, 0, 0),
    ("Library/Updates", 0o755, 0, 0),
    ("System", 0o755, 0, 0),
    ("System/Library", 0o755, 0, 0),
    ("System/Library/Assets", 0o755, 0, 0),
    ("System/Library/AssetsV2", 0o755, 0, 0),
    ("System/Library/Caches", 0o755, 0, 0),
    ("System/Library/PreinstalledAssetsV2", 0o755, 0, 0),
    ("System/Library/Services", 0o755, 0, 0),
    ("System/Library/Speech", 0o755, 0, 0),
    ("Users", 0o755, 0, 0),
    ("Users/Shared", 0o1777, 0, 0),
    ("Volumes", 0o755, 0, 0),
    ("cores", 0o1775, 0, 80),
    ("opt", 0o755, 0, 0),
    ("private", 0o755, 0, 0),
    ("private/etc", 0o755, 0, 0),
    ("private/tmp", 0o1777, 0, 0),
    ("private/var", 0o755, 0, 0),
    ("private/var/audit", 0o700, 0, 0),
    ("private/var/db", 0o755, 0, 0),
    ("private/var/db/SystemPolicyConfiguration", 0o755, 0, 0),
    ("private/var/db/analyticsd", 0o755, 0, 0),
    ("private/var/db/caches", 0o755, 0, 0),
    ("private/var/db/com.apple.xpc.launchd", 0o755, 0, 0),
    ("private/var/db/crls", 0o755, 0, 0),
    ("private/var/db/diagnostics", 0o755, 0, 0),
    ("private/var/db/dslocal", 0o755, 0, 0),
    ("private/var/db/dslocal/nodes", 0o755, 0, 0),
    ("private/var/db/dslocal/nodes/Default", 0o700, 0, 0),
    ("private/var/db/dslocal/nodes/Default/groups", 0o700, 0, 0),
    ("private/var/db/dslocal/nodes/Default/users", 0o700, 0, 0),
    ("private/var/db/hardware-volume", 0o755, 0, 0),
    ("private/var/db/timezone", 0o755, 0, 0),
    ("private/var/db/uuidtext", 0o755, 0, 0),
    ("private/var/empty", 0o555, 0, 0),
    ("private/var/folders", 0o755, 0, 0),
    ("private/var/log", 0o755, 0, 0),
    ("private/var/mobile", 0o755, 0, 0),
    ("private/var/msgs", 0o755, 0, 0),
    ("private/var/ngpu", 0o755, 0, 0),
    ("private/var/root", 0o750, 0, 0),
    ("private/var/run", 0o775, 0, 1),
    ("private/var/spool", 0o755, 0, 0),
    ("private/var/tmp", 0o1777, 0, 0),
    ("private/var/vm", 0o755, 0, 0),
    ("usr", 0o755, 0, 0),
    ("usr/libexec", 0o755, 0, 0),
    ("usr/libexec/cups", 0o755, 0, 0),
    ("usr/local", 0o755, 0, 0),
    ("usr/share", 0o755, 0, 0),
    ("usr/share/snmp", 0o755, 0, 0),
]

# Signed bundle symlinks matching UniXNU/scripts/make-macos-data-seed.py READONLY
MACOS_DATA_SYMLINKS: List[Tuple[str, str]] = [
    ("Library/Apple", f"/{TEMPLATE}/Library/Apple"),
    ("Library/Application Support/Apple", f"/{TEMPLATE}/Library/Application Support/Apple"),
    ("Library/Documentation", f"/{TEMPLATE}/Library/Documentation"),
    ("Library/WebServer", f"/{TEMPLATE}/Library/WebServer"),
]


def _guard_output_path(path: Path) -> Path:
    resolved = path.resolve()
    s = str(resolved)
    for prefix in FORBIDDEN_WRITE_PREFIXES:
        if s == prefix or s.startswith(prefix + "/"):
            raise PermissionError(f"Refusing to write inside protected path: {resolved}")
    return resolved


def _make_crc32c_table() -> List[int]:
    poly = 0x82F63B78
    table: List[int] = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = (crc >> 1) ^ poly if (crc & 1) else (crc >> 1)
        table.append(crc)
    return table


_CRC32C_TABLE = _make_crc32c_table()


def crc32c(crc: int, data: bytes) -> int:
    for b in data:
        crc = _CRC32C_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc & 0xFFFFFFFF


def apfs_dentry_hash_ascii(name: str, case_insensitive: bool = True) -> int:
    """Compute APFS 22-bit CRC-32C dentry hash (matches apfsprogs key.c:dentry_hash for ASCII names)."""
    folded = name.lower() if case_insensitive else name
    h = 0xFFFFFFFF
    for ch in folded:
        code = ord(ch)
        if code >= 0x80:
            raise ValueError(f"Non-ASCII filename not supported in offline seed builder: {name!r}")
        h = crc32c(h, struct.pack("<I", code))
    return (h & 0x3FFFFF) << 10


def fletcher64_bytes(data: bytes) -> bytes:
    """Compute APFS Fletcher-64 checksum over `data` (block[8:])."""
    lo = 0
    hi = 0
    for (word,) in struct.iter_unpack("<I", data):
        lo = (lo + word) % 0xFFFFFFFF
        hi = (hi + lo) % 0xFFFFFFFF
    c0 = 0xFFFFFFFF - ((lo + hi) % 0xFFFFFFFF)
    c1 = 0xFFFFFFFF - ((lo + c0) % 0xFFFFFFFF)
    return struct.pack("<II", c0, c1)


def set_obj_header(buf: bytearray, oid: int, xid: int, obj_type: int, subtype: int) -> None:
    struct.pack_into("<QQII", buf, 8, oid, xid, obj_type, subtype)
    buf[0:8] = fletcher64_bytes(bytes(buf[8:]))


def round_up(val: int, align: int) -> int:
    return ((val + align - 1) // align) * align


@dataclass
class FsNode:
    ino: int
    parent_ino: int
    name: str
    kind: str  # "dir", "file", "symlink"
    mode: int
    uid: int = 0
    gid: int = 0
    data: bytes = b""
    target: str = ""
    children: List["FsNode"] = field(default_factory=list)
    phys_bno: int = 0
    blkcnt: int = 0


KCPASSWORD_KEY = bytes.fromhex("7d895223d2bcddeaa3b91f")


def _kcpassword(password: str) -> bytes:
    """/private/etc/kcpassword as loginwindow reads it (XORed with cyclic key, padded to 12 bytes)."""
    data = password.encode("utf-8") + b"\x00"
    data += bytes(-len(data) % 12)
    return bytes(b ^ KCPASSWORD_KEY[i % len(KCPASSWORD_KEY)] for i, b in enumerate(data))


def _apply_user_and_autologin(
    by_path: Dict[str, FsNode],
    all_nodes: List[FsNode],
    alloc_ino,
    ensure_dir,
    user_spec: Optional[str],
    auto_login: bool,
) -> None:
    """Seed a local admin user (uid 501, staff/admin), home dir + .skipbuddy, and optional auto-login."""
    if not user_spec:
        return
    if ":" not in user_spec:
        raise ValueError("--user must be in NAME:PASSWORD format")
    name, password = user_spec.split(":", 1)
    if not name or "/" in name:
        raise ValueError(f"Invalid username in --user: {name!r}")

    def put_file(rel: str, data: bytes, mode: int, uid: int = 0, gid: int = 0) -> None:
        if rel in by_path:
            node = by_path[rel]
            node.kind = "file"
            node.target = ""
            node.data = data
            node.mode = mode
            node.uid = uid
            node.gid = gid
            return
        parent_rel, _, fname = rel.rpartition("/")
        parent = ensure_dir(parent_rel)
        node = FsNode(
            ino=alloc_ino(), parent_ino=parent.ino, name=fname, kind="file",
            mode=mode, uid=uid, gid=gid, data=data,
        )
        parent.children.append(node)
        by_path[rel] = node
        all_nodes.append(node)

    uid, gid = 501, 20
    salt, iterations = os.urandom(32), 50000
    entropy = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations, 128)
    shadow = plistlib.dumps(
        {"SALTED-SHA512-PBKDF2": {"entropy": entropy, "iterations": iterations, "salt": salt}},
        fmt=plistlib.FMT_BINARY,
    )
    guid = str(uuid.uuid4()).upper()
    user_record = {
        "name": [name],
        "realname": [name],
        "uid": [str(uid)],
        "gid": [str(gid)],
        "home": [f"/Users/{name}"],
        "shell": ["/bin/zsh"],
        "generateduid": [guid],
        "passwd": ["********"],
        "authentication_authority": [
            ";ShadowHash;HASHLIST:<SALTED-SHA512-PBKDF2>",
            ";DisabledTags;SecureToken",
        ],
        "ShadowHashData": [shadow],
        "_writers_passwd": [name],
        "_writers_realname": [name],
        "_writers_hint": [name],
    }
    put_file(
        f"private/var/db/dslocal/nodes/Default/users/{name}.plist",
        plistlib.dumps(user_record, fmt=plistlib.FMT_BINARY),
        0o600,
    )

    for group in ("admin", "staff"):
        grel = f"private/var/db/dslocal/nodes/Default/groups/{group}.plist"
        if grel in by_path and by_path[grel].data:
            rec = plistlib.loads(by_path[grel].data)
            rec["users"] = [u for u in rec.get("users", []) if u != name] + [name]
            rec["groupmembers"] = [g for g in rec.get("groupmembers", []) if g != guid] + [guid]
            put_file(grel, plistlib.dumps(rec, fmt=plistlib.FMT_BINARY), 0o600)

    home_rel = f"Users/{name}"
    ensure_dir(home_rel, mode=0o750, uid=uid, gid=gid)
    for sub in ("Desktop", "Documents", "Downloads", "Library", "Movies", "Music", "Pictures"):
        ensure_dir(f"{home_rel}/{sub}", mode=0o700, uid=uid, gid=gid)
    ensure_dir(f"{home_rel}/Public", mode=0o755, uid=uid, gid=gid)
    ensure_dir(f"{home_rel}/Public/Drop Box", mode=0o733, uid=uid, gid=gid)
    put_file(f"{home_rel}/.skipbuddy", b"", 0o644, uid=uid, gid=gid)

    if auto_login:
        lw_rel = "Library/Preferences/com.apple.loginwindow.plist"
        prefs = plistlib.loads(by_path[lw_rel].data) if (lw_rel in by_path and by_path[lw_rel].data) else {}
        prefs["autoLoginUser"] = name
        put_file(lw_rel, plistlib.dumps(prefs, fmt=plistlib.FMT_BINARY), 0o644)
        put_file("private/etc/kcpassword", _kcpassword(password), 0o600)


def _apply_tz_and_keyboard(
    by_path: Dict[str, FsNode],
    all_nodes: List[FsNode],
    alloc_ino,
    ensure_dir,
    timezone_name: Optional[str],
    keyboard_types: Optional[List[str]],
) -> None:
    if timezone_name:
        rel = "private/etc/localtime"
        target = f"/var/db/timezone/zoneinfo/{timezone_name}"
        if rel in by_path:
            node = by_path[rel]
            node.kind = "symlink"
            node.data = b""
            node.target = target
            node.mode = 0o755
            node.uid = 0
            node.gid = 0
        else:
            parent = ensure_dir("private/etc")
            node = FsNode(
                ino=alloc_ino(), parent_ino=parent.ino, name="localtime",
                kind="symlink", mode=0o755, uid=0, gid=0, target=target,
            )
            parent.children.append(node)
            by_path[rel] = node
            all_nodes.append(node)

    if keyboard_types:
        types: Dict[str, int] = {}
        for entry in keyboard_types:
            key, _, val = entry.partition("=")
            if not val.isdigit() or len(key.split("-")) != 3 or not all(p.isdigit() for p in key.split("-")):
                raise ValueError(f"--keyboard-type {entry!r}: expected PRODUCT-VENDOR-COUNTRY=TYPE")
            types[key] = int(val)
        kb_rel = "Library/Preferences/com.apple.keyboardtype.plist"
        kb_data = plistlib.dumps({"keyboardtype": types}, fmt=plistlib.FMT_XML)
        if kb_rel in by_path:
            node = by_path[kb_rel]
            node.kind = "file"
            node.target = ""
            node.data = kb_data
            node.mode = 0o644
            node.uid = 0
            node.gid = 0
        else:
            parent = ensure_dir("Library/Preferences")
            node = FsNode(
                ino=alloc_ino(), parent_ino=parent.ino, name="com.apple.keyboardtype.plist",
                kind="file", mode=0o644, uid=0, gid=0, data=kb_data,
            )
            parent.children.append(node)
            by_path[kb_rel] = node
            all_nodes.append(node)


def build_fs_tree(
    skip_setup: bool = True,
    user_spec: Optional[str] = None,
    auto_login: bool = False,
    timezone_name: Optional[str] = None,
    keyboard_types: Optional[List[str]] = None,
) -> Tuple[FsNode, FsNode, List[FsNode], int]:
    """Construct the in-memory macOS Data directory, symlink, and file hierarchy."""
    root = FsNode(ino=APFS_ROOT_DIR_INO_NUM, parent_ino=APFS_ROOT_DIR_PARENT, name="root", kind="dir", mode=0o755)
    priv = FsNode(ino=APFS_PRIV_DIR_INO_NUM, parent_ino=APFS_ROOT_DIR_PARENT, name="private-dir", kind="dir", mode=0o755)
    by_path: Dict[str, FsNode] = {"": root}
    all_nodes: List[FsNode] = [root, priv]
    next_ino = APFS_MIN_USER_INO_NUM

    def ensure_dir(rel: str, mode: int = 0o755, uid: int = 0, gid: int = 0) -> FsNode:
        nonlocal next_ino
        if rel in by_path:
            return by_path[rel]
        parent_rel, _, name = rel.rpartition("/")
        parent = ensure_dir(parent_rel)
        node = FsNode(ino=next_ino, parent_ino=parent.ino, name=name, kind="dir", mode=mode, uid=uid, gid=gid)
        next_ino += 1
        parent.children.append(node)
        by_path[rel] = node
        all_nodes.append(node)
        return node

    for rel, mode, uid, gid in MACOS_DATA_DIRS:
        ensure_dir(rel, mode=mode, uid=uid, gid=gid)

    for rel, target in MACOS_DATA_SYMLINKS:
        parent_rel, _, name = rel.rpartition("/")
        parent = ensure_dir(parent_rel)
        node = FsNode(ino=next_ino, parent_ino=parent.ino, name=name, kind="symlink", mode=0o777, uid=0, gid=0, target=target)
        next_ino += 1
        parent.children.append(node)
        by_path[rel] = node
        all_nodes.append(node)

    if skip_setup:
        # 1. /private/var/db/.AppleSetupDone (0-byte file, 0644 root:wheel)
        db_dir = ensure_dir("private/var/db")
        setup_done = FsNode(
            ino=next_ino, parent_ino=db_dir.ino, name=".AppleSetupDone", kind="file",
            mode=0o644, uid=0, gid=0, data=b"",
        )
        next_ino += 1
        db_dir.children.append(setup_done)
        all_nodes.append(setup_done)

        # 2. /Library/Managed Preferences/com.apple.SetupAssistant.managed.plist
        mp_dir = ensure_dir("Library/Managed Preferences")
        plist_bytes = plistlib.dumps({"SkipSetupItems": SETUP_SKIP_ITEMS}, fmt=plistlib.FMT_XML)
        skip_plist = FsNode(
            ino=next_ino, parent_ino=mp_dir.ino, name="com.apple.SetupAssistant.managed.plist",
            kind="file", mode=0o644, uid=0, gid=0, data=plist_bytes,
        )
        next_ino += 1
        mp_dir.children.append(skip_plist)
        all_nodes.append(skip_plist)

    def _alloc_ino() -> int:
        nonlocal next_ino
        v_ino = next_ino
        next_ino += 1
        return v_ino

    _apply_user_and_autologin(by_path, all_nodes, _alloc_ino, ensure_dir, user_spec, auto_login)
    _apply_tz_and_keyboard(by_path, all_nodes, _alloc_ino, ensure_dir, timezone_name, keyboard_types)
    return root, priv, all_nodes, next_ino


TEMPLATE_ROOT = "System/Library/Templates/Data"
TEMPLATE_KEEP = ("private/", "Users/", "Library/Preferences/", "Library/Keychains/")
TEMPLATE_READONLY = (
    "Library/Apple",
    "Library/Application Support/Apple",
    "Library/Documentation",
    "Library/WebServer",
)

DECMPFS_XATTR_NAME = "com.apple.decmpfs"
RSRC_FORK_XATTR_NAME = "com.apple.ResourceFork"
DECMPFS_MAGIC = 0x636D7066  # 'fpmc' little-endian


def _load_decmpfs_decoders(liblzfse_a: Path, zig_bin: Path):
    """Compile (once) and load a tiny ctypes wrapper around liblzfse.a (LZVN + LZFSE)."""
    so_path = Path("/tmp/unixnu_liblzfse_wrap.so")
    if not so_path.is_file():
        c_src = Path("/tmp/unixnu_lzfse_wrap.c")
        c_src.write_text(
            "#include <stddef.h>\n"
            "#include <stdint.h>\n"
            "#include <string.h>\n"
            "typedef struct {\n"
            "    const uint8_t *src;\n"
            "    const uint8_t *src_end;\n"
            "    uint8_t *dst;\n"
            "    uint8_t *dst_begin;\n"
            "    uint8_t *dst_end;\n"
            "    uint8_t *dst_current;\n"
            "    size_t L, M, D;\n"
            "    int32_t d_prev;\n"
            "    int end_of_stream;\n"
            "} lzvn_decoder_state;\n"
            "extern void lzvn_decode(lzvn_decoder_state *state);\n"
            "extern size_t lzfse_decode_buffer(uint8_t *dst_buffer, size_t dst_size,\n"
            "    const uint8_t *src_buffer, size_t src_size, void *scratch_buffer);\n"
            "size_t decode_lzvn_raw(const uint8_t *src, size_t src_len, uint8_t *dst, size_t dst_len) {\n"
            "    lzvn_decoder_state s;\n"
            "    memset(&s, 0, sizeof(s));\n"
            "    s.src = src; s.src_end = src + src_len;\n"
            "    s.dst = dst; s.dst_begin = dst; s.dst_end = dst + dst_len; s.dst_current = dst;\n"
            "    lzvn_decode(&s);\n"
            "    return (size_t)(s.dst - dst);\n"
            "}\n"
            "size_t decode_lzfse_raw(const uint8_t *src, size_t src_len, uint8_t *dst, size_t dst_len) {\n"
            "    return lzfse_decode_buffer(dst, dst_len, src, src_len, NULL);\n"
            "}\n"
        )
        if not liblzfse_a.is_file():
            raise FileNotFoundError(f"liblzfse.a not found at {liblzfse_a}")
        if zig_bin.is_file():
            cmd = [str(zig_bin), "cc", "-shared", "-fPIC", "-O2", str(c_src), str(liblzfse_a), "-o", str(so_path)]
        else:
            cmd = ["cc", "-shared", "-fPIC", "-O2", str(c_src), str(liblzfse_a), "-o", str(so_path)]
        subprocess.run(cmd, check=True)
    lib = ctypes.CDLL(str(so_path))
    lib.decode_lzvn_raw.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
    lib.decode_lzvn_raw.restype = ctypes.c_size_t
    lib.decode_lzfse_raw.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
    lib.decode_lzfse_raw.restype = ctypes.c_size_t

    def decode_lzvn(comp: bytes, uncomp_len: int) -> bytes:
        if comp and comp[0] == 0x06:
            return comp[1 : 1 + uncomp_len]
        buf = ctypes.create_string_buffer(uncomp_len + 64)
        n = lib.decode_lzvn_raw(comp, len(comp), buf, uncomp_len)
        if n != uncomp_len:
            raise ValueError(f"LZVN decode length mismatch: got {n}, expected {uncomp_len}")
        return buf.raw[:n]

    def decode_lzfse(comp: bytes, uncomp_len: int) -> bytes:
        if comp and comp[0] == 0xFF and len(comp) >= 1 + uncomp_len:
            return comp[1 : 1 + uncomp_len]
        buf = ctypes.create_string_buffer(uncomp_len + 64)
        n = lib.decode_lzfse_raw(comp, len(comp), buf, uncomp_len + 64)
        if n != uncomp_len:
            raise ValueError(f"LZFSE decode length mismatch: got {n}, expected {uncomp_len}")
        return buf.raw[:n]

    return decode_lzvn, decode_lzfse


class _SimpleApfsInode:
    def __init__(self, vol: "_SimpleApfsVolume", ino_id: int, private_id: int, owner: int, group: int, mode: int, size: int):
        self._vol = vol
        self.ino_id = ino_id
        self.private_id = private_id
        self.owner = owner
        self.group = group
        self.mode = mode
        self.size = size

    def contents(self) -> bytes:
        return self._vol.read_stream(self.private_id, self.size)


class _SimpleApfsVolume:
    """Self-contained read-only APFS container/volume reader (no external apfs.py dependency)."""

    def __init__(self, path: Path, base_offset: int):
        self.fd = os.open(str(path), os.O_RDONLY)
        self.base = base_offset
        self._blk_cache: Dict[int, bytes] = {}
        self._omap_cache: Dict[Tuple[int, int], int] = {}

        sb0 = self._read_raw_block(0, 4096)
        if sb0[32:36] != APFS_NX_MAGIC:
            raise ValueError(f"{path}@{base_offset:#x}: missing NXSB magic")
        self.block_size = struct.unpack_from("<I", sb0, 36)[0]
        # Scan checkpoint descriptor area for the highest-xid NXSB superblock
        best_sb = sb0
        best_xid = struct.unpack_from("<Q", sb0, 16)[0]
        xp_desc_blocks = struct.unpack_from("<I", sb0, 0x68)[0]
        xp_desc_base = struct.unpack_from("<Q", sb0, 0x70)[0]
        if (xp_desc_blocks & 0x80000000) == 0 and xp_desc_blocks <= 4096:
            for i in range(xp_desc_blocks):
                blk = self._read_raw_block(xp_desc_base + i, self.block_size)
                if blk[32:36] == APFS_NX_MAGIC:
                    xid = struct.unpack_from("<Q", blk, 16)[0]
                    if xid >= best_xid:
                        best_xid = xid
                        best_sb = blk

        self.xid = best_xid
        nx_omap_bno = struct.unpack_from("<Q", best_sb, 0xA0)[0]
        vol_oid = 0
        for i in range(100):
            cand = struct.unpack_from("<Q", best_sb, 0xB8 + i * 8)[0]
            if cand != 0:
                vol_oid = cand
                break
        if vol_oid == 0:
            raise ValueError("APFS container has no volume OIDs")

        nx_omap = self._read_block(nx_omap_bno)
        nx_omap_root = struct.unpack_from("<Q", nx_omap, 0x30)[0]
        vol_bno = self._omap_lookup(nx_omap_root, vol_oid, self.xid)
        vsb = self._read_block(vol_bno)
        if vsb[32:36] != APFS_VOL_MAGIC:
            raise ValueError(f"Block {vol_bno} is not APSB")
        self.volname = vsb[0x2C0 : 0x2C0 + 256].split(b"\x00", 1)[0].decode("utf-8", "replace")
        vol_omap_bno = struct.unpack_from("<Q", vsb, 0x80)[0]
        vol_omap = self._read_block(vol_omap_bno)
        self.vol_omap_root = struct.unpack_from("<Q", vol_omap, 0x30)[0]
        self.cat_root_oid = struct.unpack_from("<Q", vsb, 0x88)[0]

    def close(self) -> None:
        os.close(self.fd)

    def _read_raw_block(self, bno: int, bsz: int) -> bytes:
        data = os.pread(self.fd, bsz, self.base + bno * bsz)
        if len(data) != bsz:
            raise IOError(f"Short read at APFS block {bno}")
        return data

    def _read_block(self, bno: int) -> bytes:
        blk = self._blk_cache.get(bno)
        if blk is None:
            blk = self._read_raw_block(bno, self.block_size)
            if len(self._blk_cache) > 8192:
                self._blk_cache.clear()
            self._blk_cache[bno] = blk
        return blk

    def _parse_btree_node(self, blk: bytes):
        btn_flags, btn_level, btn_nkeys, toc_off, toc_len = struct.unpack_from("<HHIHH", blk, 32)
        is_root = bool(btn_flags & APFS_BTNODE_ROOT)
        is_leaf = bool(btn_flags & APFS_BTNODE_LEAF)
        is_fixed = bool(btn_flags & APFS_BTNODE_FIXED_KV_SIZE)
        key_area = BTREE_NODE_HDR_SIZE + toc_off + toc_len
        val_end = self.block_size - (BTREE_INFO_SIZE if is_root else 0)
        return is_leaf, is_fixed, btn_nkeys, toc_off, key_area, val_end

    def _omap_lookup(self, omap_root_bno: int, target_oid: int, max_xid: int) -> int:
        cache_key = (omap_root_bno, target_oid)
        hit = self._omap_cache.get(cache_key)
        if hit is not None:
            return hit
        cur_bno = omap_root_bno
        while True:
            blk = self._read_block(cur_bno)
            is_leaf, is_fixed, nkeys, toc_off, key_area, val_end = self._parse_btree_node(blk)
            best_idx = -1
            for i in range(nkeys):
                if is_fixed:
                    k_off, _ = struct.unpack_from("<HH", blk, BTREE_NODE_HDR_SIZE + toc_off + i * 4)
                else:
                    k_off, _, _, _ = struct.unpack_from("<HHHH", blk, BTREE_NODE_HDR_SIZE + toc_off + i * 8)
                k_oid, k_xid = struct.unpack_from("<QQ", blk, key_area + k_off)
                if (k_oid, k_xid) <= (target_oid, max_xid):
                    best_idx = i
                else:
                    break
            if best_idx < 0:
                raise KeyError(f"OMAP OID {target_oid} not found")
            if is_fixed:
                k_off, v_off = struct.unpack_from("<HH", blk, BTREE_NODE_HDR_SIZE + toc_off + best_idx * 4)
            else:
                k_off, _, v_off, _ = struct.unpack_from("<HHHH", blk, BTREE_NODE_HDR_SIZE + toc_off + best_idx * 8)
            k_oid, _ = struct.unpack_from("<QQ", blk, key_area + k_off)
            if is_leaf:
                if k_oid != target_oid:
                    raise KeyError(f"OMAP leaf mismatch for OID {target_oid} (got {k_oid})")
                _flags, _size, paddr = struct.unpack_from("<IIQ", blk, val_end - v_off)
                self._omap_cache[cache_key] = paddr
                return paddr
            cur_bno = struct.unpack_from("<Q", blk, val_end - v_off)[0]

    def _cat_scan_obj(self, target_oid: int) -> List[Tuple[int, bytes, bytes]]:
        """Return all (rec_type, key_bytes, val_bytes) records in the Catalog B-tree with obj_id == target_oid."""
        out: List[Tuple[int, bytes, bytes]] = []

        def visit(node_oid: int) -> None:
            paddr = self._omap_lookup(self.vol_omap_root, node_oid, self.xid)
            blk = self._read_block(paddr)
            is_leaf, is_fixed, nkeys, toc_off, key_area, val_end = self._parse_btree_node(blk)
            if is_fixed:
                raise ValueError("Unexpected fixed-KV node in APFS catalog B-tree")
            entries = []
            for i in range(nkeys):
                k_off, k_len, v_off, v_len = struct.unpack_from("<HHHH", blk, BTREE_NODE_HDR_SIZE + toc_off + i * 8)
                k_abs = key_area + k_off
                hdr = struct.unpack_from("<Q", blk, k_abs)[0]
                oid = hdr & 0x0FFFFFFFFFFFFFFF
                rtype = hdr >> 60
                entries.append((oid, rtype, k_abs, k_len, val_end - v_off, v_len))
            if is_leaf:
                for oid, rtype, k_abs, k_len, v_abs, v_len in entries:
                    if oid == target_oid:
                        out.append((rtype, blk[k_abs : k_abs + k_len], blk[v_abs : v_abs + v_len]))
                    elif oid > target_oid:
                        break
            else:
                for i, (oid, _rtype, _ka, _kl, v_abs, _vl) in enumerate(entries):
                    if oid > target_oid:
                        break
                    next_oid = entries[i + 1][0] if i + 1 < len(entries) else (1 << 60)
                    if next_oid >= target_oid:
                        child_oid = struct.unpack_from("<Q", blk, v_abs)[0]
                        visit(child_oid)

        visit(self.cat_root_oid)
        return out

    def dir_entries(self, dir_ino: int) -> List[Tuple[str, int, int]]:
        res: List[Tuple[str, int, int]] = []
        for rtype, k, v in self._cat_scan_obj(dir_ino):
            if rtype != APFS_TYPE_DIR_REC:
                continue
            if len(k) >= 12:
                hlen = struct.unpack_from("<I", k, 8)[0] & 0x3FF
                if len(k) == 12 + hlen:
                    name = k[12 : 12 + hlen].rstrip(b"\x00").decode("utf-8", "replace")
                else:
                    nlen = struct.unpack_from("<H", k, 8)[0]
                    name = k[10 : 10 + nlen].rstrip(b"\x00").decode("utf-8", "replace")
            else:
                nlen = struct.unpack_from("<H", k, 8)[0]
                name = k[10 : 10 + nlen].rstrip(b"\x00").decode("utf-8", "replace")
            child_id, _date_added, flags = struct.unpack_from("<QQH", v, 0)
            res.append((name, child_id, flags & 0x0F))
        return res

    def lookup(self, path: str) -> Optional[Tuple[int, int]]:
        cur = APFS_ROOT_DIR_INO_NUM
        dtype = DT_DIR
        for part in [p for p in path.split("/") if p]:
            hit = None
            for name, cid, dt in self.dir_entries(cur):
                if name == part:
                    hit = (cid, dt)
                    break
            if hit is None:
                return None
            cur, dtype = hit
        return cur, dtype

    def inode(self, ino_id: int) -> _SimpleApfsInode:
        for rtype, _k, v in self._cat_scan_obj(ino_id):
            if rtype != APFS_TYPE_INODE:
                continue
            private_id = struct.unpack_from("<Q", v, 8)[0]
            uid, gid, mode = struct.unpack_from("<IIH", v, 72)
            size = 0
            if len(v) > INODE_VAL_HDR_SIZE + 4:
                xf_num, _xf_used = struct.unpack_from("<HH", v, INODE_VAL_HDR_SIZE)
                desc_off = INODE_VAL_HDR_SIZE + 4
                val_off = desc_off + xf_num * 4
                for idx in range(xf_num):
                    xtype, _xflags, xsize = struct.unpack_from("<BBH", v, desc_off + idx * 4)
                    if xtype == APFS_INO_EXT_TYPE_DSTREAM and xsize >= 8:
                        size = struct.unpack_from("<Q", v, val_off)[0]
                    val_off += round_up(xsize, 8)
            return _SimpleApfsInode(self, ino_id, private_id, uid, gid, mode, size)
        raise KeyError(f"Inode {ino_id} not found")

    def read_stream(self, obj_id: int, size: int) -> bytes:
        if size == 0:
            return b""
        extents: List[Tuple[int, int, int]] = []
        for rtype, k, v in self._cat_scan_obj(obj_id):
            if rtype != APFS_TYPE_FILE_EXTENT:
                continue
            logical = struct.unpack_from("<Q", k, 8)[0]
            len_and_flags, phys_bno, _crypto = struct.unpack_from("<QQQ", v, 0)
            length = len_and_flags & 0x00FFFFFFFFFFFFFF
            extents.append((logical, length, phys_bno))
        extents.sort(key=lambda e: e[0])
        out = bytearray(size)
        for logical, length, phys_bno in extents:
            if logical >= size:
                break
            copy_len = min(length, size - logical)
            if phys_bno != 0:
                chunk = os.pread(self.fd, copy_len, self.base + phys_bno * self.block_size)
                out[logical : logical + len(chunk)] = chunk
        return bytes(out)

    def xattr_bytes(self, ino_id: int, target_name: str) -> Optional[bytes]:
        for rtype, k, v in self._cat_scan_obj(ino_id):
            if rtype != APFS_TYPE_XATTR:
                continue
            nlen = struct.unpack_from("<H", k, 8)[0]
            name = k[10 : 10 + nlen].rstrip(b"\x00").decode("utf-8", "replace")
            if name != target_name:
                continue
            flags, xdata_len = struct.unpack_from("<HH", v, 0)
            if flags & APFS_XATTR_DATA_EMBEDDED:
                return v[4 : 4 + xdata_len]
            if flags & 0x0001:  # APFS_XATTR_DATA_STREAM
                xattr_oid, dstream_size = struct.unpack_from("<QQ", v, 4)
                return self.read_stream(xattr_oid, dstream_size)
        return None


def _read_template_file(v: _SimpleApfsVolume, ino_id: int, ino: _SimpleApfsInode, decode_lzvn, decode_lzfse) -> bytes:
    """Read full uncompressed file bytes from an APFS inode (handling decmpfs types 3/4/7/8/9/11/12)."""
    hdr = v.xattr_bytes(ino_id, DECMPFS_XATTR_NAME)
    if not hdr:
        return ino.contents()
    magic, ctype, uncomp = struct.unpack_from("<IIQ", hdr, 0)
    if magic != DECMPFS_MAGIC:
        return ino.contents()
    if uncomp == 0:
        return b""
    if ctype == 3:
        payload = hdr[16:]
        if payload and payload[0] == 0xFF:
            return payload[1 : 1 + uncomp]
        return zlib.decompress(payload)[:uncomp]
    if ctype == 4:
        rsrc = v.xattr_bytes(ino_id, RSRC_FORK_XATTR_NAME)
        if not rsrc:
            raise ValueError(f"inode {ino_id}: decmpfs type 4 missing ResourceFork")
        data_off = struct.unpack_from(">I", rsrc, 0)[0]
        tbl_off = data_off + 4  # skip 4-byte resource length prefix
        nblocks = struct.unpack_from("<I", rsrc, tbl_off)[0]
        out = bytearray()
        for i in range(nblocks):
            boff, bsize = struct.unpack_from("<II", rsrc, tbl_off + 4 + i * 8)
            chunk = rsrc[tbl_off + boff : tbl_off + boff + bsize]
            if chunk and chunk[0] == 0xFF:
                out.extend(chunk[1:])
            else:
                out.extend(zlib.decompress(chunk))
        return bytes(out[:uncomp])
    if ctype == 9:
        if len(hdr) == 17 + uncomp and hdr[16] == 0xCC:
            return hdr[17 : 17 + uncomp]
        return decode_lzvn(hdr[16:], uncomp)
    if ctype == 7:
        return decode_lzvn(hdr[16:], uncomp)
    if ctype == 8:
        rsrc = v.xattr_bytes(ino_id, RSRC_FORK_XATTR_NAME)
        if not rsrc:
            raise ValueError(f"inode {ino_id}: decmpfs type 8 missing ResourceFork")
        first_off = struct.unpack_from("<I", rsrc, 0)[0]
        nchunks = first_off // 4 - 1
        offs = struct.unpack_from(f"<{nchunks + 1}I", rsrc, 0)
        out = bytearray()
        rem = uncomp
        for i in range(nchunks):
            chunk = rsrc[offs[i] : offs[i + 1]]
            clen = min(65536, rem)
            out.extend(decode_lzvn(chunk, clen))
            rem -= clen
        if len(out) != uncomp:
            raise ValueError(f"inode {ino_id}: decmpfs type 8 decoded {len(out)} != {uncomp}")
        return bytes(out)
    if ctype == 11:
        return decode_lzfse(hdr[16:], uncomp)
    if ctype == 12:
        rsrc = v.xattr_bytes(ino_id, RSRC_FORK_XATTR_NAME)
        if not rsrc:
            raise ValueError(f"inode {ino_id}: decmpfs type 12 missing ResourceFork")
        return decode_lzfse(rsrc, uncomp)
    raise ValueError(f"inode {ino_id}: unsupported decmpfs compression type {ctype}")


def build_fs_tree_from_template(
    template_image: Path,
    template_offset: Optional[int],
    liblzfse_a: Path,
    zig_bin: Path,
    skip_setup: bool = True,
    user_spec: Optional[str] = None,
    auto_login: bool = False,
    timezone_name: Optional[str] = None,
    keyboard_types: Optional[List[str]] = None,
) -> Tuple[FsNode, FsNode, List[FsNode], int]:
    """Build macOS Data tree from /System/Library/Templates/Data inside an OS APFS or SHNGROOT image.

    Matches UniXNU/scripts/make-macos-data-seed.py:
      - Files under KEEP (private/, Users/, Library/Preferences/, Library/Keychains/) are copied as real
        uncompressed files preserving uid/gid/mode.
      - READONLY directories become single symlinks to /System/Library/Templates/Data/<rel>.
      - All other regular files become symlinks to /System/Library/Templates/Data/<rel>.
      - Symlinks and directories preserve targets, uid, gid, and mode.
    """
    decode_lzvn, decode_lzfse = _load_decmpfs_decoders(liblzfse_a, zig_bin)

    # Auto-detect SHNGROOT container (OS window at offset 0x100000) vs raw APFS image (offset 0)
    with open(template_image, "rb") as f:
        head = f.read(64)
    if template_offset is None:
        if head[:8] == b"SHNGROOT":
            template_offset = 1048576
        elif head[32:36] == b"NXSB":
            template_offset = 0
        else:
            raise ValueError(f"{template_image}: neither SHNGROOT nor NXSB; pass --template-offset explicitly")

    v = _SimpleApfsVolume(template_image, template_offset)
    try:
        tmpl_hit = v.lookup("/" + TEMPLATE_ROOT)
        if tmpl_hit is None:
            raise ValueError(f"/{TEMPLATE_ROOT} not found in {template_image} (vol={v.volname})")

        root = FsNode(ino=APFS_ROOT_DIR_INO_NUM, parent_ino=APFS_ROOT_DIR_PARENT, name="root", kind="dir", mode=0o755)
        priv = FsNode(ino=APFS_PRIV_DIR_INO_NUM, parent_ino=APFS_ROOT_DIR_PARENT, name="private-dir", kind="dir", mode=0o755)
        by_path: Dict[str, FsNode] = {"": root}
        all_nodes: List[FsNode] = [root, priv]
        next_ino = APFS_MIN_USER_INO_NUM

        def ensure_dir(rel: str, mode: int = 0o755, uid: int = 0, gid: int = 0) -> FsNode:
            nonlocal next_ino
            if rel in by_path:
                return by_path[rel]
            parent_rel, _, name = rel.rpartition("/")
            parent = ensure_dir(parent_rel)
            node = FsNode(ino=next_ino, parent_ino=parent.ino, name=name, kind="dir", mode=mode, uid=uid, gid=gid)
            next_ino += 1
            parent.children.append(node)
            by_path[rel] = node
            all_nodes.append(node)
            return node

        def add_node(parent: FsNode, rel: str, node: FsNode) -> FsNode:
            parent.children.append(node)
            by_path[rel] = node
            all_nodes.append(node)
            return node

        readonly_set = set(TEMPLATE_READONLY)

        def walk(ino_id: int, rel: str, parent_node: FsNode) -> None:
            nonlocal next_ino
            for name, child_id, _dtype in v.dir_entries(ino_id):
                if name in (".", ".."):
                    continue
                crel = f"{rel}/{name}" if rel else name
                ino = v.inode(child_id)
                kind = ino.mode & stat.S_IFMT(ino.mode)
                perm = ino.mode & 0o7777
                uid = ino.owner
                gid = ino.group

                if crel in readonly_set:
                    node = FsNode(
                        ino=next_ino, parent_ino=parent_node.ino, name=name,
                        kind="symlink", mode=0o755, uid=uid, gid=gid,
                        target="/" + TEMPLATE_ROOT + "/" + crel,
                    )
                    next_ino += 1
                    add_node(parent_node, crel, node)
                    continue

                if kind == stat.S_IFDIR:
                    dnode = FsNode(
                        ino=next_ino, parent_ino=parent_node.ino, name=name,
                        kind="dir", mode=perm, uid=uid, gid=gid,
                    )
                    next_ino += 1
                    add_node(parent_node, crel, dnode)
                    walk(child_id, crel, dnode)
                elif kind == stat.S_IFLNK:
                    raw_tgt = v.xattr_bytes(child_id, APFS_XATTR_NAME_SYMLINK)
                    if not raw_tgt:
                        raise ValueError(f"Symlink {crel} missing {APFS_XATTR_NAME_SYMLINK} xattr")
                    target = raw_tgt.rstrip(b"\x00").decode("utf-8")
                    snode = FsNode(
                        ino=next_ino, parent_ino=parent_node.ino, name=name,
                        kind="symlink", mode=perm or 0o777, uid=uid, gid=gid, target=target,
                    )
                    next_ino += 1
                    add_node(parent_node, crel, snode)
                elif kind == stat.S_IFREG:
                    if crel.startswith(TEMPLATE_KEEP):
                        data = _read_template_file(v, child_id, ino, decode_lzvn, decode_lzfse)
                        fnode = FsNode(
                            ino=next_ino, parent_ino=parent_node.ino, name=name,
                            kind="file", mode=perm, uid=uid, gid=gid, data=data,
                        )
                        next_ino += 1
                        add_node(parent_node, crel, fnode)
                    else:
                        snode = FsNode(
                            ino=next_ino, parent_ino=parent_node.ino, name=name,
                            kind="symlink", mode=0o755, uid=uid, gid=gid,
                            target="/" + TEMPLATE_ROOT + "/" + crel,
                        )
                        next_ino += 1
                        add_node(parent_node, crel, snode)

        walk(tmpl_hit[0], "", root)
    finally:
        v.close()

    # Ensure any fallback directories from MACOS_DATA_DIRS exist without clobbering template entries
    for rel, mode, uid, gid in MACOS_DATA_DIRS:
        ensure_dir(rel, mode=mode, uid=uid, gid=gid)

    if skip_setup:
        db_dir = ensure_dir("private/var/db")
        if "private/var/db/.AppleSetupDone" not in by_path:
            setup_done = FsNode(
                ino=next_ino, parent_ino=db_dir.ino, name=".AppleSetupDone", kind="file",
                mode=0o644, uid=0, gid=0, data=b"",
            )
            next_ino += 1
            db_dir.children.append(setup_done)
            by_path["private/var/db/.AppleSetupDone"] = setup_done
            all_nodes.append(setup_done)

        mp_dir = ensure_dir("Library/Managed Preferences")
        plist_rel = "Library/Managed Preferences/com.apple.SetupAssistant.managed.plist"
        if plist_rel not in by_path:
            plist_bytes = plistlib.dumps({"SkipSetupItems": SETUP_SKIP_ITEMS}, fmt=plistlib.FMT_XML)
            skip_plist = FsNode(
                ino=next_ino, parent_ino=mp_dir.ino, name="com.apple.SetupAssistant.managed.plist",
                kind="file", mode=0o644, uid=0, gid=0, data=plist_bytes,
            )
            next_ino += 1
            mp_dir.children.append(skip_plist)
            by_path[plist_rel] = skip_plist
            all_nodes.append(skip_plist)

    def _alloc_ino() -> int:
        nonlocal next_ino
        v_ino = next_ino
        next_ino += 1
        return v_ino

    _apply_user_and_autologin(by_path, all_nodes, _alloc_ino, ensure_dir, user_spec, auto_login)
    _apply_tz_and_keyboard(by_path, all_nodes, _alloc_ino, ensure_dir, timezone_name, keyboard_types)
    return root, priv, all_nodes, next_ino


def build_fs_tree_from_dbr(
    source_dbr: Path,
    packed_ramdisk_mod,
    work_dir: Path,
    skip_setup: bool = True,
    user_spec: Optional[str] = None,
    auto_login: bool = False,
    timezone_name: Optional[str] = None,
    keyboard_types: Optional[List[str]] = None,
) -> Tuple[FsNode, FsNode, List[FsNode], int]:
    """Clone an existing DBRDISK1 Data seed's APFS tree and apply user/auto-login overlays."""
    src_raw = work_dir / "source-dbr.raw"
    unpack_dbr_to_sparse(source_dbr, src_raw, packed_ramdisk_mod)
    try:
        root = FsNode(ino=APFS_ROOT_DIR_INO_NUM, parent_ino=APFS_ROOT_DIR_PARENT, name="root", kind="dir", mode=0o755)
        priv = FsNode(ino=APFS_PRIV_DIR_INO_NUM, parent_ino=APFS_ROOT_DIR_PARENT, name="private-dir", kind="dir", mode=0o755)
        by_path: Dict[str, FsNode] = {"": root}
        all_nodes: List[FsNode] = [root, priv]
        next_ino = APFS_MIN_USER_INO_NUM

        def ensure_dir(rel: str, mode: int = 0o755, uid: int = 0, gid: int = 0) -> FsNode:
            nonlocal next_ino
            if rel in by_path:
                return by_path[rel]
            parent_rel, _, name = rel.rpartition("/")
            parent = ensure_dir(parent_rel)
            node = FsNode(ino=next_ino, parent_ino=parent.ino, name=name, kind="dir", mode=mode, uid=uid, gid=gid)
            next_ino += 1
            parent.children.append(node)
            by_path[rel] = node
            all_nodes.append(node)
            return node

        def add_node(parent: FsNode, rel: str, node: FsNode) -> FsNode:
            parent.children.append(node)
            by_path[rel] = node
            all_nodes.append(node)
            return node

        v = _SimpleApfsVolume(src_raw, 0)
        try:
            def walk(ino_id: int, rel: str, parent_node: FsNode) -> None:
                nonlocal next_ino
                for name, child_id, _dtype in v.dir_entries(ino_id):
                    if name in (".", ".."):
                        continue
                    crel = f"{rel}/{name}" if rel else name
                    ino = v.inode(child_id)
                    kind = stat.S_IFMT(ino.mode)
                    perm = ino.mode & 0o7777
                    uid = ino.owner
                    gid = ino.group
                    if kind == stat.S_IFDIR:
                        dnode = FsNode(ino=next_ino, parent_ino=parent_node.ino, name=name, kind="dir", mode=perm, uid=uid, gid=gid)
                        next_ino += 1
                        add_node(parent_node, crel, dnode)
                        walk(child_id, crel, dnode)
                    elif kind == stat.S_IFLNK:
                        raw_tgt = v.xattr_bytes(child_id, APFS_XATTR_NAME_SYMLINK)
                        if not raw_tgt:
                            raise ValueError(f"Symlink {crel} missing {APFS_XATTR_NAME_SYMLINK} xattr")
                        target = raw_tgt.rstrip(b"\x00").decode("utf-8")
                        snode = FsNode(ino=next_ino, parent_ino=parent_node.ino, name=name, kind="symlink", mode=perm or 0o777, uid=uid, gid=gid, target=target)
                        next_ino += 1
                        add_node(parent_node, crel, snode)
                    elif kind == stat.S_IFREG:
                        data = ino.contents()
                        fnode = FsNode(ino=next_ino, parent_ino=parent_node.ino, name=name, kind="file", mode=perm, uid=uid, gid=gid, data=data)
                        next_ino += 1
                        add_node(parent_node, crel, fnode)

            walk(APFS_ROOT_DIR_INO_NUM, "", root)
        finally:
            v.close()
    finally:
        src_raw.unlink(missing_ok=True)

    for rel, mode, uid, gid in MACOS_DATA_DIRS:
        ensure_dir(rel, mode=mode, uid=uid, gid=gid)

    if skip_setup:
        db_dir = ensure_dir("private/var/db")
        if "private/var/db/.AppleSetupDone" not in by_path:
            setup_done = FsNode(ino=next_ino, parent_ino=db_dir.ino, name=".AppleSetupDone", kind="file", mode=0o644, uid=0, gid=0, data=b"")
            next_ino += 1
            db_dir.children.append(setup_done)
            by_path["private/var/db/.AppleSetupDone"] = setup_done
            all_nodes.append(setup_done)
        mp_dir = ensure_dir("Library/Managed Preferences")
        plist_rel = "Library/Managed Preferences/com.apple.SetupAssistant.managed.plist"
        if plist_rel not in by_path:
            plist_bytes = plistlib.dumps({"SkipSetupItems": SETUP_SKIP_ITEMS}, fmt=plistlib.FMT_XML)
            skip_plist = FsNode(ino=next_ino, parent_ino=mp_dir.ino, name="com.apple.SetupAssistant.managed.plist", kind="file", mode=0o644, uid=0, gid=0, data=plist_bytes)
            next_ino += 1
            mp_dir.children.append(skip_plist)
            by_path[plist_rel] = skip_plist
            all_nodes.append(skip_plist)

    def _alloc_ino() -> int:
        nonlocal next_ino
        v_ino = next_ino
        next_ino += 1
        return v_ino

    _apply_user_and_autologin(by_path, all_nodes, _alloc_ino, ensure_dir, user_spec, auto_login)
    _apply_tz_and_keyboard(by_path, all_nodes, _alloc_ino, ensure_dir, timezone_name, keyboard_types)
    return root, priv, all_nodes, next_ino


def make_key_hdr(obj_id: int, rec_type: int) -> bytes:
    return struct.pack("<Q", (rec_type << 60) | obj_id)


def make_drec_record(
    parent_ino: int, child: FsNode, ts_ns: int
) -> Tuple[Tuple[int, int, int, str], bytes, bytes]:
    name_bytes = child.name.encode("ascii") + b"\x00"
    h = apfs_dentry_hash_ascii(child.name, case_insensitive=True)
    key = make_key_hdr(parent_ino, APFS_TYPE_DIR_REC) + struct.pack("<I", h | len(name_bytes)) + name_bytes
    dtype = {"dir": DT_DIR, "file": DT_REG, "symlink": DT_LNK}[child.kind]
    val = struct.pack("<QQH", child.ino, ts_ns, dtype)
    sort_key = (parent_ino, APFS_TYPE_DIR_REC, h, child.name.lower())
    return sort_key, key, val


def make_inode_record(node: FsNode, ts_ns: int) -> Tuple[Tuple[int, int, int, str], bytes, bytes]:
    key = make_key_hdr(node.ino, APFS_TYPE_INODE)

    if node.kind == "dir":
        mode_full = stat.S_IFDIR | node.mode
        nchildren_or_nlink = len(node.children)
    elif node.kind == "symlink":
        mode_full = stat.S_IFLNK | node.mode
        nchildren_or_nlink = 1
    else:
        mode_full = stat.S_IFREG | node.mode
        nchildren_or_nlink = 1

    hdr = struct.pack(
        "<QQQQQQQIIIIIIHHQ",
        node.parent_ino,
        node.ino,  # private_id
        ts_ns, ts_ns, ts_ns, ts_ns,
        APFS_INODE_NO_RSRC_FORK,
        nchildren_or_nlink,
        APFS_PROTECTION_CLASS_DIR_NONE,
        0,  # write_generation_counter
        0,  # bsd_flags
        node.uid,
        node.gid,
        mode_full,
        0,  # pad1
        0,  # uncompressed_size
    )
    assert len(hdr) == INODE_VAL_HDR_SIZE

    name_bytes = node.name.encode("ascii") + b"\x00"
    xfields: List[Tuple[int, int, bytes]] = [
        (APFS_INO_EXT_TYPE_NAME, APFS_XF_DO_NOT_COPY, name_bytes),
    ]
    if node.kind == "file" and len(node.data) > 0:
        dstream_bytes = struct.pack(
            "<QQQQQ",
            len(node.data),
            node.blkcnt * BLOCK_SIZE,
            0,  # default_crypto_id MUST be 0 on APFS_FS_UNENCRYPTED (0x1) volumes (Apple fsck_apfs enforces this)
            len(node.data),
            0,
        )
        xfields.append((APFS_INO_EXT_TYPE_DSTREAM, APFS_XF_SYSTEM_FIELD, dstream_bytes))

    xf_headers = bytearray()
    xf_values = bytearray()
    for xtype, xflags, xdata in xfields:
        xf_headers += struct.pack("<BBH", xtype, xflags, len(xdata))
        xf_values += xdata
        pad = round_up(len(xdata), 8) - len(xdata)
        if pad:
            xf_values += bytes(pad)

    xf_blob = struct.pack("<HH", len(xfields), len(xf_values)) + bytes(xf_headers) + bytes(xf_values)
    val = hdr + xf_blob
    sort_key = (node.ino, APFS_TYPE_INODE, 0, "")
    return sort_key, key, val


def make_symlink_xattr_record(node: FsNode) -> Tuple[Tuple[int, int, int, str], bytes, bytes]:
    xname = APFS_XATTR_NAME_SYMLINK.encode("ascii") + b"\x00"
    key = make_key_hdr(node.ino, APFS_TYPE_XATTR) + struct.pack("<H", len(xname)) + xname
    target_bytes = node.target.encode("ascii") + b"\x00"
    flags = APFS_XATTR_DATA_EMBEDDED | APFS_XATTR_FILE_SYSTEM_OWNED
    val = struct.pack("<HH", flags, len(target_bytes)) + target_bytes
    sort_key = (node.ino, APFS_TYPE_XATTR, 0, APFS_XATTR_NAME_SYMLINK)
    return sort_key, key, val


def make_dstream_id_record(node: FsNode) -> Tuple[Tuple[int, int, int, str], bytes, bytes]:
    key = make_key_hdr(node.ino, APFS_TYPE_DSTREAM_ID)
    val = struct.pack("<I", 1)
    sort_key = (node.ino, APFS_TYPE_DSTREAM_ID, 0, "")
    return sort_key, key, val


def make_file_extent_record(node: FsNode) -> Tuple[Tuple[int, int, int, str], bytes, bytes]:
    key = make_key_hdr(node.ino, APFS_TYPE_FILE_EXTENT) + struct.pack("<Q", 0)
    val = struct.pack("<QQQ", node.blkcnt * BLOCK_SIZE, node.phys_bno, 0)
    sort_key = (node.ino, APFS_TYPE_FILE_EXTENT, 0, "")
    return sort_key, key, val


def make_phys_extent_record(node: FsNode) -> Tuple[Tuple[int, int, int, str], bytes, bytes]:
    key = make_key_hdr(node.phys_bno, APFS_TYPE_EXTENT)
    len_and_kind = (APFS_KIND_NEW << 60) | node.blkcnt
    val = struct.pack("<QQI", len_and_kind, node.ino, 1)
    sort_key = (node.phys_bno, APFS_TYPE_EXTENT, 0, "")
    return sort_key, key, val


def encode_var_btree_node(
    records: List[Tuple[bytes, bytes]],
    *,
    oid: int,
    xid: int,
    subtype: int,
    is_root: bool,
    is_leaf: bool,
    level: int,
    storage_flag: int,
    bt_flags: int = 0,
    total_keys: int = 0,
    total_nodes: int = 1,
    longest_key: int = 0,
    longest_val: int = 0,
) -> bytearray:
    """Serialize a variable-KV APFS B-Tree node block with Fletcher-64 checksum."""
    buf = bytearray(BLOCK_SIZE)
    n = len(records)
    toc_slots = max(16, round_up(n, 8))
    toc_len = toc_slots * 8  # sizeof(apfs_kvloc) == 8

    info_len = BTREE_INFO_SIZE if is_root else 0
    key_area_start = BTREE_NODE_HDR_SIZE + toc_len
    val_area_end = BLOCK_SIZE - info_len

    key_cursor = 0
    val_cursor_from_end = 0
    for idx, (k, v) in enumerate(records):
        val_cursor_from_end += len(v)
        k_abs = key_area_start + key_cursor
        v_abs = val_area_end - val_cursor_from_end
        if k_abs + len(k) > v_abs:
            raise ValueError("B-Tree node overflow")
        buf[k_abs:k_abs + len(k)] = k
        buf[v_abs:v_abs + len(v)] = v
        struct.pack_into("<HHHH", buf, BTREE_NODE_HDR_SIZE + idx * 8, key_cursor, len(k), val_cursor_from_end, len(v))
        key_cursor += len(k)

    free_len = (val_area_end - key_area_start) - key_cursor - val_cursor_from_end
    if free_len < 0:
        raise ValueError("B-Tree node free space underflow")

    btn_flags = (APFS_BTNODE_ROOT if is_root else 0) | (APFS_BTNODE_LEAF if is_leaf else 0)
    struct.pack_into(
        "<HHIHHHHHHHH",
        buf,
        32,
        btn_flags,
        level,
        n,
        0, toc_len,
        key_cursor, free_len,
        APFS_BTOFF_INVALID, 0,
        APFS_BTOFF_INVALID, 0,
    )

    if is_root:
        struct.pack_into(
            "<IIIIIIQQ",
            buf,
            BLOCK_SIZE - BTREE_INFO_SIZE,
            bt_flags,
            BLOCK_SIZE,
            0,  # bt_key_size (variable)
            0,  # bt_val_size (variable)
            longest_key,
            longest_val,
            total_keys,
            total_nodes,
        )

    obj_type = (APFS_OBJECT_TYPE_BTREE if is_root else APFS_OBJECT_TYPE_BTREE_NODE) | storage_flag
    set_obj_header(buf, oid=oid, xid=xid, obj_type=obj_type, subtype=subtype)
    return buf


def encode_omap_leaf_node(
    entries: List[Tuple[int, int, int]], *, bno: int, xid: int, is_root: bool
) -> bytearray:
    """Serialize a fixed-KV OMAP leaf node (root or non-root) mapping (oid, xid) -> (flags=0, size=4096, paddr)."""
    buf = bytearray(BLOCK_SIZE)
    n = len(entries)
    info_len = BTREE_INFO_SIZE if is_root else 0
    space = BLOCK_SIZE - BTREE_NODE_HDR_SIZE
    count = space // (16 + 16 + 4)  # key=16, val=16, kvoff=4 -> 112 (matches mkapfs min_table_size)
    toc_len = count * 4
    assert n <= count, f"OMAP leaf overflow: {n} > {count}"

    key_area_start = BTREE_NODE_HDR_SIZE + toc_len
    val_area_end = BLOCK_SIZE - info_len

    for idx, (oid, oxid, paddr) in enumerate(entries):
        k_off = idx * 16
        v_off = (idx + 1) * 16
        struct.pack_into("<QQ", buf, key_area_start + k_off, oid, oxid)
        struct.pack_into("<IIQ", buf, val_area_end - v_off, 0, BLOCK_SIZE, paddr)
        struct.pack_into("<HH", buf, BTREE_NODE_HDR_SIZE + idx * 4, k_off, v_off)

    key_len = n * 16
    val_len = n * 16
    free_len = (val_area_end - key_area_start) - key_len - val_len
    assert free_len >= 0

    btn_flags = (APFS_BTNODE_ROOT if is_root else 0) | APFS_BTNODE_LEAF | APFS_BTNODE_FIXED_KV_SIZE
    struct.pack_into(
        "<HHIHHHHHHHH",
        buf,
        32,
        btn_flags,
        0,
        n,
        0, toc_len,
        key_len, free_len,
        APFS_BTOFF_INVALID, 0,
        APFS_BTOFF_INVALID, 0,
    )
    if is_root:
        struct.pack_into(
            "<IIIIIIQQ",
            buf,
            BLOCK_SIZE - BTREE_INFO_SIZE,
            APFS_BTREE_PHYSICAL,
            BLOCK_SIZE,
            16,
            16,
            16,
            16,
            n,
            1,
        )
    obj_type = (APFS_OBJECT_TYPE_BTREE if is_root else APFS_OBJECT_TYPE_BTREE_NODE) | APFS_OBJ_PHYSICAL
    set_obj_header(buf, oid=bno, xid=xid, obj_type=obj_type, subtype=APFS_OBJECT_TYPE_OMAP)
    return buf


def encode_omap_index_root_node(
    children: List[Tuple[int, int, int]], *, bno: int, xid: int, total_keys: int, total_nodes: int
) -> bytearray:
    """Serialize a level-1 fixed-KV OMAP index root mapping (first_oid, first_xid) -> leaf_paddr (8B)."""
    buf = bytearray(BLOCK_SIZE)
    n = len(children)
    space = BLOCK_SIZE - BTREE_NODE_HDR_SIZE
    count = space // (16 + 8 + 4)  # key=16, val=8, kvoff=4 -> 144 (matches apfsck node_min_table_size)
    toc_len = count * 4
    assert n <= count, f"OMAP index root overflow: {n} > {count}"

    key_area_start = BTREE_NODE_HDR_SIZE + toc_len
    val_area_end = BLOCK_SIZE - BTREE_INFO_SIZE

    for idx, (oid, oxid, leaf_paddr) in enumerate(children):
        k_off = idx * 16
        v_off = (idx + 1) * 8
        struct.pack_into("<QQ", buf, key_area_start + k_off, oid, oxid)
        struct.pack_into("<Q", buf, val_area_end - v_off, leaf_paddr)
        struct.pack_into("<HH", buf, BTREE_NODE_HDR_SIZE + idx * 4, k_off, v_off)

    key_len = n * 16
    val_len = n * 8
    free_len = (val_area_end - key_area_start) - key_len - val_len
    assert free_len >= 0

    btn_flags = APFS_BTNODE_ROOT | APFS_BTNODE_FIXED_KV_SIZE
    struct.pack_into(
        "<HHIHHHHHHHH",
        buf,
        32,
        btn_flags,
        1,  # level
        n,
        0, toc_len,
        key_len, free_len,
        APFS_BTOFF_INVALID, 0,
        APFS_BTOFF_INVALID, 0,
    )
    struct.pack_into(
        "<IIIIIIQQ",
        buf,
        BLOCK_SIZE - BTREE_INFO_SIZE,
        APFS_BTREE_PHYSICAL,
        BLOCK_SIZE,
        16,
        16,
        16,
        16,
        total_keys,
        total_nodes,
    )
    set_obj_header(buf, oid=bno, xid=xid, obj_type=APFS_OBJECT_TYPE_BTREE | APFS_OBJ_PHYSICAL, subtype=APFS_OBJECT_TYPE_OMAP)
    return buf


def encode_omap_root_node(entries: List[Tuple[int, int, int]], *, bno: int, xid: int) -> bytearray:
    """Serialize a 1-level fixed-KV OMAP leaf root node (backwards-compatible wrapper)."""
    return encode_omap_leaf_node(sorted(entries, key=lambda e: (e[0], e[1])), bno=bno, xid=xid, is_root=True)


def split_records_into_leaves(records: List[Tuple[bytes, bytes]]) -> List[List[Tuple[bytes, bytes]]]:
    """Partition sorted variable-KV records across leaf blocks (leaving comfortable headroom per leaf)."""
    leaves: List[List[Tuple[bytes, bytes]]] = []
    cur: List[Tuple[bytes, bytes]] = []
    cur_k = 0
    cur_v = 0
    budget = BLOCK_SIZE - BTREE_NODE_HDR_SIZE - 128  # safe headroom inside non-root leaf

    for k, v in records:
        next_n = len(cur) + 1
        toc_len = max(16, round_up(next_n, 8)) * 8
        needed = toc_len + (cur_k + len(k)) + (cur_v + len(v))
        if cur and needed > budget:
            leaves.append(cur)
            cur = [(k, v)]
            cur_k = len(k)
            cur_v = len(v)
        else:
            cur.append((k, v))
            cur_k += len(k)
            cur_v += len(v)
    if cur:
        leaves.append(cur)
    return leaves


def read_block(fd: int, bno: int) -> bytearray:
    data = os.pread(fd, BLOCK_SIZE, bno * BLOCK_SIZE)
    if len(data) != BLOCK_SIZE:
        raise IOError(f"Short read at block {bno}")
    return bytearray(data)


def write_block(fd: int, bno: int, data: bytes | bytearray) -> None:
    assert len(data) == BLOCK_SIZE
    written = os.pwrite(fd, data, bno * BLOCK_SIZE)
    if written != BLOCK_SIZE:
        raise IOError(f"Short write at block {bno}")


def populate_apfs_image(
    raw_path: Path,
    skip_setup: bool = True,
    *,
    user_spec: Optional[str] = None,
    auto_login: bool = False,
    timezone_name: Optional[str] = None,
    keyboard_types: Optional[List[str]] = None,
    from_dbr: Optional[Path] = None,
    packed_ramdisk_mod=None,
    work_dir: Optional[Path] = None,
    template_from: Optional[Path] = None,
    template_offset: Optional[int] = None,
    liblzfse_a: Path = Path("/opt/unixnu-linux/lib/liblzfse.a"),
    zig_bin: Path = Path("/nonexistent/zig"),
) -> Dict[str, object]:
    """Populate a freshly `mkapfs`-formatted raw image with macOS Data directories/files/symlinks."""
    ts_ns = time.time_ns()
    fd = os.open(raw_path, os.O_RDWR)
    try:
        # 1. Read Container Superblock (block 0)
        nxsb = read_block(fd, 0)
        if nxsb[32:36] != APFS_NX_MAGIC:
            raise ValueError("Block 0 is not an APFS NXSB superblock")
        block_size = struct.unpack_from("<I", nxsb, 36)[0]
        assert block_size == BLOCK_SIZE
        xp_desc_base = struct.unpack_from("<Q", nxsb, 0x70)[0]
        spaceman_oid = struct.unpack_from("<Q", nxsb, 0x98)[0]
        main_omap_bno = struct.unpack_from("<Q", nxsb, 0xA0)[0]
        vol_oid = struct.unpack_from("<Q", nxsb, 0xB8)[0]
        nx_next_oid = struct.unpack_from("<Q", nxsb, 0x58)[0]

        # 2. Locate Spaceman from Checkpoint Map (xp_desc_base)
        cpm = read_block(fd, xp_desc_base)
        cpm_count = struct.unpack_from("<I", cpm, 36)[0]
        spaceman_bno = None
        spaceman_sz = None
        for i in range(cpm_count):
            off = 40 + i * 40
            cpm_type, _, cpm_size, _, _, cpm_oid, cpm_paddr = struct.unpack_from("<IIIIQQQ", cpm, off)
            if cpm_oid == spaceman_oid and (cpm_type & 0xFFFF) == APFS_OBJECT_TYPE_SPACEMAN:
                spaceman_bno = cpm_paddr
                spaceman_sz = cpm_size
                break
        if spaceman_bno is None or spaceman_sz is None:
            raise ValueError("Could not locate APFS Spaceman in checkpoint map")
        sm_blkcnt = spaceman_sz // BLOCK_SIZE
        sm_buf = bytearray(os.pread(fd, spaceman_sz, spaceman_bno * BLOCK_SIZE))

        # Spaceman main device fields (offset 0x30 in apfs_spaceman_phys)
        sm_blocks_per_chunk = struct.unpack_from("<I", sm_buf, 0x24)[0]
        main_dev_off = 0x30
        sm_main_free_count = struct.unpack_from("<Q", sm_buf, main_dev_off + 24)[0]
        sm_main_addr_off = struct.unpack_from("<I", sm_buf, main_dev_off + 32)[0]
        sm_main_cab_count = struct.unpack_from("<I", sm_buf, main_dev_off + 20)[0]
        assert sm_main_cab_count == 0, "Expected direct CIB addressing (<= ~600 GiB container)"
        cib0_bno = struct.unpack_from("<Q", sm_buf, sm_main_addr_off)[0]

        # Read CIB 0 -> chunk 0 and chunk 1 info (entries at offset 40, 32 bytes each)
        cib0 = read_block(fd, cib0_bno)
        c0_xid, c0_addr, c0_blkcnt, c0_free, c0_bmap_bno = struct.unpack_from("<QQIIQ", cib0, 40)
        assert c0_addr == 0 and c0_bmap_bno != 0
        bmap0 = read_block(fd, c0_bmap_bno)

        c1_xid, c1_addr, c1_blkcnt, c1_free, c1_bmap_bno = struct.unpack_from("<QQIIQ", cib0, 40 + 32)
        assert c1_addr == sm_blocks_per_chunk and c1_blkcnt == sm_blocks_per_chunk
        bmap1 = read_block(fd, c1_bmap_bno) if c1_bmap_bno else bytearray(BLOCK_SIZE)
        c1_used = 0
        c0_used = 0

        # Internal pool fields in apfs_spaceman_phys (for allocating chunk 1's bitmap block if needed)
        sm_ip_block_count = struct.unpack_from("<Q", sm_buf, 0x98)[0]
        sm_ip_bm_base = struct.unpack_from("<Q", sm_buf, 0xA8)[0]
        sm_ip_base = struct.unpack_from("<Q", sm_buf, 0xB0)[0]

        def ensure_c1_bmap() -> None:
            nonlocal c1_bmap_bno
            if c1_bmap_bno:
                return
            ip_bmap = read_block(fd, sm_ip_bm_base)
            for idx in range(min(sm_ip_block_count, BLOCK_SIZE * 8)):
                if not (ip_bmap[idx // 8] & (1 << (idx % 8))):
                    ip_bmap[idx // 8] |= 1 << (idx % 8)
                    write_block(fd, sm_ip_bm_base, ip_bmap)
                    c1_bmap_bno = sm_ip_base + idx
                    return
            raise RuntimeError("No free block in Spaceman internal pool for chunk 1 bitmap")

        # Helper to allocate contiguous free physical blocks inside chunk 0 or chunk 1
        allocated_phys: List[int] = []
        alloc_hint_c0 = 0
        alloc_hint_c1 = 0

        def _alloc_in_chunk(bmap: bytearray, base_addr: int, limit: int, hint: int, count: int) -> Tuple[int, int]:
            run_start = -1
            run_len = 0
            for idx in range(hint, limit):
                if not (bmap[idx // 8] & (1 << (idx % 8))):
                    if run_len == 0:
                        run_start = idx
                    run_len += 1
                    if run_len == count:
                        for b in range(run_start, run_start + count):
                            bmap[b // 8] |= 1 << (b % 8)
                            allocated_phys.append(base_addr + b)
                        return base_addr + run_start, run_start + count
                else:
                    run_len = 0
            return -1, hint

        def alloc_chunk0_blocks(count: int) -> int:
            nonlocal alloc_hint_c0, alloc_hint_c1, c0_used, c1_used
            assert count >= 1
            paddr, new_hint = _alloc_in_chunk(bmap0, 0, c0_blkcnt, alloc_hint_c0, count)
            if paddr >= 0:
                alloc_hint_c0 = new_hint
                c0_used += count
                return paddr
            # Overflow into chunk 1 (128 MiB completely free)
            ensure_c1_bmap()
            paddr, new_hint = _alloc_in_chunk(bmap1, c1_addr, c1_blkcnt, alloc_hint_c1, count)
            if paddr >= 0:
                alloc_hint_c1 = new_hint
                c1_used += count
                return paddr
            raise RuntimeError(f"Chunks 0..1 have no {count} contiguous free blocks left")

        def alloc_chunk0_block() -> int:
            return alloc_chunk0_blocks(1)

        # 3. Locate Volume Superblock (APSB) via Container OMAP
        main_omap = read_block(fd, main_omap_bno)
        main_omap_root_bno = struct.unpack_from("<Q", main_omap, 0x30)[0]
        main_omap_root = read_block(fd, main_omap_root_bno)
        toc_len = struct.unpack_from("<H", main_omap_root, 42)[0]
        k0_off, v0_off = struct.unpack_from("<HH", main_omap_root, BTREE_NODE_HDR_SIZE)
        ok_oid0 = struct.unpack_from("<Q", main_omap_root, BTREE_NODE_HDR_SIZE + toc_len + k0_off)[0]
        assert ok_oid0 == vol_oid
        vol_bno = struct.unpack_from("<Q", main_omap_root, BLOCK_SIZE - BTREE_INFO_SIZE - v0_off + 8)[0]

        vsb = read_block(fd, vol_bno)
        if vsb[32:36] != APFS_VOL_MAGIC:
            raise ValueError(f"Block {vol_bno} is not an APSB volume superblock")
        vol_omap_bno = struct.unpack_from("<Q", vsb, 0x80)[0]
        cat_root_oid = struct.unpack_from("<Q", vsb, 0x88)[0]
        extref_root_bno = struct.unpack_from("<Q", vsb, 0x90)[0]
        orig_fs_alloc = struct.unpack_from("<Q", vsb, 0x58)[0]

        # Locate Volume OMAP root and existing catalog root block
        vol_omap = read_block(fd, vol_omap_bno)
        vol_omap_root_bno = struct.unpack_from("<Q", vol_omap, 0x30)[0]
        vol_omap_root = read_block(fd, vol_omap_root_bno)
        vtoc_len = struct.unpack_from("<H", vol_omap_root, 42)[0]
        vk0_off, vv0_off = struct.unpack_from("<HH", vol_omap_root, BTREE_NODE_HDR_SIZE)
        vok_oid0 = struct.unpack_from("<Q", vol_omap_root, BTREE_NODE_HDR_SIZE + vtoc_len + vk0_off)[0]
        assert vok_oid0 == cat_root_oid
        cat_root_bno = struct.unpack_from("<Q", vol_omap_root, BLOCK_SIZE - BTREE_INFO_SIZE - vv0_off + 8)[0]

        # 4. Build in-memory macOS Data tree and allocate contiguous data blocks for non-empty files
        if from_dbr is not None:
            root_node, priv_node, all_nodes, next_ino = build_fs_tree_from_dbr(
                from_dbr, packed_ramdisk_mod, work_dir or raw_path.parent,
                skip_setup=skip_setup, user_spec=user_spec, auto_login=auto_login,
                timezone_name=timezone_name, keyboard_types=keyboard_types,
            )
        elif template_from is not None:
            root_node, priv_node, all_nodes, next_ino = build_fs_tree_from_template(
                template_from, template_offset, liblzfse_a, zig_bin,
                skip_setup=skip_setup, user_spec=user_spec, auto_login=auto_login,
                timezone_name=timezone_name, keyboard_types=keyboard_types,
            )
        else:
            root_node, priv_node, all_nodes, next_ino = build_fs_tree(
                skip_setup=skip_setup, user_spec=user_spec, auto_login=auto_login,
                timezone_name=timezone_name, keyboard_types=keyboard_types,
            )

        extref_records: List[Tuple[Tuple[int, int, int, str], bytes, bytes]] = []
        file_blocks_alloc = 0
        for node in all_nodes:
            if node.kind == "file" and len(node.data) > 0:
                blkcnt = round_up(len(node.data), BLOCK_SIZE) // BLOCK_SIZE
                paddr = alloc_chunk0_blocks(blkcnt)
                node.phys_bno = paddr
                node.blkcnt = blkcnt
                padded = bytearray(blkcnt * BLOCK_SIZE)
                padded[:len(node.data)] = node.data
                written = os.pwrite(fd, padded, paddr * BLOCK_SIZE)
                if written != len(padded):
                    raise IOError(f"Short pwrite for file {node.name} at block {paddr}")
                extref_records.append(make_phys_extent_record(node))
                file_blocks_alloc += blkcnt

        # 5. Assemble all sorted Catalog B-Tree records
        cat_items: List[Tuple[Tuple[int, int, int, str], bytes, bytes]] = []
        cat_items.append(make_drec_record(APFS_ROOT_DIR_PARENT, root_node, ts_ns))
        cat_items.append(make_drec_record(APFS_ROOT_DIR_PARENT, priv_node, ts_ns))

        num_dirs = 0
        num_files = 0
        num_symlinks = 0
        for node in all_nodes:
            cat_items.append(make_inode_record(node, ts_ns))
            if node.kind == "dir":
                if node.ino >= APFS_MIN_USER_INO_NUM:
                    num_dirs += 1
                for child in node.children:
                    cat_items.append(make_drec_record(node.ino, child, ts_ns))
            elif node.kind == "symlink":
                num_symlinks += 1
                cat_items.append(make_symlink_xattr_record(node))
            elif node.kind == "file":
                num_files += 1
                if len(node.data) > 0:
                    cat_items.append(make_dstream_id_record(node))
                    cat_items.append(make_file_extent_record(node))

        cat_items.sort(key=lambda item: item[0])
        cat_records = [(k, v) for _, k, v in cat_items]

        # Generic multi-level variable-KV B-Tree writer (supports 1, 2, 3+ levels for virtual or physical trees)
        next_virt_oid = max(1040, cat_root_oid + 16)

        def alloc_virt_oid() -> int:
            nonlocal next_virt_oid, nx_next_oid
            oid = next_virt_oid
            next_virt_oid += 1
            if oid >= nx_next_oid:
                nx_next_oid = oid + 16
            return oid

        def write_var_btree(
            records: List[Tuple[bytes, bytes]],
            *,
            root_oid: int,
            root_bno: int,
            subtype: int,
            is_virtual: bool,
            bt_flags: int,
            omap_out: Optional[List[Tuple[int, int, int]]] = None,
        ) -> Tuple[int, int, int]:
            storage_flag = APFS_OBJ_VIRTUAL if is_virtual else APFS_OBJ_PHYSICAL
            longest_key = max((len(k) for k, _ in records), default=0)
            longest_val = max((len(v) for _, v in records), default=0)
            if not records:
                blk = encode_var_btree_node(
                    [],
                    oid=root_oid, xid=MKFS_XID, subtype=subtype,
                    is_root=True, is_leaf=True, level=0,
                    storage_flag=storage_flag, bt_flags=bt_flags,
                    total_keys=0, total_nodes=1, longest_key=0, longest_val=0,
                )
                write_block(fd, root_bno, blk)
                return 0, 1, 0

            groups = split_records_into_leaves(records)
            if len(groups) == 1:
                blk = encode_var_btree_node(
                    groups[0],
                    oid=root_oid, xid=MKFS_XID, subtype=subtype,
                    is_root=True, is_leaf=True, level=0,
                    storage_flag=storage_flag, bt_flags=bt_flags,
                    total_keys=len(records), total_nodes=1,
                    longest_key=longest_key, longest_val=longest_val,
                )
                write_block(fd, root_bno, blk)
                return 0, 1, 0

            extra_blocks = 0
            total_nodes = 0
            level = 0
            cur_groups = groups
            while len(cur_groups) > 1:
                next_level_records: List[Tuple[bytes, bytes]] = []
                for grp in cur_groups:
                    paddr = alloc_chunk0_block()
                    extra_blocks += 1
                    total_nodes += 1
                    node_oid = alloc_virt_oid() if is_virtual else paddr
                    blk = encode_var_btree_node(
                        grp,
                        oid=node_oid, xid=MKFS_XID, subtype=subtype,
                        is_root=False, is_leaf=(level == 0), level=level,
                        storage_flag=storage_flag,
                    )
                    write_block(fd, paddr, blk)
                    if is_virtual and omap_out is not None:
                        omap_out.append((node_oid, MKFS_XID, paddr))
                    next_level_records.append((grp[0][0], struct.pack("<Q", node_oid)))
                level += 1
                cur_groups = split_records_into_leaves(next_level_records)

            # Final single group becomes the root node at `level`
            total_nodes += 1
            root_blk = encode_var_btree_node(
                cur_groups[0],
                oid=root_oid, xid=MKFS_XID, subtype=subtype,
                is_root=True, is_leaf=False, level=level,
                storage_flag=storage_flag, bt_flags=bt_flags,
                total_keys=len(records), total_nodes=total_nodes,
                longest_key=longest_key, longest_val=longest_val,
            )
            write_block(fd, root_bno, root_blk)
            return extra_blocks, len(groups), level

        # 6. Build Catalog B-Tree (1, 2, or 3+ levels) + Volume OMAP B-Tree (1 or 2 levels)
        omap_entries: List[Tuple[int, int, int]] = [(cat_root_oid, MKFS_XID, cat_root_bno)]
        extra_cat_blocks, cat_leaf_count, cat_depth = write_var_btree(
            cat_records,
            root_oid=cat_root_oid,
            root_bno=cat_root_bno,
            subtype=APFS_OBJECT_TYPE_FSTREE,
            is_virtual=True,
            bt_flags=APFS_BTREE_KV_NONALIGNED,
            omap_out=omap_entries,
        )

        omap_entries.sort(key=lambda e: (e[0], e[1]))
        extra_omap_blocks = 0
        if len(omap_entries) <= 111:
            vol_omap_root_new = encode_omap_leaf_node(omap_entries, bno=vol_omap_root_bno, xid=MKFS_XID, is_root=True)
            write_block(fd, vol_omap_root_bno, vol_omap_root_new)
        else:
            # 2-level physical OMAP B-Tree (up to 142 * 108 = 15,336 virtual nodes)
            leaf_cap = 108
            omap_index_children: List[Tuple[int, int, int]] = []
            for start in range(0, len(omap_entries), leaf_cap):
                chunk = omap_entries[start : start + leaf_cap]
                leaf_paddr = alloc_chunk0_block()
                extra_omap_blocks += 1
                leaf_blk = encode_omap_leaf_node(chunk, bno=leaf_paddr, xid=MKFS_XID, is_root=False)
                write_block(fd, leaf_paddr, leaf_blk)
                omap_index_children.append((chunk[0][0], chunk[0][1], leaf_paddr))
            root_blk = encode_omap_index_root_node(
                omap_index_children,
                bno=vol_omap_root_bno,
                xid=MKFS_XID,
                total_keys=len(omap_entries),
                total_nodes=1 + len(omap_index_children),
            )
            write_block(fd, vol_omap_root_bno, root_blk)

        # 7. Update ExtentRef B-Tree (1 or 2+ levels, physical)
        extref_records.sort(key=lambda item: item[0])
        ext_kv = [(k, v) for _, k, v in extref_records]
        extra_extref_blocks, _, _ = write_var_btree(
            ext_kv,
            root_oid=extref_root_bno,
            root_bno=extref_root_bno,
            subtype=APFS_OBJECT_TYPE_BLOCKREFTREE,
            is_virtual=False,
            bt_flags=APFS_BTREE_PHYSICAL | APFS_BTREE_KV_NONALIGNED,
        )

        # 8. Update Volume Superblock (APSB) counters & checksum
        total_extra = len(allocated_phys)
        assert total_extra == file_blocks_alloc + extra_cat_blocks + extra_omap_blocks + extra_extref_blocks
        struct.pack_into("<Q", vsb, 0x58, orig_fs_alloc + total_extra)  # apfs_fs_alloc_count
        struct.pack_into("<Q", vsb, 0xB0, next_ino)                     # apfs_next_obj_id
        struct.pack_into("<Q", vsb, 0xB8, num_files)                    # apfs_num_files
        struct.pack_into("<Q", vsb, 0xC0, num_dirs)                     # apfs_num_directories
        struct.pack_into("<Q", vsb, 0xC8, num_symlinks)                 # apfs_num_symlinks
        vsb[0:8] = fletcher64_bytes(bytes(vsb[8:]))
        write_block(fd, vol_bno, vsb)

        # 9. Update Chunk 0 (and Chunk 1 if used) allocation bitmaps, CIB 0 free counts, and Spaceman free count
        assert c0_used + c1_used == total_extra
        write_block(fd, c0_bmap_bno, bmap0)
        struct.pack_into("<I", cib0, 40 + 20, c0_free - c0_used)
        if c1_used > 0:
            write_block(fd, c1_bmap_bno, bmap1)
            struct.pack_into("<IIQ", cib0, 40 + 32 + 16, c1_blkcnt, c1_free - c1_used, c1_bmap_bno)
        cib0[0:8] = fletcher64_bytes(bytes(cib0[8:]))
        write_block(fd, cib0_bno, cib0)

        struct.pack_into("<Q", sm_buf, main_dev_off + 24, sm_main_free_count - total_extra)
        sm_buf[0:8] = fletcher64_bytes(bytes(sm_buf[8:]))
        written = os.pwrite(fd, sm_buf, spaceman_bno * BLOCK_SIZE)
        assert written == spaceman_sz

        # 10. If nx_next_oid grew, update both NXSB block 0 and checkpoint NXSB
        orig_nx_next_oid = struct.unpack_from("<Q", nxsb, 0x58)[0]
        if nx_next_oid != orig_nx_next_oid:
            struct.pack_into("<Q", nxsb, 0x58, nx_next_oid)
            nxsb[0:8] = fletcher64_bytes(bytes(nxsb[8:]))
            write_block(fd, 0, nxsb)
            write_block(fd, xp_desc_base + 1, nxsb)

        vol_uuid = str(uuid.UUID(bytes=bytes(vsb[240:256]))).upper()
        nx_uuid = str(uuid.UUID(bytes=bytes(nxsb[0x48:0x58]))).upper()
        return {
            "container_uuid": nx_uuid,
            "volume_uuid": vol_uuid,
            "directories": num_dirs,
            "files": num_files,
            "symlinks": num_symlinks,
            "catalog_records": len(cat_records),
            "catalog_leaves": cat_leaf_count,
            "catalog_depth": cat_depth,
            "omap_entries": len(omap_entries),
            "file_blocks": file_blocks_alloc,
            "allocated_extra_blocks": total_extra,
            "next_obj_id": next_ino,
        }
    finally:
        os.close(fd)


def unpack_dbr_to_sparse(dbr_path: Path, raw_out: Path, packed_ramdisk_mod) -> int:
    """Losslessly unpack a DBRDISK1 file into a sparse raw image for round-trip apfsck verification."""
    blob = dbr_path.read_bytes()
    logical, extents = packed_ramdisk_mod.regions(blob)
    fd = os.open(raw_out, os.O_CREAT | os.O_TRUNC | os.O_RDWR, 0o644)
    try:
        os.ftruncate(fd, logical)
        for offset, data in extents:
            written = os.pwrite(fd, bytes(data), offset)
            if written != len(data):
                raise IOError(f"Short pwrite at offset {offset}")
    finally:
        os.close(fd)
    return logical


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build an apfsck-verified Linux-native APFS macOS Data seed (data.dbr).")
    ap.add_argument("output", type=Path, help="Output path for packed DBRDISK1 seed (e.g. cache/macos-data-64g.dbr)")
    ap.add_argument("--gib", type=int, default=64, help="Logical APFS container size in GiB (default: 64)")
    ap.add_argument("--volume-uuid", type=uuid.UUID, default=None, help="APFS Data volume UUID (default: fresh UUID4)")
    ap.add_argument("--container-uuid", type=uuid.UUID, default=None, help="APFS container UUID (default: fresh UUID4)")
    ap.add_argument("--no-skip-setup", action="store_true", help="Omit .AppleSetupDone and SetupAssistant managed plist")
    ap.add_argument("--user", default=None, help="Seed local admin user (NAME:PASSWORD, uid 501)")
    ap.add_argument("--auto-login", action="store_true", help="Configure automatic login for --user (loginwindow.plist + kcpassword)")
    ap.add_argument("--timezone", default="Asia/Shanghai", help="Default localtime zoneinfo target (default: Asia/Shanghai; empty to keep template)")
    ap.add_argument("--keyboard-type", action="append", default=[], metavar="PRODUCT-VENDOR-COUNTRY=TYPE",
                    help="Seed com.apple.keyboardtype.plist entry (40 = ANSI); may repeat")
    ap.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output file")
    ap.add_argument("--apfsprogs-dir", type=Path, default=Path("cache/apfsprogs"),
                    help="Directory containing compiled mkapfs/mkapfs and apfsck/apfsck")
    ap.add_argument("--unixnu-dir", type=Path, default=Path("refs/UniXNU"),
                    help="Path to UniXNU checkout (for packed_ramdisk.py and runtime.py)")
    ap.add_argument("--sparse-tmp-dir", type=Path, default=Path("/tmp"),
                    help="Directory supporting sparse files for temporary raw APFS creation")
    ap.add_argument("--from-dbr", type=Path, default=None,
                    help="Clone existing DBRDISK1 Data seed tree and overlay --user/--auto-login")
    ap.add_argument("--template-from", type=Path, default=None,
                    help="macOS OS APFS image or SHNGROOT userdata-root.img containing /System/Library/Templates/Data")
    ap.add_argument("--template-offset", type=int, default=None,
                    help="Byte offset of OS APFS container inside --template-from (auto-detected for SHNGROOT/NXSB)")
    ap.add_argument("--liblzfse", type=Path, default=Path("/opt/unixnu-linux/lib/liblzfse.a"),
                    help="Path to liblzfse.a for LZVN/LZFSE decmpfs decompression")
    ap.add_argument("--zig", type=Path, default=Path("/nonexistent/zig"),
                    help="Optional zig binary for compiling tiny liblzfse_wrap.so (defaults to host cc)")
    args = ap.parse_args(argv)

    out_path = _guard_output_path(args.output)
    if out_path.exists() and not args.overwrite:
        print(f"ERROR: refusing to overwrite existing seed without --overwrite: {out_path}", file=sys.stderr)
        return 2
    if not 1 <= args.gib <= 512:
        print("ERROR: --gib must be in 1..512", file=sys.stderr)
        return 2

    mkapfs_bin = args.apfsprogs_dir / "mkapfs" / "mkapfs"
    apfsck_bin = args.apfsprogs_dir / "apfsck" / "apfsck"
    if not mkapfs_bin.is_file() or not apfsck_bin.is_file():
        print(f"ERROR: mkapfs/apfsck not found under {args.apfsprogs_dir}", file=sys.stderr)
        return 2

    sys.path.insert(0, str(args.unixnu_dir / "drivers" / "DarwinBoot" / "Test"))
    sys.path.insert(0, str(args.unixnu_dir / "scripts"))
    import packed_ramdisk  # type: ignore  # noqa: E402
    from unixnu import runtime as unixnu_runtime  # type: ignore  # noqa: E402

    vol_uuid = args.volume_uuid or uuid.uuid4()
    nx_uuid = args.container_uuid or uuid.uuid4()
    logical_bytes = args.gib * (1024 ** 3)
    args.sparse_tmp_dir.mkdir(parents=True, exist_ok=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="macos-data-seed-", dir=args.sparse_tmp_dir) as td:
        work = Path(td)
        raw_img = work / "data.raw"
        fd = os.open(raw_img, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o644)
        try:
            os.ftruncate(fd, logical_bytes)
        finally:
            os.close(fd)

        # Step 1: Format sparse APFS container via mkapfs
        subprocess.run(
            [str(mkapfs_bin), "-L", "Data", "-U", str(nx_uuid), "-u", str(vol_uuid), str(raw_img)],
            check=True,
        )

        # Step 2: Populate macOS Data directory hierarchy, symlinks, and skip-setup files
        pop_info = populate_apfs_image(
            raw_img,
            skip_setup=not args.no_skip_setup,
            user_spec=args.user,
            auto_login=args.auto_login,
            timezone_name=(args.timezone or None),
            keyboard_types=args.keyboard_type,
            from_dbr=args.from_dbr,
            packed_ramdisk_mod=packed_ramdisk,
            work_dir=work,
            template_from=args.template_from,
            template_offset=args.template_offset,
            liblzfse_a=args.liblzfse,
            zig_bin=args.zig,
        )

        # Step 3: Verify raw APFS image with apfsck
        ck1 = subprocess.run([str(apfsck_bin), str(raw_img)], capture_output=True, text=True)
        if ck1.returncode != 0 or ck1.stdout.strip() or ck1.stderr.strip():
            print(f"ERROR: apfsck failed on raw image (rc={ck1.returncode}):\n{ck1.stdout}\n{ck1.stderr}", file=sys.stderr)
            return 1

        # Step 4: Pack into DBRDISK1
        candidate = work / "data.dbr"
        pack_meta = packed_ramdisk.pack(raw_img, candidate)
        raw_img.unlink()  # free sparse temp immediately

        # Step 5: Verify runtime.py:seed_uuid() & lossless round-trip apfsck
        detected_uuid = unixnu_runtime.seed_uuid(args.unixnu_dir, candidate)
        if detected_uuid.upper() != str(vol_uuid).upper():
            print(f"ERROR: seed_uuid mismatch: expected {vol_uuid}, got {detected_uuid}", file=sys.stderr)
            return 1

        roundtrip_raw = work / "roundtrip.raw"
        rt_logical = unpack_dbr_to_sparse(candidate, roundtrip_raw, packed_ramdisk)
        assert rt_logical == logical_bytes
        ck2 = subprocess.run([str(apfsck_bin), str(roundtrip_raw)], capture_output=True, text=True)
        roundtrip_raw.unlink()
        if ck2.returncode != 0 or ck2.stdout.strip() or ck2.stderr.strip():
            print(f"ERROR: apfsck failed on round-trip unpacked image (rc={ck2.returncode}):\n{ck2.stdout}\n{ck2.stderr}", file=sys.stderr)
            return 1

        # Copy candidate to final output atomically (may cross filesystems ext4 -> Data)
        tmp_final = out_path.with_name(out_path.name + ".tmp")
        tmp_final.write_bytes(candidate.read_bytes())
        tmp_final.replace(out_path)

    result = {
        "output": str(out_path),
        "gib": args.gib,
        "logical_bytes": pack_meta["bytes"],
        "encoded_bytes": pack_meta["encoded_bytes"],
        "seed_sha256": pack_meta["sha256"],
        "encoded_sha256": pack_meta["encoded_sha256"],
        "apfsck_raw": "PASS",
        "apfsck_roundtrip": "PASS",
        "runtime_seed_uuid": detected_uuid,
        **pop_info,
    }
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
