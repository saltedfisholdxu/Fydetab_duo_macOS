"""Generate a macOS-only private PanVK CSF source with bounded compositor and icon TLS lifetime."""
import argparse
import os
from pathlib import Path
import tempfile


HEAD = '#include "drm-uapi/panthor_drm.h"'
HEADERS = """#include <TargetConditionals.h>
#include <stdlib.h>
#include <string.h>

#if !TARGET_OS_OSX
#error "This private PanVK source is only for the macOS build"
#endif

"""
ALLOC = "   if (cmdbuf->state.tls.info.tls.size) {"
GUARDED = """   /* CmdExecuteCommands propagates a secondary's TLS size even when
    * the primary has no descriptor to consume its own allocation.
    * Skip the redundant 38 MiB primary TLS BO when big BO caching is off. */
   const bool unused_primary_tls =
      !cmdbuf->tls_pool.big_bo_pool &&
      cmdbuf->vk.level == VK_COMMAND_BUFFER_LEVEL_PRIMARY &&
      !cmdbuf->state.tls.desc.cpu && !cmdbuf->state.tls.desc.gpu;
   if (cmdbuf->state.tls.info.tls.size && !unused_primary_tls) {"""
INHERIT = """primary->state.tls.info.tls.size =
         MAX2(primary->state.tls.info.tls.size,
              secondary->state.tls.info.tls.size);"""
ORIGINAL = """   panvk_pool_init(&cmdbuf->tls_pool, device, &pool->tls_bo_pool, &pool->tls_big_bo_pool,
                   &tls_pool_props);"""
PATCHED = """   /* Oversized TLS allocations (> 64 KiB slabs, e.g. 38 MiB on G610) live
    * until the command buffer is reset or destroyed. Do not retain them in
    * per-command-pool caches for any macOS Metal client unless opted out via
    * FYDETAB_TLS_KEEP_BIG=1. Keep 64 KiB TLS slabs and CS/desc pools intact. */
   const char *const fydetab_tls_keep = getenv("FYDETAB_TLS_KEEP_BIG");
   const bool fydetab_drop_big_tls =
      !fydetab_tls_keep || strcmp(fydetab_tls_keep, "1") != 0;
   panvk_pool_init(&cmdbuf->tls_pool, device, &pool->tls_bo_pool,
                   fydetab_drop_big_tls ? NULL : &pool->tls_big_bo_pool,
                   &tls_pool_props);"""


def stage(source: str) -> str:
    for anchor in (HEAD, ORIGINAL, ALLOC, INHERIT, "emit_tls(cmdbuf);",
                   "panvk_cmd_alloc_dev_mem(cmdbuf, tls, size, 4096).gpu;",
                   "GENX(pan_emit_tls)(&cmdbuf->state.tls.info, cmdbuf->state.tls.desc.cpu);",
                   "panvk_pool_reset(&cmdbuf->tls_pool);",
                   "panvk_pool_cleanup(&cmdbuf->tls_pool);"):
        if source.count(anchor) != 1:
            raise ValueError(f"unexpected PanVK CSF source near {anchor!r}")
    tls = source[source.index("struct panvk_pool_properties tls_pool_props = {"):source.index(ORIGINAL)]
    if ".owns_bos = true," not in tls or ".slab_size = 64 * 1024," not in tls:
        raise ValueError("unexpected TLS pool ownership or size")
    emit = source[source.index("emit_tls(struct panvk_cmd_buffer *cmdbuf)"):source.index("emit_tls(cmdbuf);")]
    if ALLOC not in emit or source.count("state.tls.info.tls.ptr") != 1:
        raise ValueError("unexpected TLS allocation or consumer")
    return (source.replace(HEAD, HEADERS + HEAD).replace(ORIGINAL, PATCHED)
            .replace(ALLOC, GUARDED))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    src = args.source.resolve(strict=True)
    dst = args.output
    if src.parts[-5:] != ("src", "panfrost", "vulkan", "csf", "panvk_vX_cmd_buffer.c"):
        parser.error("expected Mesa src/panfrost/vulkan/csf/panvk_vX_cmd_buffer.c")
    if (dst.is_symlink() or dst.resolve().is_relative_to(src.parents[4]) or
            (dst.exists() and src.samefile(dst))):
        parser.error("the destination must be a private copy outside the Mesa checkout")
    result = stage(src.read_text(encoding="utf-8"))
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=dst.parent, delete=False, encoding="utf-8") as out:
        out.write(result)
    try:
        os.replace(out.name, dst)
    finally:
        Path(out.name).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
