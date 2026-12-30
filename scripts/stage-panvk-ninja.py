"""Make a private Ninja manifest for the macOS driver. Keep shared Mesa sources unchanged."""
from pathlib import Path
import re
import sys


def overlay(manifest: str, build: Path, source: Path) -> str:
    pattern = (r'^(build src/panfrost/vulkan/libpanvk_v(\d+)\.a\.p/csf_panvk_vX_cmd_buffer\.c\.o: c_COMPILER )'
               r'([^ \n]+/csf/panvk_vX_cmd_buffer\.c)( [^\n]*\n(?: DEPFILE[^\n]*\n)* ARGS = )')
    versions = set()

    def edit(match):
        relative = Path(match[3])
        if (build / relative).resolve(strict=True) != source or match[2] in versions:
            raise ValueError("unexpected or duplicate PanVK CSF source")
        versions.add(match[2])
        return match[1] + "fydetab-csf/panvk_vX_cmd_buffer.c" + match[4] + f"-iquote{relative.parent} "

    result = re.sub(pattern, edit, manifest, flags=re.MULTILINE)
    if "10" not in versions or result.count("csf_panvk_vX_cmd_buffer.c.o: c_COMPILER ") != len(versions):
        raise ValueError("cannot identify all CSF compilation units including v10")
    print("Private macOS PanVK CSF units", sorted(versions))
    return result


if __name__ == "__main__":
    base = Path(sys.argv[1]).resolve(strict=True)
    src = Path(sys.argv[2]).resolve(strict=True)
    if base.is_relative_to(src.parents[4]):
        raise ValueError("in-tree builds are not supported")
    private = base / "fydetab-csf/panvk_vX_cmd_buffer.c"
    if not private.is_file() or private.samefile(src):
        raise ValueError("missing private CSF source")
    (base / "fydetab.ninja").write_text(overlay((base / "build.ninja").read_text(), base, src))
