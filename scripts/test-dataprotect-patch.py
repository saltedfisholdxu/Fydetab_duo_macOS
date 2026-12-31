#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for 43-fydetab-getattrlist-dataprotect.patch and 40-fydetab-session-events.patch."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

DEVICE = Path(__file__).resolve().parent.parent
PATCH_43 = DEVICE / "patches/xnu-12377/43-fydetab-getattrlist-dataprotect.patch"
PATCH_40 = DEVICE / "patches/xnu-12377/40-fydetab-session-events.patch"
SERIES = DEVICE / "patches/xnu-12377/series"

EXPECTED_LABELS = (
    "WindowServer", "loginwindow", "SecurityAgent", "usermanagerd",
    "Finder", "Dock", "iconservicesagent",
    "MenuBarAgent", "ControlCenter", "SystemUIServer", "WindowManager",
    "WallpaperAgent", "Mail", "VTDecoderXPCService", "Problem Reporter",
    "TextInputMenuAgent", "NotificationCenter",
    "Terminal", "login", "zsh", "bash", "Fydetab", "fydetab-wifi",
    "WallpaperAerialsExtension", "WallpaperImageExtension",
    "bluetoothd", "BlueTool", "configd",
    "chronod", "CalendarWidgetExtension", "WorldClockWidget",
    "Weather", "WeatherWidget", "PhotosReliveWidget", "calaccessd", "containermanagerd", "linkd",
)


