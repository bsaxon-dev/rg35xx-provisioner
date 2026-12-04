"""Typer CLI: init, scan, backup, restore, ports, roms, apply."""
from __future__ import annotations

from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.prompt import Confirm, Prompt
from rich.table import Table

from . import __version__
from .backup import create_snapshot, restore_snapshot
from .context import Ctx, UsageError, build_ctx
from .detect import is_interactive, list_drives, validate_card
from .fsops import human
from .models import CATEGORIES, PortSource, Profile
from .oslayout import OSMode
from .platforms import apply_platforms
from .interactive import pick_backup, pick_platforms, pick_ports, select_multi
from .ports import effective_arch, install_port, load_catalog
from .roms import migrate_roms

app = typer.Typer(add_completion=False, no_args_is_help=True,
                  help="Back up, configure and provision Anbernic RG35XX SD cards (GarlicOS / Stock OS).")
console = Console()

OsOpt = Annotated[Optional[str], typer.Option("--os", help="stock | garlicos (prompted if omitted)")]
Tf1Opt = Annotated[Optional[Path], typer.Option("--tf1", help="OS/system card path")]
Tf2Opt = Annotated[Optional[Path], typer.Option("--tf2", help="Secondary ROMs/Ports/Saves card path")]
ProfileOpt = Annotated[Optional[Path], typer.Option("--profile", "-p", help="provision-profile.yaml")]
DryOpt = Annotated[bool, typer.Option("--dry-run", help="Preview every change; touch nothing")]
YesOpt = Annotated[bool, typer.Option("--yes", "-y", help="Don't ask for confirmation")]
CacheOpt = Annotated[Optional[Path], typer.Option("--cache-dir", help="Staging cache (default ~/.rg35xx-provisioner/cache)")]

_state: dict = {"dry_run": False, "cache": None}


def _version(value: bool):
    if value:
        console.print(__version__)
        raise typer.Exit()


@app.callback()
def main(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Preview every change; touch nothing")] = False,
    cache_dir: CacheOpt = None,
    version: Annotated[bool, typer.Option("--version", callback=_version, is_eager=True)] = False,
):
    _state["dry_run"] = dry_run
    _state["cache"] = cache_dir


def _ctx(profile, os_, tf1, tf2, dry_run, yes, cache, need_cards=True) -> Ctx:
    try:
        return build_ctx(profile_path=profile, os_opt=os_, tf1=tf1, tf2=tf2,
                         dry_run=dry_run or _state["dry_run"], yes=yes,
                         cache=cache or _state["cache"], need_cards=need_cards, console=console)
    except (UsageError, ValueError) as e:
        console.print(f"[red]error:[/] {e}")
        raise typer.Exit(2)


def _save_profile(ctx: Ctx, path: Path | None) -> None:
    if path is None:
        console.print("[yellow]--save needs --profile <file> to write to[/yellow]")
        raise typer.Exit(2)
    ctx.profile.dump(path)
    console.print(f"Saved selections to [bold]{path}[/bold]")


def _choose_platforms(ctx: Ctx) -> None:
    ctx.profile.platforms.enabled, ctx.profile.platforms.cores = pick_platforms(ctx)


def _choose_ports(ctx: Ctx, arch: str | None = None) -> None:
    arch = effective_arch(ctx, arch)
    compat = [p for p in load_catalog(ctx) if p.supports(ctx.os_mode, arch)]
    ctx.profile.ports.selected = pick_ports(ctx, compat, ctx.profile.ports.selected)


def _guarded(ctx: Ctx, body, can_prompt: bool = False) -> None:
    """Preview-first rule for anything that writes to a card.

    A real run first executes `body` as a dry run (printing the planned changes), then asks for
    confirmation. --yes skips the preview; --dry-run just previews. Without a terminal (and no --yes)
    it stops after the preview instead of writing."""
    if ctx.dry_run or ctx.yes:
        body(ctx)
        return
    ctx.dry_run = ctx.ops.dry_run = True
    ctx.ops.actions = []
    console.rule("[bold yellow]Preview - nothing has been written yet")
    body(ctx)
    planned = [a for a in ctx.ops.actions if a.kind != "skip"]
    ctx.dry_run = ctx.ops.dry_run = False
    ctx.ops.actions = []
    if not planned:
        console.print("[dim]Nothing to change.[/dim]")
        return
    if not (can_prompt or is_interactive()):
        console.print("[yellow]Preview only: re-run with --yes to apply these changes.[/yellow]")
        raise typer.Exit(2)
    if not Confirm.ask("\nApply these changes to the card(s)?", default=False, console=console):
        console.print("Cancelled; nothing was written.")
        raise typer.Exit(1)
    console.rule("[bold green]Applying")
    body(ctx)


