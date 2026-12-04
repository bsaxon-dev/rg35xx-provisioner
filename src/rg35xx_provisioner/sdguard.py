"""Safeguard: only ever write to a removable microSD card.

`lookup_disk(path)` asks the OS which physical disk a card path (drive letter / mount point) lives on, and
`check_disk(info)` applies the rules. Anything that cannot be positively identified as a removable SD/MMC
card (or a removable USB card reader) is refused. The OS queries go through an injectable `runner`
so the rules can be tested without hardware.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .fsops import human

GiB = 1024 ** 3
MIN_SIZE = 2 * GiB          # smaller than any real card
MAX_SIZE = 1024 * GiB       # 1 TiB: larger than any microSD in practice, so big data drives are refused

SD_BUSES = {"SD", "MMC", "SDIO", "SDMMC"}
USB_BUSES = {"USB"}          # SD cards in a USB reader show up as USB; allowed only if the volume is removable
SYSTEM_MOUNTS = {"/", "/boot", "/boot/efi", "/home", "/usr", "/var", "/etc", "[SWAP]"}


class GuardError(Exception):
    """The target is not a safe removable SD card."""


@dataclass(frozen=True)
class DiskInfo:
    id: str                       # "Disk 3" or "/dev/sdb"
    model: str
    size: int                     # bytes
    bus: str                      # SD | MMC | USB | SATA | NVME | ...  (upper case, "" if unknown)
    removable: bool               # the volume/disk is flagged removable by the OS
    is_system: bool               # holds the running OS, a boot volume, swap, or is disk 0
    fs: str = ""                  # filesystem of the volume the path is on ("exFAT", "FAT32", ...)
    mounts: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Verdict:
    problems: tuple[str, ...]      # non-empty = refuse
    warnings: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.problems


def check_disk(d: DiskInfo) -> Verdict:
    """Apply the safety rules. Every rule must pass."""
    problems: list[str] = []
    warnings: list[str] = []
    bus = d.bus.upper()
    if d.is_system:
        problems.append("this disk holds the running system, a boot volume or swap (or is disk 0)")
    if bus in SD_BUSES:
        pass
    elif bus in USB_BUSES:
        if not d.removable:
            problems.append("a USB disk that Windows/Linux does not report as removable (looks like an external drive)")
        else:
            warnings.append("connected through USB: this is accepted for SD card readers, but a USB flash drive "
                            "looks the same to the OS, so double-check the model and size")
    else:
        problems.append(f"bus type {d.bus or 'unknown'!r} is not an SD/MMC card or a removable USB card reader")
    if not d.removable and bus in SD_BUSES:
        warnings.append("the OS does not flag this SD/MMC disk as removable")
    if d.size < MIN_SIZE:
        problems.append(f"size {human(d.size)} is below the {human(MIN_SIZE)} minimum")
    elif d.size > MAX_SIZE:
        problems.append(f"size {human(d.size)} is above the {human(MAX_SIZE)} maximum for a microSD card")
    return Verdict(tuple(problems), tuple(warnings))


def expected_confirmation(d: DiskInfo) -> str:
    """What the user must type to confirm: the disk size, spaces/case ignored."""
    return human(d.size)


def confirmation_matches(d: DiskInfo, typed: str | None) -> bool:
    """Case/space-insensitive; "32 GB" matches "32.0 GB"."""
    def parse(s: str):
        m = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([a-z]*)\s*", (s or "").lower())
        return (round(float(m.group(1)), 1), m.group(2)) if m else None
    want, got = parse(expected_confirmation(d)), parse(typed or "")
    return want is not None and got is not None and want == got


# --------------------------------------------------------------------------- OS lookups
Runner = Callable[[list[str]], str]


def _run(cmd: list[str]) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise GuardError(f"{cmd[0]} failed: {(r.stderr or r.stdout).strip()[:200]}")
    return r.stdout


_PS = r"""
$ErrorActionPreference='Stop'
$p = Get-Partition -DriveLetter '{letter}'
$d = Get-Disk -Number $p.DiskNumber
$v = Get-Volume -DriveLetter '{letter}'
[pscustomobject]@{{
  Number=$d.Number; Model=[string]$d.FriendlyName; Size=[int64]$d.Size; Bus=[string]$d.BusType;
  IsBoot=[bool]$d.IsBoot; IsSystem=[bool]$d.IsSystem; DriveType=[string]$v.DriveType; FS=[string]$v.FileSystem
}} | ConvertTo-Json -Compress
"""


def _lookup_windows(path: Path, runner: Runner) -> DiskInfo:
    drive = os.path.splitdrive(str(path.resolve()))[0]
    if len(drive) != 2 or drive[1] != ":":
        raise GuardError(f"{path} is not on a drive letter (network/UNC paths are refused)")
    out = runner(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS.format(letter=drive[0].upper())])
    j = json.loads(out)
    return DiskInfo(
        id=f"Disk {j['Number']}", model=(j.get("Model") or "").strip(), size=int(j["Size"]),
        bus=(j.get("Bus") or "").upper(), removable=(j.get("DriveType") or "").lower() == "removable",
        is_system=bool(j.get("IsBoot") or j.get("IsSystem") or int(j["Number"]) == 0),
        fs=j.get("FS") or "", mounts=(drive + "\\",),
    )


def _lookup_linux(path: Path, runner: Runner) -> DiskInfo:
    src = runner(["findmnt", "-n", "-o", "SOURCE", "--target", str(path.resolve())]).strip().splitlines()
    if not src or not src[0].startswith("/dev/"):
        raise GuardError(f"{path} is not on a block device ({src[0] if src else 'unknown'})")
    part = src[0]
    cols = "NAME,PKNAME,TYPE,SIZE,MODEL,TRAN,RM,HOTPLUG,FSTYPE,MOUNTPOINTS"
    nodes = json.loads(runner(["lsblk", "-J", "-b", "-p", "-o", cols]))["blockdevices"]

    def walk(ns, parent=None):
        for n in ns:
            yield n, parent
            yield from walk(n.get("children") or [], n)

    by_name = {n["name"]: (n, par) for n, par in walk(nodes)}
    if part not in by_name:
        raise GuardError(f"cannot find {part} in lsblk output")
    node, _ = by_name[part]
    disk = node
    while disk.get("type") != "disk":
        parent = by_name[disk["name"]][1]
        if parent is None:
            raise GuardError(f"cannot find the parent disk of {part}")
        disk = parent
    mounts: list[str] = []
    for n, _p in walk([disk]):
        mounts += [m for m in (n.get("mountpoints") or []) if m]
    is_rm = str(disk.get("rm")) in ("1", "True", "true") or str(disk.get("hotplug")) in ("1", "True", "true")
    tran = (disk.get("tran") or "").upper()
    bus = "MMC" if "/mmcblk" in disk["name"] else tran
    return DiskInfo(
        id=disk["name"], model=(disk.get("model") or "").strip(), size=int(disk["size"]), bus=bus,
        removable=is_rm, is_system=any(m in SYSTEM_MOUNTS for m in mounts),
        fs=node.get("fstype") or "", mounts=tuple(mounts),
    )


def lookup_disk(path: Path | str, runner: Runner | None = None, platform: str | None = None) -> DiskInfo:
    """Identify the physical disk behind `path`. Raises GuardError if it cannot be determined."""
    path = Path(path)
    if not path.exists():
        raise GuardError(f"{path} does not exist")
    runner = runner or _run
    plat = platform or ("windows" if os.name == "nt" else "linux")
    try:
        return _lookup_windows(path, runner) if plat == "windows" else _lookup_linux(path, runner)
    except GuardError:
        raise
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as e:
        raise GuardError(f"could not identify the disk for {path}: {e}") from e


def require_sd_card(path: Path | str, runner: Runner | None = None, platform: str | None = None) -> DiskInfo:
    """Return the DiskInfo if `path` is on a safe removable SD card, else raise GuardError."""
    info = lookup_disk(path, runner, platform)
    v = check_disk(info)
    if not v.ok:
        raise GuardError(f"{path} ({info.id}, {info.model or 'unknown model'}, {human(info.size)}) refused: "
                         + "; ".join(v.problems))
    return info