def extract_added_function(patch_text: str, signature_prefix: str) -> str:
    """Extract an added C function definition verbatim from unified diff '+' lines."""
    added_lines = [
        line[1:]
        for line in patch_text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    joined = "\n".join(added_lines)
    start = joined.find(signature_prefix)
    if start < 0:
        sys.exit(f"FAIL: could not find {signature_prefix!r} in added lines")
    end = joined.find("\n}", start)
    if end < 0:
        sys.exit(f"FAIL: could not find closing brace for {signature_prefix!r}")
    return joined[start : end + 2]


def check_static_invariants() -> tuple[str, str]:
    series_lines = [
        line.strip()
        for line in SERIES.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    for req in ("40-fydetab-session-events.patch", "42-fydetab-addon-bluetool.patch",
                "43-fydetab-getattrlist-dataprotect.patch"):
        if req not in series_lines:
            sys.exit(f"FAIL: {req} missing from patches/xnu-12377/series")
    if series_lines.index("43-fydetab-getattrlist-dataprotect.patch") < series_lines.index("42-fydetab-addon-bluetool.patch"):
        sys.exit("FAIL: 43-fydetab-getattrlist-dataprotect.patch must appear after 42-fydetab-addon-bluetool.patch")

    p43 = PATCH_43.read_text(encoding="utf-8")
    touched = re.findall(r"^\+\+\+ b/(.+)$", p43, re.M)
    if touched != ["bsd/vfs/vfs_attrlist.c", "bsd/kern/kern_descrip.c"]:
        sys.exit(f"FAIL: unexpected files in 43-fydetab-getattrlist-dataprotect.patch: {touched!r}")
    for needle in (
        "fydetab_is_non_cprotect_apfs",
        "dead_mountp",
        "MNT_CPROTECT",
        "MNT_RDONLY",
        'strncmp(fsname, "apfs", MFSNAMELEN) == 0',
        "ATTR_CMN_DATA_PROTECT_FLAGS",
        "(vtype == VREG || vtype == VDIR)",
        "VATTR_RETURN(vap, va_dataprotect_class, 4 /* PROTECTION_CLASS_D */)",
        "VATTR_CLEAR_ACTIVE(&va, va_dataprotect_class)",
        "VATTR_CLEAR_ACTIVE(va, va_dataprotect_class)",
    ):
        if needle not in p43:
            sys.exit(f"FAIL: 43-fydetab-getattrlist-dataprotect.patch missing {needle!r}")

    p40 = PATCH_40.read_text(encoding="utf-8")
    m_labels = re.search(r"labels\[\]\s*=\s*\{(.*?)\};", p40, re.S)
    if not m_labels:
        sys.exit("FAIL: labels[] not found in 40-fydetab-session-events.patch")
    found_labels = tuple(re.findall(r'"([^"]+)"', m_labels.group(1)))
    if found_labels != EXPECTED_LABELS:
        sys.exit(f"FAIL: 40-fydetab-session-events.patch labels mismatch:\n  got={found_labels!r}\n  exp={EXPECTED_LABELS!r}")
    if len(set(found_labels)) != len(found_labels):
        sys.exit("FAIL: duplicate label in 40-fydetab-session-events.patch")
    for lbl in found_labels:
        if not lbl.isascii() or len(lbl) > 32:
            sys.exit(f"FAIL: label {lbl!r} must be ASCII and <= 32 chars (p_name limit)")

    helper_c = extract_added_function(p43, "static int\nfydetab_is_non_cprotect_apfs(")
    session_c = extract_added_function(p40, "const char *\nfydetab_session_name(")
    print(f"PASS: static invariants OK (43 touches {len(touched)} files, 40 tracks {len(found_labels)} labels)")
    return helper_c, session_c


def run_c_host_tests(helper_c: str, session_c: str) -> None:
    c_src = f"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define MFSNAMELEN 15
#define MFSTYPENAMELEN 16
#define MNT_RDONLY 0x00000001U
#define MNT_CPROTECT 0x00000080U

#define ATTR_CMN_ACCESSMASK 0x00020000U
#define ATTR_CMN_DATA_PROTECT_FLAGS 0x40000000U
#define ATTR_CMN_RETURNED_ATTRS 0x80000000U
#define FSOPT_PACK_INVAL_ATTRS 0x00000008ULL

#define VNODE_ATTR_va_mode (1ULL << 1)
#define VNODE_ATTR_va_dataprotect_class (1ULL << 31)
#define VATTR_BIT(a) VNODE_ATTR_##a
#define VATTR_INIT(v) do {{ memset((v), 0, sizeof(*(v))); }} while (0)
#define VATTR_SET_ACTIVE(v, a) ((v)->va_active |= VATTR_BIT(a))
#define VATTR_CLEAR_ACTIVE(v, a) ((v)->va_active &= ~VATTR_BIT(a))
#define VATTR_IS_ACTIVE(v, a) (((v)->va_active & VATTR_BIT(a)) != 0)
#define VATTR_SET_SUPPORTED(v, a) ((v)->va_supported |= VATTR_BIT(a))
#define VATTR_IS_SUPPORTED(v, a) (((v)->va_supported & VATTR_BIT(a)) != 0)
#define VATTR_ALL_SUPPORTED(v) (((v)->va_active & (v)->va_supported) == (v)->va_active)
#define VATTR_SET(v, a, x) do {{ (v)->a = (x); VATTR_SET_ACTIVE(v, a); }} while (0)
#define VATTR_RETURN(v, a, x) do {{ (v)->a = (x); VATTR_SET_SUPPORTED(v, a); }} while (0)

enum vtype {{ VNON, VREG, VDIR, VBLK, VCHR, VLNK, VSOCK, VFIFO }};

struct mount {{
    uint32_t flags;
    char vfc_name[MFSNAMELEN]; /* intentionally NOT guaranteed NUL-terminated at [15] */
}};
typedef struct mount *mount_t;

static struct mount dead_mount_obj = {{ 0, "deadfs" }};
static mount_t const dead_mountp = &dead_mount_obj;

struct vnode {{
    enum vtype v_type;
    mount_t v_mount;
}};
typedef struct vnode *vnode_t;

struct vnode_attr {{
    uint64_t va_active;
    uint64_t va_supported;
    uint32_t va_mode;
    uint32_t va_dataprotect_class;
}};

struct attrlist {{
    uint32_t commonattr;
}};

struct uthread {{
    mount_t uu_native_union_bulk;
}};
static struct uthread g_uthread = {{ NULL }};
static struct uthread *current_uthread(void) {{ return &g_uthread; }}

static uint32_t vfs_flags(mount_t mp) {{ return mp->flags; }}
static void vfs_name(mount_t mp, char *buffer) {{
    /* Mirror XNU kpi_vfs.c:446 strncpy(..., MFSNAMELEN) exact semantics. */
    memcpy(buffer, mp->vfc_name, MFSNAMELEN);
}}

#define bzero(p, n) memset((p), 0, (n))
#define XNU_TARGET_OS_OSX 1

/* Verbatim extracted from 43-fydetab-getattrlist-dataprotect.patch */
{helper_c}

struct proc {{
    char p_name[33];
}};
typedef struct proc *proc_t;

/* Verbatim extracted from 40-fydetab-session-events.patch */
{session_c}

/* Faithful model of patched getattrlist_internal + vfs_attr_pack_internal + attr_pack_common */
struct getattr_sim_fs {{
    int getattr_err;
    int mark_dp_supported;
    uint32_t dp_value;
    int getattr_calls;
}};

struct getattr_result {{
    int err;
    uint32_t actual_commonattr;
    uint32_t packed_dp;
    int packed_dp_written;
    uint32_t packed_mode;
}};

static int sim_vnode_getattr(vnode_t vp, struct vnode_attr *va, struct getattr_sim_fs *fs) {{
    (void)vp;
    fs->getattr_calls++;
    if (VATTR_IS_ACTIVE(va, va_dataprotect_class) && fs->getattr_err != 0) {{
        return fs->getattr_err;
    }}
    if (VATTR_IS_ACTIVE(va, va_mode)) {{
        VATTR_RETURN(va, va_mode, 0644U);
    }}
    if (VATTR_IS_ACTIVE(va, va_dataprotect_class) && fs->mark_dp_supported) {{
        VATTR_RETURN(va, va_dataprotect_class, fs->dp_value);
    }}
    return 0;
}}

static struct getattr_result run_getattrlist(
    mount_t mp, vnode_t vp, enum vtype vtype, uint32_t commonattr,
    uint64_t options, struct getattr_sim_fs *fs, int is_bulk) {{
    struct getattr_result res;
    memset(&res, 0, sizeof(res));

    struct attrlist al = {{ .commonattr = commonattr }};
    struct vnode_attr va;
    VATTR_INIT(&va);
    if (al.commonattr & ATTR_CMN_ACCESSMASK) {{
        VATTR_SET_ACTIVE(&va, va_mode);
    }}
    if (al.commonattr & ATTR_CMN_DATA_PROTECT_FLAGS) {{
        VATTR_SET_ACTIVE(&va, va_dataprotect_class);
    }}

    if (!is_bulk && va.va_active != 0) {{
        uint64_t saved_active = va.va_active;
        int error = sim_vnode_getattr(vp, &va, fs);
        if (error != 0) {{
            if ((error == EINVAL || error == ENOTSUP) &&
                VATTR_IS_ACTIVE(&va, va_dataprotect_class) &&
                (vtype == VREG || vtype == VDIR) &&
                fydetab_is_non_cprotect_apfs(vp->v_mount)) {{
                VATTR_CLEAR_ACTIVE(&va, va_dataprotect_class);
                error = (va.va_active != 0) ? sim_vnode_getattr(vp, &va, fs) : 0;
            }}
            if (error != 0) {{
                res.err = error;
                return res;
            }}
        }}
        va.va_active = saved_active;
    }} else if (is_bulk) {{
        if (VATTR_IS_ACTIVE(&va, va_mode)) {{
            VATTR_RETURN(&va, va_mode, 0644U);
        }}
        if (VATTR_IS_ACTIVE(&va, va_dataprotect_class) && fs->mark_dp_supported) {{
            VATTR_RETURN(&va, va_dataprotect_class, fs->dp_value);
        }}
    }}

    int return_valid = (al.commonattr & ATTR_CMN_RETURNED_ATTRS) ? 1 : 0;
    int pack_invalid = (options & FSOPT_PACK_INVAL_ATTRS) ? 1 : 0;
    uint32_t valid_common = pack_invalid ? al.commonattr : 0;

    /* Exact fallback block from 43-fydetab-getattrlist-dataprotect.patch */
    if ((al.commonattr & ATTR_CMN_DATA_PROTECT_FLAGS) &&
        (!VATTR_IS_SUPPORTED(&va, va_dataprotect_class) ||
        va.va_dataprotect_class == 0) &&
        (vtype == VREG || vtype == VDIR)) {{
        mount_t dp_mp = mp != NULL ? mp :
            (vp != NULL ? vp->v_mount : current_uthread()->uu_native_union_bulk);
        if (fydetab_is_non_cprotect_apfs(dp_mp)) {{
            VATTR_RETURN(&va, va_dataprotect_class, 4 /* PROTECTION_CLASS_D */);
        }}
    }}

    if (va.va_active && !VATTR_ALL_SUPPORTED(&va)) {{
        if (return_valid && pack_invalid) {{
            if (!VATTR_IS_SUPPORTED(&va, va_dataprotect_class)) {{
                valid_common &= ~ATTR_CMN_DATA_PROTECT_FLAGS;
            }}
            va.va_supported = va.va_active;
        }} else if (return_valid) {{
            if (!VATTR_IS_SUPPORTED(&va, va_dataprotect_class)) {{
                al.commonattr &= ~ATTR_CMN_DATA_PROTECT_FLAGS;
            }}
        }} else {{
            res.err = EINVAL;
            return res;
        }}
    }}

    if (al.commonattr & ATTR_CMN_ACCESSMASK) {{
        if (VATTR_IS_SUPPORTED(&va, va_mode)) {{
            res.packed_mode = va.va_mode;
            res.actual_commonattr |= ATTR_CMN_ACCESSMASK;
        }}
    }}
    if (al.commonattr & ATTR_CMN_DATA_PROTECT_FLAGS) {{
        if (VATTR_IS_SUPPORTED(&va, va_dataprotect_class)) {{
            res.packed_dp = va.va_dataprotect_class;
            res.packed_dp_written = 1;
            res.actual_commonattr |= ATTR_CMN_DATA_PROTECT_FLAGS;
        }} else if (!return_valid || pack_invalid) {{
            res.packed_dp = 0;
            res.packed_dp_written = 1;
        }}
    }}
    if (return_valid) {{
        res.actual_commonattr |= ATTR_CMN_RETURNED_ATTRS;
        if (pack_invalid) {{
            res.actual_commonattr &= valid_common;
        }}
    }}
    return res;
}}

/* Faithful model of patched setattrlist and F_SETPROTECTIONCLASS */
struct setattr_sim_fs {{
    int calls;
    uint64_t last_active;
    int dp_err;
    int ro_err;
}};

static int sim_vnode_setattr(vnode_t vp, struct vnode_attr *va, struct setattr_sim_fs *fs) {{
    fs->calls++;
    fs->last_active = va->va_active;
    if (vp->v_mount != NULL && (vfs_flags(vp->v_mount) & MNT_RDONLY)) {{
        return fs->ro_err ? fs->ro_err : EROFS;
    }}
    if (VATTR_IS_ACTIVE(va, va_dataprotect_class) && fs->dp_err != 0) {{
        return fs->dp_err;
    }}
    return 0;
}}

static int run_setattrlist(vnode_t vp, uint64_t active, uint32_t dp_class, struct setattr_sim_fs *fs) {{
    struct vnode_attr va;
    VATTR_INIT(&va);
    va.va_active = active;
    va.va_dataprotect_class = dp_class;
    va.va_mode = 0600U;
    int error = 0;

    if (va.va_active != 0ULL) {{
        if (VATTR_IS_ACTIVE(&va, va_dataprotect_class) &&
            fydetab_is_non_cprotect_apfs(vp->v_mount) &&
            !(vfs_flags(vp->v_mount) & MNT_RDONLY)) {{
            VATTR_CLEAR_ACTIVE(&va, va_dataprotect_class);
        }}
        error = (va.va_active != 0ULL) ? sim_vnode_setattr(vp, &va, fs) : 0;
        if ((error == EINVAL || error == ENOTSUP) &&
            VATTR_IS_ACTIVE(&va, va_dataprotect_class) &&
            vp->v_mount != NULL && !(vfs_flags(vp->v_mount) & MNT_CPROTECT)) {{
            VATTR_CLEAR_ACTIVE(&va, va_dataprotect_class);
            error = (va.va_active != 0ULL) ? sim_vnode_setattr(vp, &va, fs) : 0;
        }}
    }}
    return error;
}}

static int run_f_setprotectionclass(vnode_t vp, int auth_err, int macf_err, uint32_t dp_class,
                                    struct setattr_sim_fs *fs) {{
    if (auth_err != 0) {{
        return EBADF;
    }}
    if (macf_err != 0) {{
        return macf_err;
    }}
    struct vnode_attr va;
    VATTR_INIT(&va);
    VATTR_SET(&va, va_dataprotect_class, dp_class);
    int error = 0;

    if (vp->v_mount != NULL && vp->v_mount != dead_mountp &&
        !(vfs_flags(vp->v_mount) & (MNT_CPROTECT | MNT_RDONLY))) {{
        char fsname[MFSTYPENAMELEN];
        bzero(fsname, sizeof(fsname));
        vfs_name(vp->v_mount, fsname);
        if (strncmp(fsname, "apfs", MFSNAMELEN) == 0) {{
            error = 0;
        }} else {{
            error = sim_vnode_setattr(vp, &va, fs);
            if (error == EINVAL || error == ENOTSUP) {{
                error = 0;
            }}
        }}
    }} else {{
        error = sim_vnode_setattr(vp, &va, fs);
        if ((error == EINVAL || error == ENOTSUP) &&
            vp->v_mount != NULL &&
            !(vfs_flags(vp->v_mount) & MNT_CPROTECT)) {{
            error = 0;
        }}
    }}
    return error;
}}

int main(void) {{
    struct mount apfs_rw = {{ 0, "apfs" }};
    struct mount apfs_ro = {{ MNT_RDONLY, "apfs" }};
    struct mount apfs_cp = {{ MNT_CPROTECT, "apfs" }};
    struct mount devfs_m = {{ 0, "devfs" }};
    struct mount tmpfs_m = {{ 0, "tmpfs" }};
    struct mount apfs_15 = {{ 0, {{'a','p','f','s','x','x','x','x','x','x','x','x','x','x','x'}} }};

    /* 1. Helper boundary & non-NUL 15-byte vfc_name ASan check */
    assert(fydetab_is_non_cprotect_apfs(&apfs_rw) == 1);
    assert(fydetab_is_non_cprotect_apfs(&apfs_ro) == 1);
    assert(fydetab_is_non_cprotect_apfs(&apfs_cp) == 0);
    assert(fydetab_is_non_cprotect_apfs(&devfs_m) == 0);
    assert(fydetab_is_non_cprotect_apfs(&tmpfs_m) == 0);
    assert(fydetab_is_non_cprotect_apfs(&apfs_15) == 0);
    assert(fydetab_is_non_cprotect_apfs(NULL) == 0);
    assert(fydetab_is_non_cprotect_apfs(dead_mountp) == 0);

    struct vnode apfs_reg = {{ VREG, &apfs_rw }};
    struct vnode apfs_dir = {{ VDIR, &apfs_rw }};
    struct vnode apfs_lnk = {{ VLNK, &apfs_rw }};
    struct vnode apfs_ro_reg = {{ VREG, &apfs_ro }};
    struct vnode apfs_cp_reg = {{ VREG, &apfs_cp }};
    struct vnode apfs_cp_dir = {{ VDIR, &apfs_cp }};
    struct vnode dev_null = {{ VCHR, &devfs_m }};
    struct vnode tmp_reg = {{ VREG, &tmpfs_m }};

    /* 2. !MNT_CPROTECT APFS VREG/VDIR: unsupported across all 3 caller flag modes */
    for (int is_dir = 0; is_dir < 2; ++is_dir) {{
        vnode_t vp = is_dir ? &apfs_dir : &apfs_reg;
        struct getattr_sim_fs fs = {{ 0, 0, 0, 0 }};
        struct getattr_result r1 = run_getattrlist(vp->v_mount, vp, vp->v_type,
            ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs, 0);
        assert(r1.err == 0 && r1.packed_dp_written == 1 && r1.packed_dp == 4);

        struct getattr_result r2 = run_getattrlist(vp->v_mount, vp, vp->v_type,
            ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs, 0);
        assert(r2.err == 0 && r2.packed_dp == 4 &&
               (r2.actual_commonattr & ATTR_CMN_DATA_PROTECT_FLAGS));

        struct getattr_result r3 = run_getattrlist(vp->v_mount, vp, vp->v_type,
            ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_DATA_PROTECT_FLAGS, FSOPT_PACK_INVAL_ATTRS, &fs, 0);
        assert(r3.err == 0 && r3.packed_dp == 4 &&
               (r3.actual_commonattr & ATTR_CMN_DATA_PROTECT_FLAGS));
    }}

    /* 3. !MNT_CPROTECT APFS returning supported=1 with class 0 -> promoted to class D (4) */
    {{
        struct getattr_sim_fs fs = {{ 0, 1, 0, 0 }};
        struct getattr_result r = run_getattrlist(apfs_reg.v_mount, &apfs_reg, VREG,
            ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs, 0);
        assert(r.err == 0 && r.packed_dp == 4 && (r.actual_commonattr & ATTR_CMN_DATA_PROTECT_FLAGS));
    }}

    /* 4. !MNT_CPROTECT APFS returning EINVAL/ENOTSUP from vnode_getattr -> retries mode + returns 4 */
    {{
        struct getattr_sim_fs fs = {{ ENOTSUP, 0, 0, 0 }};
        struct getattr_result r = run_getattrlist(apfs_reg.v_mount, &apfs_reg, VREG,
            ATTR_CMN_ACCESSMASK | ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs, 0);
        assert(r.err == 0 && fs.getattr_calls == 2 && r.packed_mode == 0644U && r.packed_dp == 4);

        struct getattr_sim_fs fs_only = {{ EINVAL, 0, 0, 0 }};
        struct getattr_result r_only = run_getattrlist(apfs_reg.v_mount, &apfs_reg, VREG,
            ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs_only, 0);
        assert(r_only.err == 0 && fs_only.getattr_calls == 1 && r_only.packed_dp == 4);
    }}

    /* 5. getattrlistbulk (vp==NULL, mp==NULL, uu_native_union_bulk=&apfs_rw) */
    {{
        g_uthread.uu_native_union_bulk = &apfs_rw;
        struct getattr_sim_fs fs = {{ 0, 0, 0, 0 }};
        struct getattr_result r = run_getattrlist(NULL, NULL, VREG,
            ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs, 1);
        assert(r.err == 0 && r.packed_dp == 4 && (r.actual_commonattr & ATTR_CMN_DATA_PROTECT_FLAGS));
        struct getattr_result r_lnk = run_getattrlist(NULL, NULL, VLNK,
            ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs, 1);
        assert(r_lnk.err == 0 && !(r_lnk.actual_commonattr & ATTR_CMN_DATA_PROTECT_FLAGS));
        g_uthread.uu_native_union_bulk = NULL;
    }}

    /* 6. owner-dataprotect=1 (supported non-zero class on !MNT_CPROTECT APFS) MUST WIN */
    {{
        struct getattr_sim_fs fs = {{ 0, 1, 2, 0 }};
        struct getattr_result r = run_getattrlist(apfs_reg.v_mount, &apfs_reg, VREG,
            ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs, 0);
        assert(r.err == 0 && r.packed_dp == 2 && (r.actual_commonattr & ATTR_CMN_DATA_PROTECT_FLAGS));
    }}

    /* 7. Real MNT_CPROTECT APFS volume: zero behavior change */
    {{
        struct getattr_sim_fs fs_c = {{ 0, 1, 3, 0 }};
        struct getattr_result rc = run_getattrlist(apfs_cp_reg.v_mount, &apfs_cp_reg, VREG,
            ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs_c, 0);
        assert(rc.err == 0 && rc.packed_dp == 3);

        struct getattr_sim_fs fs_dir0 = {{ 0, 1, 0, 0 }};
        struct getattr_result rd = run_getattrlist(apfs_cp_dir.v_mount, &apfs_cp_dir, VDIR,
            ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs_dir0, 0);
        assert(rd.err == 0 && rd.packed_dp == 0);

        struct getattr_sim_fs fs_unsup = {{ 0, 0, 0, 0 }};
        struct getattr_result ru = run_getattrlist(apfs_cp_reg.v_mount, &apfs_cp_reg, VREG,
            ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs_unsup, 0);
        assert(ru.err == EINVAL);
    }}

    /* 8. /dev/null (VCHR devfs), tmpfs VREG, APFS VLNK: NEVER forge class D */
    {{
        vnode_t non_targets[3] = {{ &dev_null, &tmp_reg, &apfs_lnk }};
        for (int i = 0; i < 3; ++i) {{
            struct getattr_sim_fs fs = {{ 0, 0, 0, 0 }};
            struct getattr_result r1 = run_getattrlist(non_targets[i]->v_mount, non_targets[i],
                non_targets[i]->v_type, ATTR_CMN_DATA_PROTECT_FLAGS, 0, &fs, 0);
            assert(r1.err == EINVAL);

            struct getattr_result r2 = run_getattrlist(non_targets[i]->v_mount, non_targets[i],
                non_targets[i]->v_type, ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_DATA_PROTECT_FLAGS,
                0, &fs, 0);
            assert(r2.err == 0 && !(r2.actual_commonattr & ATTR_CMN_DATA_PROTECT_FLAGS));

            struct getattr_result r3 = run_getattrlist(non_targets[i]->v_mount, non_targets[i],
                non_targets[i]->v_type, ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_DATA_PROTECT_FLAGS,
                FSOPT_PACK_INVAL_ATTRS, &fs, 0);
            assert(r3.err == 0 && r3.packed_dp == 0 &&
                   !(r3.actual_commonattr & ATTR_CMN_DATA_PROTECT_FLAGS));
        }}
    }}

    /* 9. Read-only !MNT_CPROTECT APFS: getattrlist still returns 4; writes still hit EROFS */
    {{
        struct getattr_sim_fs gfs = {{ 0, 0, 0, 0 }};
        struct getattr_result r = run_getattrlist(apfs_ro_reg.v_mount, &apfs_ro_reg, VREG,
            ATTR_CMN_DATA_PROTECT_FLAGS, 0, &gfs, 0);
        assert(r.err == 0 && r.packed_dp == 4);

        struct setattr_sim_fs sfs = {{ 0, 0, EINVAL, EROFS }};
        assert(run_setattrlist(&apfs_ro_reg, VATTR_BIT(va_dataprotect_class), 2, &sfs) == EROFS);
        assert(sfs.calls == 1);

        struct setattr_sim_fs ffs = {{ 0, 0, EINVAL, EROFS }};
        assert(run_f_setprotectionclass(&apfs_ro_reg, 0, 0, 2, &ffs) == EROFS);
        assert(ffs.calls == 1);
    }}

    /* 10. setattrlist on !MNT_CPROTECT APFS: zero APFS spam & preserves other attributes */
    {{
        struct setattr_sim_fs sfs1 = {{ 0, 0, EINVAL, 0 }};
        assert(run_setattrlist(&apfs_reg, VATTR_BIT(va_dataprotect_class), 2, &sfs1) == 0);
        assert(sfs1.calls == 0);

        struct setattr_sim_fs sfs2 = {{ 0, 0, EINVAL, 0 }};
        assert(run_setattrlist(&apfs_reg, VATTR_BIT(va_dataprotect_class) | VATTR_BIT(va_mode), 2, &sfs2) == 0);
        assert(sfs2.calls == 1 && sfs2.last_active == VATTR_BIT(va_mode));

        /* MNT_CPROTECT passes va_dataprotect_class through untouched */
        struct setattr_sim_fs sfs_cp = {{ 0, 0, EINVAL, 0 }};
        assert(run_setattrlist(&apfs_cp_reg, VATTR_BIT(va_dataprotect_class), 2, &sfs_cp) == EINVAL);
        assert(sfs_cp.calls == 1 && sfs_cp.last_active == VATTR_BIT(va_dataprotect_class));

        /* Non-APFS !MNT_CPROTECT still retries after ENOTSUP */
        struct setattr_sim_fs sfs_tmp = {{ 0, 0, ENOTSUP, 0 }};
        assert(run_setattrlist(&tmp_reg, VATTR_BIT(va_dataprotect_class) | VATTR_BIT(va_mode), 2, &sfs_tmp) == 0);
        assert(sfs_tmp.calls == 2 && sfs_tmp.last_active == VATTR_BIT(va_mode));
    }}

    /* 11. F_SETPROTECTIONCLASS: auth/MACF kept, writable !MNT_CPROTECT APFS avoids VNOP_SETATTR */
    {{
        struct setattr_sim_fs ffs1 = {{ 0, 0, EINVAL, 0 }};
        assert(run_f_setprotectionclass(&apfs_reg, 0, 0, 2, &ffs1) == 0);
        assert(ffs1.calls == 0);

        struct setattr_sim_fs ffs_auth = {{ 0, 0, EINVAL, 0 }};
        assert(run_f_setprotectionclass(&apfs_reg, 1, 0, 2, &ffs_auth) == EBADF);
        assert(ffs_auth.calls == 0);

        struct setattr_sim_fs ffs_macf = {{ 0, 0, EINVAL, 0 }};
        assert(run_f_setprotectionclass(&apfs_reg, 0, EPERM, 2, &ffs_macf) == EPERM);
        assert(ffs_macf.calls == 0);

        struct setattr_sim_fs ffs_cp = {{ 0, 0, EINVAL, 0 }};
        assert(run_f_setprotectionclass(&apfs_cp_reg, 0, 0, 2, &ffs_cp) == EINVAL);
        assert(ffs_cp.calls == 1);

        struct setattr_sim_fs ffs_tmp = {{ 0, 0, ENOTSUP, 0 }};
        assert(run_f_setprotectionclass(&tmp_reg, 0, 0, 2, &ffs_tmp) == 0);
        assert(ffs_tmp.calls == 1);
    }}

    /* 12. Extracted fydetab_session_name() from 40-fydetab-session-events.patch */
    {{
        static const char *const expected[] = {{
            "WindowServer", "loginwindow", "SecurityAgent", "usermanagerd",
            "Finder", "Dock", "iconservicesagent",
            "MenuBarAgent", "ControlCenter", "SystemUIServer", "WindowManager",
            "WallpaperAgent", "Mail", "VTDecoderXPCService", "Problem Reporter",
            "TextInputMenuAgent", "NotificationCenter",
            "Terminal", "login", "zsh", "bash", "Fydetab", "fydetab-wifi",
            "WallpaperAerialsExtension", "WallpaperImageExtension",
            "bluetoothd", "BlueTool", "configd",
            "chronod", "CalendarWidgetExtension", "WorldClockWidget",
            "Weather", "WeatherWidget", "PhotosReliveWidget", "calaccessd", "containermanagerd", "linkd",
        }};
        struct proc p;
        for (unsigned i = 0; i < sizeof(expected) / sizeof(expected[0]); ++i) {{
            memset(&p, 'Z', sizeof(p));
            snprintf(p.p_name, sizeof(p.p_name), "%s", expected[i]);
            const char *got = fydetab_session_name(&p);
            assert(got != NULL && strcmp(got, expected[i]) == 0);
        }}
        static const char *const rejected[] = {{
            "", "chrono", "chronod2", "CalendarWidget", "CalendarWidgetExtension2",
            "WorldClockWidgetX", "WeatherHelper", "WeatherWidgets", "PhotosReliveWidget2", "PhotosRelive", "calaccess", "containermanager", "linkd1",
            "12345678901234567890123456789012",
        }};
        for (unsigned i = 0; i < sizeof(rejected) / sizeof(rejected[0]); ++i) {{
            memset(&p, 0, sizeof(p));
            snprintf(p.p_name, sizeof(p.p_name), "%s", rejected[i]);
            assert(fydetab_session_name(&p) == NULL);
        }}
    }}

    puts("PASS: 43-fydetab-getattrlist-dataprotect + 40-fydetab-session-events host C tests (ASan+UBSan)");
    return 0;
}}
"""
    with tempfile.TemporaryDirectory(prefix="fydetab-dp-test.") as td:
        src = Path(td) / "test_dp.c"
        exe = Path(td) / "test_dp"
        src.write_text(c_src, encoding="utf-8")
        subprocess.run(
            [
                "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                str(src), "-o", str(exe),
            ],
            check=True,
        )
        subprocess.run([str(exe)], check=True)


def main() -> None:
    helper_c, session_c = check_static_invariants()
    run_c_host_tests(helper_c, session_c)


if __name__ == "__main__":
    main()
