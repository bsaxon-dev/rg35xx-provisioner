"""Homebrew / PC port catalog (manifests + GitHub releases), compatibility filtering and install."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tarfile
import zipfile
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from .context import Ctx, UsageError
from .fsops import human
from .models import PortSource
from .oslayout import OSMode, default_arch

ARCHIVE_RE = re.compile(r"\.(zip|tar\.gz|tgz|tar\.xz|tar\.zst)$", re.I)


class GameFile(BaseModel):
    model_config = ConfigDict(extra="ignore")
    filename: str
    description: str = ""


class Port(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    name: str = ""
    version: str = ""
    os: list[str] = []            # empty = any; values "garlicos" / "stock"
    arch: list[str] = []          # empty = any
    url: str
    sha256: str | None = None
    size: int | None = None
    dest_subdir: str | None = None  # where BYOD game files go below Roms/PORTS/
    game_data: list[GameFile] = []
    source: str = ""

    def supports(self, os_mode: OSMode, arch: str | None) -> bool:
        if self.os and os_mode.value not in [o.lower() for o in self.os]:
            return False
        if arch and self.arch and arch.lower() not in [a.lower() for a in self.arch]:
            return False
        return True

    @property
    def os_specific(self) -> bool:
        return len(self.os) == 1


# ------------------------------------------------------------------ fetching
def _headers(url: str) -> dict[str, str]:
    h = {"User-Agent": "rg35xx-provisioner", "Accept": "application/json"}
    tok = os.environ.get("GITHUB_TOKEN")
    if tok and ("github.com" in url or "githubusercontent.com" in url):
        h["Authorization"] = f"Bearer {tok}"
    return h


def _cache_manifest_path(cache: Path, key: str) -> Path:
    return cache / "manifests" / (hashlib.sha1(key.encode()).hexdigest() + ".json")


def _fetch_json(url: str, cache: Path, client: httpx.Client | None = None) -> tuple[object, bool]:
    """Returns (json, from_cache). Falls back to cache when offline."""
    cp = _cache_manifest_path(cache, url)
    try:
        c = client or httpx.Client(timeout=30, follow_redirects=True)
        r = c.get(url, headers=_headers(url))
        r.raise_for_status()
        data = r.json()
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps(data), encoding="utf-8")
        return data, False
    except (httpx.HTTPError, ValueError):
        if cp.exists():
            return json.loads(cp.read_text(encoding="utf-8")), True
        raise


def infer_os(name: str) -> list[str]:
    n = name.lower()
    if "garlic" in n:
        return ["garlicos"]
    if "stock" in n:
        return ["stock"]
    return []


def infer_arch(name: str) -> list[str]:
    n = name.lower()
    for key, val in (("aarch64", "aarch64"), ("arm64", "aarch64"), ("armhf", "armhf"), ("arm32", "armhf")):
        if key in n:
            return [val]
    return []


def parse_manifest(data: object, source: str) -> list[Port]:
    items = data.get("ports", []) if isinstance(data, dict) else data
    ports = []
    for it in items:
        p = Port.model_validate(it)
        p.source = source
        ports.append(p)
    return ports


def parse_github_releases(data: object, source: str) -> list[Port]:
    ports: list[Port] = []
    for rel in data if isinstance(data, list) else [data]:
        for a in rel.get("assets", []):
            if not ARCHIVE_RE.search(a["name"]):
                continue
            stem = ARCHIVE_RE.sub("", a["name"])
            ports.append(Port(
                id=re.sub(r"[^a-z0-9._-]+", "-", stem.lower()), name=stem, version=rel.get("tag_name", ""),
                os=infer_os(a["name"]), arch=infer_arch(a["name"]), url=a["browser_download_url"],
                size=a.get("size"), source=source))
    return ports


def load_catalog(ctx: Ctx, client: httpx.Client | None = None) -> list[Port]:
    ports: list[Port] = []
    if not ctx.profile.ports.sources:
        ctx.console.print("[yellow]No port sources configured (profile ports.sources). See examples/provision-profile.example.yaml.[/yellow]")
    for src in ctx.profile.ports.sources:
        label = src.name or src.repo or src.url or "?"
        try:
            ports += _load_source(ctx, src, label, client)
        except (httpx.HTTPError, ValueError, KeyError) as e:
            ctx.console.print(f"[red]could not load port source {label}: {e}[/red]")
    seen: dict[str, Port] = {}
    for p in ports:
        seen.setdefault(p.id, p)
    return list(seen.values())


def _load_source(ctx: Ctx, src: PortSource, label: str, client) -> list[Port]:
    if src.type == "github":
        if not src.repo:
            raise ValueError("github source needs 'repo'")
        url = f"https://api.github.com/repos/{src.repo}/releases"
        data, cached = _fetch_json(url, ctx.cache, client)
        parse = parse_github_releases
    else:
        if not src.url:
            raise ValueError("manifest source needs 'url'")
        if Path(src.url).exists():  # local manifest file
            data, cached = json.loads(Path(src.url).read_text(encoding="utf-8")), False
        else:
            data, cached = _fetch_json(src.url, ctx.cache, client)
        parse = parse_manifest
    if cached:
        ctx.console.print(f"[yellow]offline: using cached manifest for {label}[/yellow]")
    return parse(data, label)


def effective_arch(ctx: Ctx, override: str | None = None) -> str | None:
    """CLI/GUI override, else the profile, else the firmware's default (None = do not filter)."""
    return override or ctx.profile.ports.arch or default_arch(ctx.os_mode)


