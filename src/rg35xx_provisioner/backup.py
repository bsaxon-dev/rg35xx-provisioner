"""Selective, timestamped snapshot backup and restore."""
from __future__ import annotations

import json
import shutil
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import zstandard

from .context import Ctx, UsageError
from .fsops import human, is_junk
from .models import CATEGORIES
from .oslayout import SAVE_FILE_RE, OSMode, Resolver, ci_child, resolve_platform_name

MANIFEST = "manifest.json"


@dataclass
class Item:
    category: str
    card: str       # tf1 | tf2
    rel: str        # posix path relative to card root
    src: Path
    size: int


def _walk(base: Path):
    if base.is_file():
        yield base
    elif base.is_dir():
        for f in sorted(base.rglob("*")):
            if f.is_file() and not is_junk(f):
                yield f


def collect(res: Resolver, categories: list[str], roms_platforms: list[str] | None = None,
            cores: list[str] | None = None) -> list[Item]:
    lay = res.layout
    items: list[Item] = []

    def add(cat: str, label: str, root: Path, base: Path | None, skip=None):
        if base is None:
            return
        for f in _walk(base):
            if skip and skip(f):
                continue
            items.append(Item(cat, label, f.relative_to(root).as_posix(), f, f.stat().st_size))

    def is_save(f: Path) -> bool:
        return bool(SAVE_FILE_RE.search(f.name))

    want = {p.upper() for p in (roms_platforms or [])}
    core_filter = {c.lower() for c in (cores or [])}
    for cat in categories:
        if cat not in CATEGORIES:
            raise UsageError(f"unknown backup category {cat!r}")
        if cat == "saves":
            for label, root in res.data_roots():
                for sd in res.saves_dirs(root):
                    add(cat, label, root, sd)
                if lay.saves_in_roms:  # GarlicOS 2: .srm/.state files sit beside the games
                    rd = res.roms_dir(root=root)
                    for f in _walk(rd):
                        if is_save(f):
                            items.append(Item(cat, label, f.relative_to(root).as_posix(), f, f.stat().st_size))
        elif cat == "bios":
            for label, root in res.data_roots():
                for bd in res.bios_dirs(root):
                    add(cat, label, root, bd)
        elif cat == "roms":
            for label, root in res.data_roots():
                rd = res.roms_dir(root=root)
                if not rd.is_dir():
                    continue
                for child in sorted(rd.iterdir()):
                    code = resolve_platform_name(child.name) or child.name.upper()
                    if child.is_dir() and (not want or code in want):
                        add(cat, label, root, child, skip=is_save if (lay.saves_in_roms and "saves" in categories) else None)
        elif cat == "configs":
            add(cat, "tf1", res.tf1, res.config_dir())
        elif cat == "themes":
            add(cat, "tf1", res.tf1, res.themes_dir())
        elif cat == "cores":
            cd = res.cores_dir()
            if cd is not None and cd.is_dir():
                for entry in sorted(cd.iterdir()):
                    if not core_filter or entry.stem.lower() in core_filter or entry.name.lower() in core_filter \
                            or entry.stem.lower().removesuffix("_libretro") in core_filter:
                        add(cat, "tf1", res.tf1, entry)
    return items


# ------------------------------------------------------------------ writers
class _DirWriter:
    def __init__(self, dest: Path): self.dest = dest; dest.mkdir(parents=True, exist_ok=True)
    def add(self, src: Path, arc: str):
        t = self.dest / arc; t.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, t)
    def add_text(self, arc: str, text: str):
        (self.dest / arc).write_text(text, encoding="utf-8")
    def close(self): pass


class _ZipWriter:
    def __init__(self, dest: Path): self.z = zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED)
    def add(self, src: Path, arc: str): self.z.write(src, arc)
    def add_text(self, arc: str, text: str): self.z.writestr(arc, text)
    def close(self): self.z.close()


class _TarZstWriter:
    def __init__(self, dest: Path):
        self.f = dest.open("wb")
        self.zs = zstandard.ZstdCompressor(level=10).stream_writer(self.f)
        self.t = tarfile.open(fileobj=self.zs, mode="w|")
    def add(self, src: Path, arc: str): self.t.add(src, arcname=arc, recursive=False)
    def add_text(self, arc: str, text: str):
        import io
        data = text.encode(); ti = tarfile.TarInfo(arc); ti.size = len(data)
        self.t.addfile(ti, io.BytesIO(data))
    def close(self): self.t.close(); self.zs.close(); self.f.close()


