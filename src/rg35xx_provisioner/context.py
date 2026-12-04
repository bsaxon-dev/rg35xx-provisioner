"""Builds the run context (profile + OS mode + resolver + ops) shared by all commands."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt

from .detect import is_interactive, list_drives, prompt_os, validate_card
from .fsops import Ops
from .models import Profile
from .oslayout import OSMode, Resolver

DEFAULT_CACHE = Path.home() / ".rg35xx-provisioner" / "cache"


class UsageError(RuntimeError):
    pass


@dataclass
class Ctx:
    profile: Profile
    os_mode: OSMode
    resolver: Resolver
    ops: Ops
    console: Console
    cache: Path
    dry_run: bool
    yes: bool

    def header(self, title: str) -> None:
        topo = "2-card (TF1 system + TF2 data)" if self.resolver.dual else "1-card"
        cards = f"TF1={self.resolver.tf1}" + (f"  TF2={self.resolver.tf2}" if self.resolver.tf2 else "")
        mode = "[bold yellow]DRY RUN[/] | " if self.dry_run else ""
        self.console.print(Panel(
            f"{mode}OS mode: [bold cyan]{self.os_mode.label}[/]\nTopology: {topo}\n{cards}",
            title=f"rg35xx-provisioner - {title}", expand=False))

    def confirm_stock_config(self, what: str) -> bool:
        """Stock OS: warn before touching stock configuration."""
        if self.os_mode is not OSMode.STOCK or self.dry_run or self.yes:
            return True
        self.console.print(f"[yellow]Warning:[/] {what} modifies stock OS configuration files.")
        if not is_interactive():
            return False
        return Confirm.ask("Continue?", default=False, console=self.console)


def _pick_card(console: Console, label: str, optional: bool) -> Path | None:
    drives = list_drives()
    if drives:
        console.print(f"\nDetected removable drives:")
        for i, d in enumerate(drives, 1):
            console.print(f"  [cyan]{i}[/cyan] {d.path}  [dim]{d.guess.value if d.guess else 'unrecognised'}[/dim]")
    hint = " (blank to skip)" if optional else ""
    raw = Prompt.ask(f"{label} path or number{hint}", default="", console=console).strip()
    if not raw:
        return None
    if raw.isdigit() and drives and 1 <= int(raw) <= len(drives):
        return drives[int(raw) - 1].path
    return Path(raw)


def build_ctx(
    *,
    profile_path: Path | None = None,
    os_opt: str | None = None,
    tf1: Path | None = None,
    tf2: Path | None = None,
    dry_run: bool = False,
    yes: bool = False,
    cache: Path | None = None,
    need_cards: bool = True,
    console: Console | None = None,
) -> Ctx:
    console = console or Console()
    profile = Profile.load(profile_path) if profile_path else Profile()
    interactive = is_interactive()

    os_mode = OSMode(os_opt.lower()) if os_opt else profile.os_mode
    if os_mode is None:
        if not interactive:
            raise UsageError("OS mode not set: pass --os <stock|garlicos> or set os_mode in the profile.")
        os_mode = prompt_os(console)

    tf1 = tf1 or profile.tf1
    tf2 = tf2 or profile.tf2
    if need_cards and tf1 is None:
        if not interactive:
            raise UsageError("TF1 path required: pass --tf1 <path> or set tf1 in the profile.")
        tf1 = _pick_card(console, "TF1 (OS/system card)", optional=False)
        if tf2 is None:
            tf2 = _pick_card(console, "TF2 (ROMs/Ports/Saves card)", optional=True)
    if tf1 is None:
        tf1 = Path(".")
    if tf2 and Path(tf2).resolve() == Path(tf1).resolve():
        raise UsageError("TF1 and TF2 must be different locations.")

    resolver = Resolver(os_mode, tf1, tf2)
    ops = Ops(resolver=resolver, dry_run=dry_run,
              collision=profile.roms.collision, checksum_algo=profile.roms.checksum_algo)
    ctx = Ctx(profile, os_mode, resolver, ops, console, cache or DEFAULT_CACHE, dry_run, yes)

    if need_cards:
        for role, root in (("tf1", tf1), ("tf2", tf2)):
            if root is None:
                continue
            v = validate_card(os_mode, Path(root), role, dual=tf2 is not None)
            for e in v.errors:
                raise UsageError(e)
            for w in v.warnings:
                console.print(f"[yellow]warning:[/] {w}")
    return ctx
