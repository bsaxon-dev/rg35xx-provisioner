"""Mutation layer: every filesystem change goes through Ops so dry-run, safety guard,
collision rules and LF enforcement are applied uniformly."""
from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from rich.console import Console
from rich.table import Table

from .oslayout import JUNK_FILES, Resolver


def human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def is_junk(p: Path) -> bool:
    return p.name.lower() in JUNK_FILES or p.name.startswith("._")


def file_hash(p: Path, algo: str = "sha1") -> str:
    h = hashlib.new(algo)
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def to_lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


@dataclass
class Action:
    kind: str      # mkdir | copy | overwrite | skip | write | backup
    dst: Path
    size: int = 0
    src: Path | None = None
    note: str = ""


@dataclass
class Ops:
    resolver: Resolver | None = None
    dry_run: bool = False
    collision: str = "skip"
    checksum_algo: str = "sha1"
    actions: list[Action] = field(default_factory=list)

    # ------------------------------------------------------------ helpers
    def _guard(self, dst: Path) -> None:
        if self.resolver:
            self.resolver.check_writable(dst)

    def _record(self, kind: str, dst: Path, size: int = 0, src: Path | None = None, note: str = "") -> Action:
        a = Action(kind, dst, size, src, note)
        self.actions.append(a)
        return a

    def should_copy(self, src: Path, dst: Path, policy: str | None = None) -> bool:
        policy = policy or self.collision
        if not dst.exists():
            return True
        if policy == "skip":
            return False
        if policy == "overwrite-all":
            return True
        if policy == "overwrite-newer":
            return src.stat().st_mtime > dst.stat().st_mtime
        if policy == "checksum":
            if src.stat().st_size != dst.stat().st_size:
                return True
            return file_hash(src, self.checksum_algo) != file_hash(dst, self.checksum_algo)
        raise ValueError(f"unknown collision policy {policy!r}")

    # ------------------------------------------------------------ operations
    def mkdir(self, d: Path) -> None:
        self._guard(d)
        if d.exists():
            return
        self._record("mkdir", d)
        if not self.dry_run:
            d.mkdir(parents=True, exist_ok=True)

    def copy_file(self, src: Path, dst: Path, policy: str | None = None, enforce_lf: bool | None = None) -> str:
        """Copy with collision policy. Returns copied | overwritten | skipped."""
        self._guard(dst)
        if is_junk(src):
            return "skipped"
        size = src.stat().st_size
        existed = dst.exists()
        if not self.should_copy(src, dst, policy):
            self._record("skip", dst, size, src, "exists")
            return "skipped"
        self._record("overwrite" if existed else "copy", dst, size, src)
        if self.dry_run:
            return "overwritten" if existed else "copied"
        dst.parent.mkdir(parents=True, exist_ok=True)
        lf = dst.suffix.lower() == ".sh" if enforce_lf is None else enforce_lf
        if lf:
            dst.write_bytes(to_lf(src.read_bytes()))
        else:
            shutil.copy2(src, dst)
        return "overwritten" if existed else "copied"

    def copy_tree(self, src: Path, dst: Path, policy: str | None = None) -> dict[str, int]:
        counts = {"copied": 0, "overwritten": 0, "skipped": 0}
        for f in sorted(src.rglob("*")):
            if f.is_file() and not is_junk(f):
                counts[self.copy_file(f, dst / f.relative_to(src), policy)] += 1
        return counts

    def write_bytes(self, dst: Path, data: bytes, note: str = "") -> None:
        self._guard(dst)
        self._record("overwrite" if dst.exists() else "write", dst, len(data), note=note)
        if not self.dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)

    def backup_file(self, p: Path) -> Path | None:
        """Copy p -> p.bak (once per run) before it is modified."""
        if not p.exists():
            return None
        bak = p.with_name(p.name + ".bak")
        self._guard(bak)
        self._record("backup", bak, p.stat().st_size, p)
        if not self.dry_run:
            shutil.copy2(p, bak)
        return bak

    # ------------------------------------------------------------ reporting
    def totals(self) -> dict[str, tuple[int, int]]:
        out: dict[str, tuple[int, int]] = {}
        for a in self.actions:
            n, s = out.get(a.kind, (0, 0))
            out[a.kind] = (n + 1, s + a.size)
        return out

    def render(self, console: Console, limit: int = 40) -> None:
        colors = {"copy": "green", "write": "green", "mkdir": "cyan", "overwrite": "yellow",
                  "backup": "blue", "skip": "dim"}
        verb = "WOULD " if self.dry_run else ""
        mutating = [a for a in self.actions if a.kind != "skip"]
        if mutating:
            t = Table(title=("DRY RUN - " if self.dry_run else "") + "filesystem changes", show_lines=False)
            t.add_column("Action"); t.add_column("Path", overflow="fold"); t.add_column("Size", justify="right")
            for a in mutating[:limit]:
                t.add_row(f"[{colors.get(a.kind, 'white')}]{verb}{a.kind}[/]", str(a.dst), human(a.size) if a.size else "")
            console.print(t)
            if len(mutating) > limit:
                console.print(f"[dim]... and {len(mutating) - limit} more[/dim]")
        tot = self.totals()
        if tot:
            parts = [f"[{colors.get(k, 'white')}]{k}: {n} ({human(s)})[/]" for k, (n, s) in sorted(tot.items())]
            console.print(" | ".join(parts))
        else:
            console.print("[dim]no filesystem changes[/dim]")