def create_snapshot(ctx: Ctx, categories: list[str], fmt: str = "dir", out_dir: Path | None = None,
                    roms_platforms: list[str] | None = None, cores: list[str] | None = None) -> Path | None:
    for cat in categories:
        if cat in ctx.resolver.layout.unsupported:
            ctx.console.print(f"[yellow]'{cat}' is not supported for {ctx.os_mode.value}: its location on the card is "
                              "unconfirmed (run `inspect` on a real card). Skipped.[/yellow]")
    items = collect(ctx.resolver, categories, roms_platforms, cores)
    total = sum(i.size for i in items)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    out_dir = Path(out_dir or ctx.profile.backup.dir)
    name = stamp + {"dir": "", "zip": ".zip", "tar.zst": ".tar.zst"}[fmt]
    dest = out_dir / name

    by_cat: dict[str, tuple[int, int]] = {}
    for i in items:
        n, s = by_cat.get(i.category, (0, 0))
        by_cat[i.category] = (n + 1, s + i.size)
    for cat in categories:
        n, s = by_cat.get(cat, (0, 0))
        ctx.console.print(f"  {cat:8} {n:6} files  {human(s):>10}")
    ctx.console.print(f"Snapshot: [bold]{dest}[/]  ({len(items)} files, {human(total)}, format={fmt})")
    if ctx.dry_run:
        ctx.console.print("[yellow]DRY RUN - no snapshot written[/yellow]")
        return None
    if not items:
        ctx.console.print("[yellow]Nothing to back up for the selected categories.[/yellow]")
        return None

    out_dir.mkdir(parents=True, exist_ok=True)
    writer = {"dir": _DirWriter, "zip": _ZipWriter, "tar.zst": _TarZstWriter}[fmt](dest)
    manifest = {
        "tool": "rg35xx-provisioner", "created": datetime.now().isoformat(timespec="seconds"),
        "os_mode": ctx.os_mode.value, "dual_card": ctx.resolver.dual,
        "categories": categories, "roms_platforms": roms_platforms or [], "cores": cores or [],
        "files": [{"category": i.category, "card": i.card, "rel": i.rel, "size": i.size} for i in items],
    }
    try:
        from rich.progress import Progress
        with Progress(console=ctx.console) as prog:
            task = prog.add_task("Backing up", total=len(items))
            for i in items:
                writer.add(i.src, f"{i.card}/{i.rel}")
                prog.advance(task)
        writer.add_text(MANIFEST, json.dumps(manifest, indent=2))
    finally:
        writer.close()
    return dest


# ------------------------------------------------------------------ restore
def _find_snapshot(ctx: Ctx, ref: str) -> Path:
    p = Path(ref)
    if p.exists():
        return p
    cand = Path(ctx.profile.backup.dir) / ref
    for c in (cand, cand.with_suffix(".zip"), Path(str(cand) + ".zip"), Path(str(cand) + ".tar.zst")):
        if c.exists():
            return c
    raise UsageError(f"snapshot not found: {ref}")


def _unpack(snap: Path, tmp: Path) -> Path:
    if snap.is_dir():
        return snap
    if snap.suffix == ".zip":
        with zipfile.ZipFile(snap) as z:
            _safe_extract_zip(z, tmp)
        return tmp
    if snap.name.endswith(".tar.zst"):
        with snap.open("rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as r:
            with tarfile.open(fileobj=r, mode="r|") as t:
                t.extractall(tmp, filter="data")
        return tmp
    raise UsageError(f"unsupported snapshot format: {snap}")


def _safe_extract_zip(z: zipfile.ZipFile, dest: Path) -> None:
    root = dest.resolve()
    for m in z.infolist():
        target = (dest / m.filename).resolve()
        if root not in target.parents and target != root:
            raise UsageError(f"unsafe path in archive: {m.filename}")
    z.extractall(dest)


def restore_snapshot(ctx: Ctx, ref: str, categories: list[str] | None = None,
                     policy: str = "overwrite-newer") -> dict[str, int]:
    snap = _find_snapshot(ctx, ref)
    with tempfile.TemporaryDirectory() as tmp:
        root = _unpack(snap, Path(tmp))
        manifest = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
        snap_os = OSMode(manifest["os_mode"])
        if snap_os is not ctx.os_mode:
            raise UsageError(
                f"snapshot was taken for {snap_os.value} but target is {ctx.os_mode.value}; "
                "refusing to restore across firmware types.")
        cats = categories or manifest["categories"]
        missing = [c for c in cats if c not in manifest["categories"]]
        if missing:
            raise UsageError(f"snapshot does not contain: {', '.join(missing)}")
        if {"configs", "themes", "cores"} & set(cats) and not ctx.confirm_stock_config("Restore"):
            raise UsageError("aborted by user")
        counts = {"copied": 0, "overwritten": 0, "skipped": 0}
        for f in manifest["files"]:
            if f["category"] not in cats:
                continue
            card_root = ctx.resolver.card_root(f["card"])
            counts[ctx.ops.copy_file(root / f["card"] / f["rel"], card_root / f["rel"], policy)] += 1
        return counts


def available_platforms(res: Resolver) -> list[str]:
    """Platform folders (canonical codes) that exist on any card."""
    found: set[str] = set()
    for _, root in res.data_roots():
        rd = res.roms_dir(root=root)
        if rd.is_dir():
            for c in rd.iterdir():
                if c.is_dir():
                    found.add(resolve_platform_name(c.name) or c.name.upper())
    return sorted(found)


def available_cores(res: Resolver) -> list[str]:
    cd = res.cores_dir()
    if cd is None or not cd.is_dir():
        return []
    return sorted(e.name for e in cd.iterdir() if not e.name.startswith("."))