def _fail(e: Exception):
    console.print(f"[red]error:[/] {e}")
    raise typer.Exit(1)


# ------------------------------------------------------------------ init
@app.command()
def init(
    out: Annotated[Path, typer.Argument(help="Profile file to write")] = Path("provision-profile.yaml"),
    os_: OsOpt = None, tf1: Tf1Opt = None, tf2: Tf2Opt = None,
    force: Annotated[bool, typer.Option("--force")] = False,
    interactive: Annotated[bool, typer.Option("--interactive", "-i", help="Walk through categories, platforms, cores, ports, ROM sources")] = False,
):
    """Create a provision-profile.yaml (asks Stock OS vs GarlicOS when not given)."""
    if out.exists() and not force:
        console.print(f"[red]{out} exists; use --force to overwrite[/red]")
        raise typer.Exit(2)
    from .detect import prompt_os
    from rich.prompt import Prompt
    ask = interactive or is_interactive()
    mode = OSMode(os_.lower()) if os_ else (prompt_os(console) if ask else None)
    p = Profile(os_mode=mode, tf1=tf1, tf2=tf2)
    if ask and mode:
        ctx = build_ctx(os_opt=mode.value, tf1=tf1, tf2=tf2, need_cards=False, yes=True, dry_run=True, console=console)
        ctx.profile = p
        p.backup.categories, p.backup.roms_platforms, p.backup.cores = pick_backup(ctx, ["saves"])  # type: ignore[assignment]
        _choose_platforms(ctx)
        while True:
            raw = Prompt.ask("Port source: manifest URL/file, or GitHub owner/repo (blank = done)", default="", console=console).strip()
            if not raw:
                break
            is_gh = raw.count("/") == 1 and "://" not in raw and not Path(raw).exists()
            p.ports.sources.append(PortSource(type="github", name=raw, repo=raw) if is_gh
                                   else PortSource(type="manifest", name=raw, url=raw))
        if p.ports.sources:
            _choose_ports(ctx)
        while True:
            raw = Prompt.ask("Local ROM folder to migrate from (blank = done)", default="", console=console).strip()
            if not raw:
                break
            p.roms.sources.append(Path(raw))
    p.dump(out)
    console.print(f"Wrote [bold]{out}[/bold] (os_mode={mode.value if mode else 'prompt at runtime'})")


# ------------------------------------------------------------------ scan
@app.command()
def scan(os_: OsOpt = None, tf1: Tf1Opt = None, tf2: Tf2Opt = None):
    """List removable drives and validate TF1/TF2 against the chosen OS layout."""
    drives = list_drives()
    t = Table(title="Detected drives")
    t.add_column("Path"); t.add_column("Looks like")
    for d in drives:
        t.add_row(str(d.path), d.guess.value if d.guess else "unrecognised")
    console.print(t if drives else "[yellow]no removable drives detected[/yellow]")
    if tf1 or tf2:
        mode = OSMode(os_.lower()) if os_ else None
        if mode is None:
            from .detect import prompt_os
            if not is_interactive():
                console.print("[red]pass --os when validating non-interactively[/red]"); raise typer.Exit(2)
            mode = prompt_os(console)
        code = 0
        for role, root in (("tf1", tf1), ("tf2", tf2)):
            if root:
                v = validate_card(mode, root, role, dual=tf2 is not None)
                console.print(f"[bold]{role.upper()}[/bold] {root} ({mode.value}): found {', '.join(v.found) or 'nothing'}")
                for w in v.warnings: console.print(f"  [yellow]warning:[/] {w}")
                for e in v.errors: console.print(f"  [red]error:[/] {e}"); code = 1
        raise typer.Exit(code)


