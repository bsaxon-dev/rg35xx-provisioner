"""Interactive checklists/pickers. Parsing is pure so it can be unit-tested; prompting goes through Rich."""
from __future__ import annotations

from rich.console import Console
from rich.prompt import Prompt

from .backup import available_cores, available_platforms
from .context import Ctx
from .models import CATEGORIES
from .oslayout import PLATFORMS, OSMode
from .ports import Port


def parse_selection(raw: str, n: int) -> list[int] | None:
    """'1,3-5' -> [0,2,3,4] (0-based). 'all' -> every index, 'none' -> []. Blank -> None (use default).
    Raises ValueError on out-of-range or malformed input."""
    raw = raw.strip().lower()
    if not raw:
        return None
    if raw == "all":
        return list(range(n))
    if raw == "none":
        return []
    out: list[int] = []
    for part in raw.replace(" ", "").split(","):
        if not part:
            continue
        lo, sep, hi = part.partition("-")
        if not lo.isdigit() or (sep and not hi.isdigit()):
            raise ValueError(f"not a number or range: {part!r}")
        a, b = int(lo), int(hi) if sep else int(lo)
        if a < 1 or b > n or a > b:
            raise ValueError(f"{part!r} is outside 1-{n}")
        out += [i for i in range(a - 1, b) if i not in out]
    return out


def select_multi(console: Console, label: str, options: list[str], default: list[str] | None = None,
                 descriptions: dict[str, str] | None = None) -> list[str]:
    """Numbered checklist. Blank keeps the default; re-asks on bad input."""
    default = [d for d in (default or []) if d in options]
    if not options:
        console.print(f"[yellow]{label}: nothing to choose from[/yellow]")
        return []
    console.print(f"\n[bold]{label}[/bold]")
    for i, o in enumerate(options, 1):
        mark = "[green]x[/green]" if o in default else " "
        desc = f"  [dim]{descriptions[o]}[/dim]" if descriptions and o in descriptions else ""
        console.print(f"  [{mark}] [cyan]{i:>2}[/cyan] {o}{desc}")
    while True:
        raw = Prompt.ask("Numbers/ranges (1,3-5), 'all', 'none', blank = keep ticked", default="", console=console)
        try:
            idx = parse_selection(raw, len(options))
        except ValueError as e:
            console.print(f"[red]{e}[/red]")
            continue
        return list(default) if idx is None else [options[i] for i in idx]


def select_one(console: Console, label: str, options: list[str], default: str | None = None) -> str | None:
    """Pick one option; blank keeps default (may be None = skip)."""
    console.print(f"\n[bold]{label}[/bold]")
    for i, o in enumerate(options, 1):
        console.print(f"  [cyan]{i:>2}[/cyan] {o}{'  [dim](current)[/dim]' if o == default else ''}")
    while True:
        raw = Prompt.ask("Number, blank = keep/skip", default="", console=console).strip()
        if not raw:
            return default
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1]
        console.print(f"[red]enter a number 1-{len(options)}[/red]")


# ------------------------------------------------------------------ concrete pickers
def pick_backup(ctx: Ctx, categories: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Categories, then per-platform (roms) and per-core (cores) selection from what is on the card."""
    c = ctx.console
    cats = select_multi(c, "Backup categories", list(CATEGORIES), categories)
    platforms: list[str] = []
    cores: list[str] = []
    if "roms" in cats:
        avail = available_platforms(ctx.resolver)
        platforms = select_multi(c, "ROM platforms to back up (none/all = every platform)", avail,
                                 ctx.profile.backup.roms_platforms or avail)
        if set(platforms) == set(avail):
            platforms = []  # empty means "all"
    if "cores" in cats:
        avail = available_cores(ctx.resolver)
        cores = select_multi(c, "Cores/emulators to back up (all = every core)", avail,
                             ctx.profile.backup.cores or avail)
        if set(cores) == set(avail):
            cores = []
    return cats, platforms, cores


def pick_platforms(ctx: Ctx) -> tuple[list[str], dict[str, str]]:
    """Enabled platforms, then (GarlicOS only) a core per enabled platform from the cores on the card."""
    c = ctx.console
    present = set(available_platforms(ctx.resolver)) & set(PLATFORMS)
    default = ctx.profile.platforms.enabled or sorted(present)
    labels = {code: p.name for code, p in PLATFORMS.items()}
    enabled = select_multi(c, "Platforms to enable", list(PLATFORMS), default, labels)
    cores = dict(ctx.profile.platforms.cores)
    if ctx.resolver.layout.coremapping is None:
        if enabled:
            c.print(f"[dim]{ctx.os_mode.label} has no known editable core mapping; core selection skipped.[/dim]")
        return enabled, cores
    avail = available_cores(ctx.resolver)
    if not avail:
        c.print("[yellow]No cores found on TF1; skipping core selection.[/yellow]")
        return enabled, cores
    for code in enabled:
        choice = select_one(c, f"Core for {code} ({PLATFORMS[code].name})", avail, cores.get(code))
        if choice:
            cores[code] = choice
    return enabled, {k: v for k, v in cores.items() if k in enabled}


def pick_ports(ctx: Ctx, ports: list[Port], selected: list[str]) -> list[str]:
    c = ctx.console
    if not ports:
        c.print("[yellow]No compatible ports to choose from.[/yellow]")
        return []
    labels = {}
    for p in ports:
        tag = f"[magenta]{p.os[0]} only[/]" if p.os_specific else (", ".join(p.os) or "any OS")
        labels[p.id] = f"{p.name or p.id} {p.version} - {tag}".strip()
    return select_multi(c, f"Ports for {ctx.os_mode.value}", [p.id for p in ports], selected, labels)
