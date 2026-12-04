"""Multi-source local ROM migration."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .context import Ctx
from .fsops import is_junk
from .oslayout import AMBIGUOUS_EXTENSIONS, PLATFORMS, platform_extensions, resolve_platform_name

IMG_EXTS = ("png",)


@dataclass
class RomReport:
    counts: dict[str, int] = field(default_factory=lambda: {"copied": 0, "overwritten": 0, "skipped": 0})
    unmatched: list[Path] = field(default_factory=list)
    missing_dirs: set[str] = field(default_factory=set)   # platforms with no destination folder (GarlicOS 2)
    per_platform: dict[str, int] = field(default_factory=dict)


def _ext_index(ctx: Ctx) -> dict[str, str]:
    """Extension -> platform for unambiguous extensions."""
    idx: dict[str, str] = {}
    for code in PLATFORMS:
        for e in platform_extensions(code, ctx.profile.roms.extensions):
            if e not in AMBIGUOUS_EXTENSIONS and e != "sh" and e != "zip":
                idx.setdefault(e, code)
    return idx


def classify(ctx: Ctx, src_root: Path, f: Path, idx: dict[str, str]) -> str | None:
    aliases = ctx.profile.roms.folder_aliases
    rel = f.relative_to(src_root)
    # nearest ancestor folder that names a platform wins
    for part in reversed(rel.parts[:-1]):
        code = resolve_platform_name(part, aliases)
        if code:
            return code
    # a source root that is itself a platform folder
    code = resolve_platform_name(src_root.name, aliases)
    if code:
        return code
    ext = f.suffix.lower().lstrip(".")
    return idx.get(ext) if ext not in AMBIGUOUS_EXTENSIONS else None


def migrate_roms(ctx: Ctx, sources: list[Path] | None = None, platforms: list[str] | None = None) -> RomReport:
    spec = ctx.profile.roms
    sources = sources or spec.sources
    only = {p.upper() for p in platforms or ctx.profile.platforms.enabled}
    report = RomReport()
    idx = _ext_index(ctx)
    res = ctx.resolver

    for src_root in sources:
        src_root = Path(src_root)
        if not src_root.is_dir():
            ctx.console.print(f"[yellow]ROM source not found, skipping: {src_root}[/yellow]")
            continue
        for f in sorted(src_root.rglob("*")):
            if not f.is_file() or is_junk(f):
                continue
            if "imgs" in {p.lower() for p in f.relative_to(src_root).parts[:-1]}:
                continue  # handled alongside the ROM
            code = classify(ctx, src_root, f, idx)
            if code is None:
                if f.suffix.lower().lstrip(".") in {e for c in PLATFORMS for e in platform_extensions(c)}:
                    report.unmatched.append(f)
                continue
            if only and code not in only:
                continue
            if f.suffix.lower().lstrip(".") not in platform_extensions(code, spec.extensions):
                continue
            dest_dir = res.roms_dir(code)
            if res.layout.discover_platform_dirs and not dest_dir.is_dir():
                report.missing_dirs.add(code)  # never invent folder names GarlicOS 2 may not recognise
                continue
            status = ctx.ops.copy_file(f, dest_dir / f.name, spec.collision)
            report.counts[status] += 1
            report.per_platform[code] = report.per_platform.get(code, 0) + 1
            if spec.sync_images and (res.layout.supports_imgs or spec.force_images):
                for img in _find_images(src_root, f):
                    ctx.ops.copy_file(img, dest_dir / "Imgs" / img.name, spec.collision)
    return report


def _find_images(src_root: Path, rom: Path) -> list[Path]:
    out = []
    for folder in (rom.parent / "Imgs", rom.parent / "imgs", src_root / "Imgs"):
        for ext in IMG_EXTS:
            c = folder / f"{rom.stem}.{ext}"
            if c.is_file():
                out.append(c)
        if out:
            break
    return out