# ------------------------------------------------------------------ backup / restore
@app.command()
def backup(
    profile: ProfileOpt = None, os_: OsOpt = None, tf1: Tf1Opt = None, tf2: Tf2Opt = None,
    category: Annotated[Optional[list[str]], typer.Option("--category", "-c", help=f"{', '.join(CATEGORIES)} (repeatable)")] = None,
    format: Annotated[Optional[str], typer.Option("--format", help="dir | zip | tar.zst")] = None,
    out: Annotated[Optional[Path], typer.Option("--out", help="Backup root (default ./backups)")] = None,
    platform: Annotated[Optional[list[str]], typer.Option("--platform", help="ROM platform folder(s) for the roms category")] = None,
    core: Annotated[Optional[list[str]], typer.Option("--core", help="Core(s) for the cores category")] = None,
    interactive: Annotated[bool, typer.Option("--interactive", "-i")] = False,
    dry_run: DryOpt = False, yes: YesOpt = False, cache: CacheOpt = None,
):
    """Create a timestamped snapshot of selected categories."""
    ctx = _ctx(profile, os_, tf1, tf2, dry_run, yes, cache)
    ctx.header("backup")
    b = ctx.profile.backup
    cats = category or b.categories
    plats, cores = platform or b.roms_platforms, core or b.cores
    if interactive:
        cats, plats, cores = pick_backup(ctx, list(cats))
    fmt = format or b.format
    if fmt not in ("dir", "zip", "tar.zst"):
        _fail(UsageError("--format must be dir, zip or tar.zst"))
    try:
        dest = create_snapshot(ctx, list(cats), fmt, out, plats, cores)
    except UsageError as e:
        _fail(e)
    if dest:
        console.print(f"[green]Backup complete:[/green] {dest}")


@app.command()
def restore(
    snapshot: Annotated[str, typer.Argument(help="Snapshot folder/archive, or a name under the backup dir")],
    profile: ProfileOpt = None, os_: OsOpt = None, tf1: Tf1Opt = None, tf2: Tf2Opt = None,
    category: Annotated[Optional[list[str]], typer.Option("--category", "-c")] = None,
    collision: Annotated[str, typer.Option("--collision", help="skip | overwrite-newer | overwrite-all | checksum")] = "overwrite-newer",
    dry_run: DryOpt = False, yes: YesOpt = False, cache: CacheOpt = None,
):
    """Restore categories from a snapshot (refuses if the snapshot's OS differs from the target)."""
    ctx = _ctx(profile, os_, tf1, tf2, dry_run, yes, cache)
    ctx.header("restore")

    def body(c: Ctx):
        try:
            counts = restore_snapshot(c, snapshot, category, collision)
        except (UsageError, FileNotFoundError, KeyError) as e:
            _fail(e)
        c.ops.render(console)
        console.print(f"Restore summary: {counts}")
    _guarded(ctx, body)


# ------------------------------------------------------------------ ports
ports_app = typer.Typer(help="Browse and install homebrew / PC ports.", no_args_is_help=True)
app.add_typer(ports_app, name="ports")


def _filtered(ctx: Ctx, arch: str | None, show_all: bool):
    arch = effective_arch(ctx, arch)
    cat = load_catalog(ctx)
    return [p for p in cat if show_all or p.supports(ctx.os_mode, arch)], cat, arch


@ports_app.command("list")
def ports_list(
    profile: ProfileOpt = None, os_: OsOpt = None, tf1: Tf1Opt = None, tf2: Tf2Opt = None,
    arch: Annotated[Optional[str], typer.Option("--arch")] = None,
    all_: Annotated[bool, typer.Option("--all", help="Include incompatible ports")] = False,
    cache: CacheOpt = None,
):
    """List ports compatible with the selected OS and architecture."""
    ctx = _ctx(profile, os_, tf1, tf2, True, True, cache, need_cards=False)
    shown, cat, arch = _filtered(ctx, arch, all_)
    t = Table(title=f"Ports for {ctx.os_mode.value} / {arch} ({len(shown)} of {len(cat)})")
    for c in ("ID", "Name", "Version", "Built for", "Source"):
        t.add_column(c)
    for p in shown:
        built = "[magenta]" + p.os[0] + " only[/]" if p.os_specific else (", ".join(p.os) or "any")
        compat = "" if p.supports(ctx.os_mode, arch) else " [red](incompatible)[/]"
        t.add_row(p.id, (p.name or p.id) + compat, p.version, built, p.source)
    console.print(t)


