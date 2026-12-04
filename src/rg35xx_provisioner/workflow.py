"""UI-independent job runner used by the GUI (the CLI composes the same building blocks)."""
from __future__ import annotations

from dataclasses import dataclass, field

from .backup import create_snapshot, restore_snapshot
from .context import Ctx, UsageError
from .fsops import Action
from .platforms import apply_platforms
from .ports import effective_arch, install_port, load_catalog
from .roms import RomReport, migrate_roms

STEP_ORDER = ("backup", "platforms", "ports", "roms")


@dataclass
class Job:
    mode: str = "provision"                    # provision | backup | restore
    steps: set[str] = field(default_factory=lambda: set(STEP_ORDER))
    snapshot: str = ""
    restore_categories: list[str] | None = None
    restore_collision: str = "overwrite-newer"


@dataclass
class RunResult:
    notes: list[str] = field(default_factory=list)
    checklist: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    snapshot: str | None = None
    roms: RomReport | None = None
    restore_counts: dict[str, int] | None = None
    actions: list[Action] = field(default_factory=list)   # every filesystem change planned (dry run) or made


def run_job(ctx: Ctx, job: Job) -> RunResult:
    res = RunResult()
    c = ctx.console
    prof = ctx.profile
    if job.mode == "restore":
        res.restore_counts = restore_snapshot(ctx, job.snapshot, job.restore_categories, job.restore_collision)
        ctx.ops.render(c)
        c.print(f"Restore summary: {res.restore_counts}")
        res.actions = list(ctx.ops.actions)
        return res

    steps = {"backup"} if job.mode == "backup" else job.steps
    if "backup" in steps:
        c.rule("Backup")
        snap = create_snapshot(ctx, list(prof.backup.categories), prof.backup.format, None,
                               prof.backup.roms_platforms, prof.backup.cores)
        res.snapshot = str(snap) if snap else None
    if "platforms" in steps:
        c.rule("Platforms and cores")
        res.notes += apply_platforms(ctx)
    if "ports" in steps:
        c.rule("Ports")
        res.checklist += _install_ports(ctx, res)
    if "roms" in steps:
        c.rule("ROMs")
        if not prof.roms.sources:
            c.print("[yellow]no ROM folders configured[/yellow]")
        else:
            res.roms = migrate_roms(ctx)
            c.print(f"ROMs: {res.roms.counts}; per platform: {res.roms.per_platform}")
            if res.roms.missing_dirs:
                res.notes.append("No Library folder for: " + ", ".join(sorted(res.roms.missing_dirs)) +
                                 ". GarlicOS 2 creates system folders itself; those ROMs were not copied.")
            if res.roms.unmatched:
                res.notes.append(f"{len(res.roms.unmatched)} ROM file(s) with an ambiguous extension (e.g. .zip) were "
                                 "outside a platform-named folder and were skipped.")
    c.rule("Changes")
    ctx.ops.render(c)
    res.actions = list(ctx.ops.actions)
    return res


def _install_ports(ctx: Ctx, res: RunResult) -> list[str]:
    todo: list[str] = []
    wanted = ctx.profile.ports.selected
    if not wanted:
        ctx.console.print("[yellow]no ports selected[/yellow]")
        return todo
    cat = {p.id: p for p in load_catalog(ctx)}
    arch = effective_arch(ctx)
    for pid in wanted:
        p = cat.get(pid)
        if p is None:
            res.errors.append(f"unknown port '{pid}'")
            continue
        if not p.supports(ctx.os_mode, arch):
            res.errors.append(f"skipped {pid}: not built for {ctx.os_mode.value}/{arch}")
            continue
        try:
            todo += install_port(ctx, p)
            ctx.console.print(f"[green]ok[/green] {pid}")
        except Exception as e:  # keep going; report at the end
            res.errors.append(f"{pid}: {e}")
    return todo


__all__ = ["Job", "RunResult", "run_job", "UsageError"]
