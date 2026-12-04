"""Removable-drive detection and OS-marker validation; interactive OS prompt."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from rich.console import Console
from rich.prompt import IntPrompt

from .oslayout import GARLICOS, LAYOUTS, OSMode, ci_child


@dataclass
class Drive:
    path: Path
    label: str = ""
    removable: bool = True
    guess: OSMode | None = None


def _has(root: Path, name: str) -> bool:
    return ci_child(root, name).exists()


def guess_os(root: Path) -> OSMode | None:
    """GarlicOS is identifiable by CFW/ (+retroarch/config); anything else with Roms/ is treated as stock."""
    cfw = ci_child(root, "CFW")
    if cfw.is_dir() and (_has(cfw, "retroarch") or _has(cfw, "config")):
        return OSMode.GARLICOS
    boot = ci_child(root, "boot")
    if _has(root, "Library") and (_has(root, "RetroArch") or not _has(root, "Roms") or (boot.is_dir() and _has(boot, "rootfs.f2fs"))):
        return OSMode.GARLICOS2  # Library/ instead of Roms/, boot/rootfs.f2fs: GarlicOS 2
    if _has(root, "Roms") or _has(root, "BIOS"):
        return OSMode.STOCK
    return None


def list_drives() -> list[Drive]:
    drives: list[Drive] = []
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        mask = kernel32.GetLogicalDrives()
        for i in range(26):
            if not mask & (1 << i):
                continue
            letter = f"{chr(65 + i)}:\\"
            dtype = kernel32.GetDriveTypeW(letter)  # 2 = removable, 3 = fixed
            if dtype not in (2, 3) or letter.upper() == os.environ.get("SystemDrive", "C:").upper() + "\\":
                continue
            p = Path(letter)
            g = guess_os(p) if p.exists() else None
            if dtype == 2 or g is not None:
                drives.append(Drive(p, letter, dtype == 2, g))
    else:
        user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        bases = [Path("/media") / user, Path("/run/media") / user, Path("/media"), Path("/mnt")]
        seen: set[Path] = set()
        for base in bases:
            if base.is_dir():
                for child in sorted(base.iterdir()):
                    if child.is_dir() and child not in seen and os.path.ismount(child):
                        seen.add(child)
                        drives.append(Drive(child, child.name, True, guess_os(child)))
    return drives


@dataclass
class Validation:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    found: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_card(os_mode: OSMode, root: Path, role: str, dual: bool = False) -> Validation:
    """role: 'tf1' (OS/system card) or 'tf2' (data card). dual: a second card is in use."""
    v = Validation()
    if not root.exists():
        v.errors.append(f"{role.upper()} path does not exist: {root}")
        return v
    lay = LAYOUTS[os_mode]
    wanted = lay.system_markers if role == "tf1" else lay.data_markers
    # GarlicOS 2 two-card: TF1 is the untouched stock card holding the bootloader files.
    stock_boot_card = os_mode is OSMode.GARLICOS2 and role == "tf1" and dual
    if stock_boot_card:
        wanted = ("dmenu", "device-resources")
    for m in wanted:
        if m == "Saves":
            hit = any(ci_child(root, s).exists() for s in lay.saves)
        else:
            hit = _has(root, m)
        (v.found if hit else v.warnings).append(m if hit else f"{role.upper()}: expected '{m}/' not found")
    if os_mode is OSMode.GARLICOS2 and not stock_boot_card:
        # BIOS lives in RetroArch/system (official) or BIOS/ (third-party guide): accept either.
        for m in ("RetroArch", "BIOS"):
            if _has(root, m):
                v.found.append(m)
        if not _has(root, "RetroArch") and not _has(root, "BIOS"):
            v.warnings.append(f"{role.upper()}: expected 'RetroArch/' (or 'BIOS/') not found - "
                              "GarlicOS 2 creates it on first boot")
    if os_mode is OSMode.GARLICOS and role == "tf1":
        cfw = ci_child(root, "CFW")
        for sub in ("retroarch", "config", "lang", "skin"):
            if cfw.is_dir() and not _has(cfw, sub):
                v.warnings.append(f"TF1: CFW/{sub}/ not found")
    detected = guess_os(root)
    if stock_boot_card and detected is OSMode.STOCK:
        detected = os_mode  # the stock card is expected here
    if detected and detected is not os_mode:
        v.warnings.append(
            f"{role.upper()} looks like {detected.value} but you selected {os_mode.value}. "
            "Double-check the OS choice before writing to this card."
        )
    if not v.found and detected is None:
        v.warnings.append(f"{role.upper()} ({root}) has no recognisable layout - is this the right card?")
    return v


def prompt_os(console: Console) -> OSMode:
    console.print("\n[bold]Which firmware are you provisioning for?[/bold]")
    console.print("  [cyan]1[/cyan]  GarlicOS 1 (original RG35XX: CFW/Roms layout)")
    console.print("  [cyan]2[/cyan]  Stock OS (Anbernic Stock Firmware)")
    console.print("  [cyan]3[/cyan]  GarlicOS 2 (RG35XX Plus/H/SP: Library layout)")
    choice = IntPrompt.ask("Choice", choices=["1", "2", "3"], console=console)
    return {1: OSMode.GARLICOS, 2: OSMode.STOCK, 3: OSMode.GARLICOS2}[choice]


def is_interactive() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()