@ports_app.command("install")
def ports_install(
    ids: Annotated[Optional[list[str]], typer.Argument(help="Port ids (default: profile ports.selected)")] = None,
    profile: ProfileOpt = None, os_: OsOpt = None, tf1: Tf1Opt = None, tf2: Tf2Opt = None,
    arch: Annotated[Optional[str], typer.Option("--arch")] = None,
    interactive: Annotated[bool, typer.Option("--interactive", "-i", help="Pick ports from a checklist")] = False,
    save: Annotated[bool, typer.Option("--save", help="Write the picked ports back to --profile")] = False,
    dry_run: DryOpt = False, yes: YesOpt = False, cache: CacheOpt = None,
):
    """Download and install ports into Roms/PORTS (TF2 when present)."""
    ctx = _ctx(profile, os_, tf1, tf2, dry_run, yes, cache)
    ctx.header("ports install")
    if ids:
        ctx.profile.ports.selected = list(ids)
    if interactive:
        _choose_ports(ctx, arch)
        if save:
            _save_profile(ctx, profile)

    def body(c: Ctx):
        todo = _install_ports(c, c.profile.ports.selected, arch)
        c.ops.render(console)
        for line in todo:
            console.print(f"  [ ] {line}")
    _guarded(ctx, body, can_prompt=interactive)


def _install_ports(ctx: Ctx, wanted: list[str], arch: str | None) -> list[str]:
    todo: list[str] = []
    if not wanted:
        console.print("[yellow]no ports selected[/yellow]")
        return todo
    cat = {p.id: p for p in load_catalog(ctx)}
    arch = effective_arch(ctx, arch)
    for pid in wanted:
        p = cat.get(pid)
        if p is None:
            console.print(f"[red]unknown port '{pid}'[/red]"); continue
        if not p.supports(ctx.os_mode, arch):
            console.print(f"[yellow]skipping {pid}: not built for {ctx.os_mode.value}/{arch}[/yellow]"); continue
        try:
            todo += install_port(ctx, p)
            console.print(f"[green]ok[/green] {pid}")
        except Exception as e:  # network/archive errors shouldn't abort the whole run
            console.print(f"[red]failed {pid}: {e}[/red]")
    return todo


# ------------------------------------------------------------------ roms
@app.command()
def roms(
    profile: ProfileOpt = None, os_: OsOpt = None, tf1: Tf1Opt = None, tf2: Tf2Opt = None,
    rom_source: Annotated[Optional[list[Path]], typer.Option("--rom-source", help="Local ROM folder (repeatable)")] = None,
    collision: Annotated[Optional[str], typer.Option("--collision", help="skip | overwrite-newer | overwrite-all | checksum")] = None,
    dry_run: DryOpt = False, yes: YesOpt = False, cache: CacheOpt = None,
):
    """Migrate ROMs from local folders into Roms/<PLATFORM>/."""
    ctx = _ctx(profile, os_, tf1, tf2, dry_run, yes, cache)
    if collision:
        ctx.ops.collision = ctx.profile.roms.collision = collision  # type: ignore[assignment]
    ctx.header("roms")
    _guarded(ctx, lambda c: _report_roms(c, migrate_roms(c, rom_source)))


def _report_roms(ctx: Ctx, rep) -> None:
    ctx.ops.render(console)
    console.print(f"ROMs: {rep.counts}; per platform: {rep.per_platform}")
    if rep.missing_dirs:
        console.print(f"[yellow]No Library folder for {', '.join(sorted(rep.missing_dirs))}; those ROMs were not copied "
                      "(GarlicOS 2 creates system folders itself).[/yellow]")
    if rep.unmatched:
        console.print(f"[yellow]{len(rep.unmatched)} file(s) have an ambiguous type and sit outside a platform folder "
                      f"(e.g. {rep.unmatched[0]}); put them in a folder named after the platform or add folder_aliases.[/yellow]")


# ------------------------------------------------------------------ platforms
@app.command()
def platforms(
    profile: ProfileOpt = None, os_: OsOpt = None, tf1: Tf1Opt = None, tf2: Tf2Opt = None,
    interactive: Annotated[bool, typer.Option("--interactive", "-i", help="Pick platforms and cores from checklists")] = False,
    save: Annotated[bool, typer.Option("--save", help="Write the picked platforms/cores back to --profile")] = False,
    dry_run: DryOpt = False, yes: YesOpt = False, cache: CacheOpt = None,
):
    """Create platform folders and (GarlicOS) update coremapping.json."""
    ctx = _ctx(profile, os_, tf1, tf2, dry_run, yes, cache)
    ctx.header("platforms")
    if interactive:
        _choose_platforms(ctx)
        if save:
            _save_profile(ctx, profile)

    def body(c: Ctx):
        try:
            if c.profile.platforms.cores and not c.confirm_stock_config("platform/core mapping"):
                _fail(UsageError("aborted by user"))
            notes = apply_platforms(c)
        except UsageError as e:
            _fail(e)
        c.ops.render(console)
        for n in notes:
            console.print(f"[yellow]note:[/] {n}")
    _guarded(ctx, body, can_prompt=interactive)