# ------------------------------------------------------------------ install
def download(ctx: Ctx, port: Port, client: httpx.Client | None = None) -> Path:
    dest = ctx.cache / "downloads" / f"{port.id}-{hashlib.sha1(port.url.encode()).hexdigest()[:8]}{_ext(port.url)}"
    if dest.exists() and _sha_ok(dest, port.sha256):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    c = client or httpx.Client(timeout=60, follow_redirects=True)
    with c.stream("GET", port.url, headers=_headers(port.url) | {"Accept": "*/*"}) as r:
        r.raise_for_status()
        with tmp.open("wb") as f:
            for chunk in r.iter_bytes(1 << 16):
                f.write(chunk)
    if not _sha_ok(tmp, port.sha256):
        tmp.unlink(missing_ok=True)
        raise UsageError(f"checksum mismatch for {port.id}")
    tmp.replace(dest)
    return dest


def _ext(url: str) -> str:
    m = ARCHIVE_RE.search(url.split("?")[0])
    return m.group(0).lower() if m else ".zip"


def _sha_ok(p: Path, sha: str | None) -> bool:
    if not sha:
        return True
    h = hashlib.sha256()
    with p.open("rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest().lower() == sha.lower()


def extract_archive(archive: Path, dest: Path) -> None:
    """Extract with path-traversal protection."""
    root = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    name = archive.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for m in z.infolist():
                t = (dest / m.filename).resolve()
                if t != root and root not in t.parents:
                    raise UsageError(f"unsafe path in archive: {m.filename}")
            z.extractall(dest)
    elif name.endswith(".tar.zst"):
        import zstandard
        with archive.open("rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as r:
            with tarfile.open(fileobj=r, mode="r|") as t:
                t.extractall(dest, filter="data")
    else:
        with tarfile.open(archive) as t:
            t.extractall(dest, filter="data")


def normalize_root(staged: Path) -> Path:
    """Strip wrapper dirs like 'Roms/PORTS/' or a lone 'PORTS/' so contents map onto Roms/PORTS/."""
    cur = staged
    for expected in ("roms", "apps", "ports"):
        kids = [k for k in cur.iterdir() if k.name != "__MACOSX"]
        if len(kids) == 1 and kids[0].is_dir() and kids[0].name.lower() == expected:
            cur = kids[0]
    return cur


def install_port(ctx: Ctx, port: Port, client: httpx.Client | None = None) -> list[str]:
    """Install one port. Returns checklist lines for missing BYOD game data."""
    res = ctx.resolver
    ports_dir = res.ports_dir()
    if res.layout.discover_platform_dirs and not ports_dir.is_dir():
        where = res.layout.ports_subdir or f"{res.layout.roms}/PORTS"
        raise UsageError(f"no {where} folder found on this {ctx.os_mode.label} card (GarlicOS creates it on first "
                         "boot; this tool does not invent it), so nothing was installed.")
    if ctx.dry_run:
        cached = ctx.cache / "downloads"
        have = list(cached.glob(f"{port.id}-*")) if cached.exists() else []
        size = f"{human(port.size)}" if port.size else "size unknown"
        ctx.console.print(f"[yellow]DRY RUN[/] {port.id}: would {'use cached archive' if have else 'download'} "
                          f"{port.url} ({size}) -> {ports_dir}")
        if not have:
            if port.size:
                from .fsops import Action
                ctx.ops.actions.append(Action("copy", ports_dir / port.id, port.size, note="estimate"))
            return _byod(ctx, port, ports_dir)
    archive = download(ctx, port, client)
    stage = ctx.cache / "staging" / port.id
    if stage.exists():
        shutil.rmtree(stage)
    extract_archive(archive, stage)
    src = normalize_root(stage)
    ctx.ops.copy_tree(src, ports_dir, "overwrite-all")
    return _byod(ctx, port, ports_dir)


def _byod(ctx: Ctx, port: Port, ports_dir: Path) -> list[str]:
    """Copy owned game data when configured, else return checklist entries."""
    if not port.game_data:
        return []
    sub = port.dest_subdir or port.id
    dest = ports_dir / sub
    src_dir = ctx.profile.game_data_sources.get(port.id)
    todo: list[str] = []
    for gf in port.game_data:
        found = _find_file(Path(src_dir), gf.filename) if src_dir else None
        if found:
            ctx.ops.copy_file(found, dest / gf.filename, "skip")
        else:
            todo.append(f"{port.id}: place '{gf.filename}'{' (' + gf.description + ')' if gf.description else ''} in {dest}")
    return todo


def _find_file(root: Path, name: str) -> Path | None:
    if not root.is_dir():
        return None
    for f in root.rglob("*"):
        if f.is_file() and f.name.lower() == name.lower():
            return f
    return None