# ------------------------------------------------------------------ apply
@app.command()
def apply(
    profile: ProfileOpt = None, os_: OsOpt = None, tf1: Tf1Opt = None, tf2: Tf2Opt = None,
    interactive: Annotated[bool, typer.Option("--interactive", "-i", help="Pick platforms, cores and ports first")] = False,
    save: Annotated[bool, typer.Option("--save", help="Write the picked selections back to --profile")] = False,
    dry_run: DryOpt = False, yes: YesOpt = False, cache: CacheOpt = None,
):
    """Run the full profile: [backup] -> platforms/cores -> ports -> ROMs."""
    ctx = _ctx(profile, os_, tf1, tf2, dry_run, yes, cache)
    ctx.header("apply")
    prof = ctx.profile
    if interactive:
        _choose_platforms(ctx)
        if prof.ports.sources:
            _choose_ports(ctx)
        if save:
            _save_profile(ctx, profile)

    def body(c: Ctx):
        try:
            if prof.backup.auto_before_apply:
                create_snapshot(c, list(prof.backup.categories), prof.backup.format, None,
                                prof.backup.roms_platforms, prof.backup.cores)
            if prof.platforms.cores and not c.confirm_stock_config("platform/core mapping"):
                _fail(UsageError("aborted by user"))
            notes = apply_platforms(c)
            todo = _install_ports(c, prof.ports.selected, None)
            rep = migrate_roms(c) if prof.roms.sources else None
        except UsageError as e:
            _fail(e)
        c.ops.render(console)
        console.rule(f"Summary - {c.os_mode.label}" + (" [DRY RUN]" if c.dry_run else ""))
        if rep:
            console.print(f"ROMs: {rep.counts}; per platform: {rep.per_platform}")
            if rep.missing_dirs:
                console.print(f"[yellow]No Library folder for {', '.join(sorted(rep.missing_dirs))}; "
                              "those ROMs were not copied.[/yellow]")
        for n in notes:
            console.print(f"[yellow]note:[/] {n}")
        if todo:
            console.print("\n[bold]Post-run checklist - add your own game data:[/bold]")
            for line in todo:
                console.print(f"  [ ] {line}")
        if c.dry_run:
            console.print("\n[yellow]Dry run only: nothing was written to the SD card(s).[/yellow]")
        elif is_interactive():
            console.print("\nSafely eject the card(s) before removing them.")
    _guarded(ctx, body, can_prompt=interactive)


@app.command("inspect")
def inspect_cmd(
    path: Annotated[Path, typer.Argument(help="Card root (e.g. E:\\) - read only, nothing is written to it")],
    out: Annotated[Optional[Path], typer.Option("--out", help="Also save the full report as JSON (to share)")] = None,
):
    """Report what is really on a card (folders, save files, cores, coremapping.json). Read-only."""
    import json as _json

    from .cardinspect import format_report, inspect_card
    try:
        rep = inspect_card(path)
    except FileNotFoundError as e:
        _fail(e)
    console.print(format_report(rep), markup=False, highlight=False)
    if out:
        out.write_text(_json.dumps(rep, indent=2), encoding="utf-8")
        console.print(f"\nFull report saved to {out} (folder names and counts only; no ROM file names).")


def _show_disk(label: str, path: Path, info, verdict) -> None:
    t = Table(show_header=False, box=None)
    t.add_row(f"{label}", f"{path}  ->  {info.id}: {info.model or 'unknown model'}, {human(info.size)}, "
                          f"bus {info.bus or '?'}, {'removable' if info.removable else 'not removable'}, "
                          f"fs {info.fs or '?'}")
    console.print(t)
    for w in verdict.warnings:
        console.print(f"  [yellow]warning:[/] {w}")
    for p in verdict.problems:
        console.print(f"  [red]refused:[/] {p}")


@app.command("check-card")
def check_card(path: Annotated[Path, typer.Argument(help="Card root, e.g. E:\\ or /media/me/CARD")]):
    """Read-only: report whether a path is on a removable microSD card the tool is willing to write to."""
    from .sdguard import GuardError, check_disk, lookup_disk
    try:
        info = lookup_disk(path)
    except GuardError as e:
        _fail(e)
    v = check_disk(info)
    _show_disk("Card", path, info, v)
    console.print("[green]OK: safe removable SD card.[/green]" if v.ok else "[red]NOT accepted for writing.[/red]")
    raise typer.Exit(0 if v.ok else 1)


@app.command("install-garlicos2")
def install_garlicos2_cmd(
    tf2: Annotated[Path, typer.Option("--tf2", help="GarlicOS card (formatted exFAT). Gets boot/ + init + rootfs")],
    init_script: Annotated[Path, typer.Option("--init-script", help="The `init` file from GarlicOS/init_template")],
    rootfs: Annotated[Path, typer.Option("--rootfs", help="GarlicOS armhf rootfs: folder, .zip/.tar* or .7z (needs 7-Zip)")],
    tf1: Annotated[Optional[Path], typer.Option("--tf1", help="Stock-OS card (only with --bootloader)")] = None,
    bootloader: Annotated[Optional[Path], typer.Option("--bootloader", help="Bootloader folder/archive for TF1")] = None,
    confirm_disk: Annotated[Optional[list[str]], typer.Option("--confirm-disk", help="Card size as shown (e.g. '29.7 GB'); repeat per card; skips the typed prompt")] = None,
    dry_run: DryOpt = False,
):
    """Install GarlicOS 2 by copying files onto SD cards you already formatted. No formatting, no disk images.

    Refuses anything that is not a removable microSD card. Previews first; you confirm by typing the card size."""
    from .install import InstallGuard, InstallPlan, install_garlicos2
    from .fsops import Ops
    from .sdguard import GuardError, check_disk, confirmation_matches, lookup_disk
    if bootloader and not tf1:
        console.print("[red]error:[/] --bootloader needs --tf1")
        raise typer.Exit(2)
    targets = [("TF2 (GarlicOS)", tf2)] + ([("TF1 (stock)", tf1)] if bootloader else [])
    infos = []
    for label, p in targets:
        try:
            info = lookup_disk(p)
        except GuardError as e:
            _fail(e)
        v = check_disk(info)
        _show_disk(label, p, info, v)
        if not v.ok:
            console.print(f"[red]Not writing: {label} is not a safe removable SD card.[/red]")
            raise typer.Exit(1)
        infos.append((label, info))
    if len(infos) == 2 and infos[0][1].id == infos[1][1].id:
        console.print("[red]error:[/] TF1 and TF2 are the same physical disk.")
        raise typer.Exit(1)
    if infos[0][1].fs.lower() != "exfat":
        console.print(f"[red]error:[/] the GarlicOS card must be formatted exFAT (it is {infos[0][1].fs or 'unknown'}). "
                      "Format it yourself first; this tool never formats disks.")
        raise typer.Exit(1)

    plan = InstallPlan(tf2=tf2, init_script=init_script, rootfs=rootfs, tf1=tf1 if bootloader else None,
                       bootloader=bootloader)
    guard = InstallGuard(tf2, plan.tf1)

    def run(dry: bool) -> list[str]:
        ops = Ops(resolver=guard, dry_run=dry)  # type: ignore[arg-type]
        try:
            notes = install_garlicos2(plan, ops, log=lambda m: console.print(m))
        except (UsageError, OSError) as e:
            _fail(e)
        ops.render(console)
        return notes

    console.rule("[bold yellow]Preview - nothing has been written yet")
    run(True)
    if dry_run or _state["dry_run"]:
        return
    if not confirm_disk and not is_interactive():
        console.print("[yellow]Preview only: re-run with --confirm-disk \"<size>\" to apply.[/yellow]")
        raise typer.Exit(2)
    for label, info in infos:
        if confirm_disk:
            ok = any(confirmation_matches(info, c) for c in confirm_disk)
        else:
            console.print()
            typed = Prompt.ask(f"Type the size of {label} as shown above ({human(info.size)}) to confirm", console=console)
            ok = confirmation_matches(info, typed)
        if not ok:
            console.print("Size did not match; nothing was written.")
            raise typer.Exit(1)
    console.rule("[bold green]Applying")
    for n in run(False):
        console.print(n)
    console.print("\nSafely eject the card(s) before removing them.")


@app.command()
def gui():
    """Open the guided step-by-step window (wizard)."""
    try:
        from .gui import launch
    except ImportError as e:  # Linux without python3-tk
        console.print(f"[red]The GUI needs Tkinter ({e}). On Debian/Ubuntu: sudo apt install python3-tk[/red]")
        raise typer.Exit(1)
    launch()


if __name__ == "__main__":
    app()
