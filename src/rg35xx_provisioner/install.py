"""GarlicOS 2 installer (file copy, no raw disk writes).

Per the official GarlicOS repos: the OS card (TF2) is exFAT with a `boot/` folder holding the init script and
the rootfs; the optional bootloader (`device-resources/` + `dmenu.bin`) is extracted onto the stock-OS card (TF1).
You supply the files; nothing is downloaded and no disk is formatted or imaged. Every write goes through
`InstallGuard`, which allows only `<TF2>/boot/**` and, on TF1, those two bootloader names.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .context import UsageError
from .fsops import Ops
from .oslayout import SafetyError
from .ports import extract_archive

BOOTLOADER_TOP = frozenset({"device-resources", "dmenu.bin"})
TAR_OR_ZIP = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".tar.zst")


def _norm(p: Path) -> str:
    return os.path.normcase(str(p.resolve()))


class InstallGuard:
    """Duck-typed stand-in for `Resolver` in `Ops`: the only places the installer may write."""

    def __init__(self, tf2: Path, tf1: Path | None = None):
        self.tf2, self.tf1 = tf2, tf1

    def check_writable(self, p: Path) -> None:
        t = _norm(p)
        boot = _norm(self.tf2 / "boot")
        if t == boot or t.startswith(boot + os.sep):
            return
        if self.tf1 is not None:
            root = _norm(self.tf1)
            if t.startswith(root + os.sep):
                top = t[len(root) + 1:].split(os.sep)[0]
                if top in BOOTLOADER_TOP:
                    return
        raise SafetyError(f"installer refuses to write outside TF2/boot or the TF1 bootloader files: {p}")


@dataclass
class InstallPlan:
    tf2: Path
    init_script: Path
    rootfs: Path                 # folder, archive (.zip/.tar*/.7z) or a single rootfs file
    tf1: Path | None = None
    bootloader: Path | None = None   # folder or archive


def _find_7z() -> str | None:
    for n in ("7z", "7zz", "7za"):
        if shutil.which(n):
            return n
    for p in (r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"):
        if Path(p).exists():
            return p
    return None


def _stage(src: Path, work: Path, label: str) -> Path:
    """Return a folder with the contents of `src` (a folder is used as is; archives are extracted to `work`)."""
    if not src.exists():
        raise UsageError(f"{label} not found: {src}")
    if src.is_dir():
        return src
    name = src.name.lower()
    dest = work / label
    if name.endswith(TAR_OR_ZIP):
        extract_archive(src, dest)
    elif name.endswith(".7z"):
        exe = _find_7z()
        if not exe:
            raise UsageError(f"{label} is a .7z archive but 7-Zip was not found. Extract it yourself and pass the "
                             "extracted folder instead.")
        dest.mkdir(parents=True, exist_ok=True)
        r = subprocess.run([exe, "x", "-y", f"-o{dest}", str(src)], capture_output=True, text=True)
        if r.returncode != 0:
            raise UsageError(f"7-Zip failed on {src.name}: {(r.stderr or r.stdout).strip()[:200]}")
    else:
        dest.mkdir(parents=True, exist_ok=True)       # a single file (e.g. rootfs.f2fs)
        shutil.copy2(src, dest / src.name)
    return dest


def _unwrap(root: Path, wrapper: str | None = None) -> Path:
    """If the archive holds one wrapper folder (optionally named `wrapper`), step into it."""
    kids = [k for k in root.iterdir() if k.name != "__MACOSX"]
    if len(kids) == 1 and kids[0].is_dir() and (wrapper is None or kids[0].name.lower() == wrapper):
        return kids[0]
    return root


def install_garlicos2(plan: InstallPlan, ops: Ops, log=print) -> list[str]:
    """Plan/perform the install through `ops` (set ops.dry_run for a preview). Returns notes for the user."""
    notes: list[str] = []
    if not plan.init_script.is_file():
        raise UsageError(f"init script not found: {plan.init_script}")
    if plan.bootloader and not plan.tf1:
        raise UsageError("--bootloader needs --tf1 (the stock-OS card the bootloader goes onto)")
    with tempfile.TemporaryDirectory(prefix="rg35xx-install-") as tmp:
        work = Path(tmp)
        rootfs = _unwrap(_stage(plan.rootfs, work, "rootfs"), "boot")
        boot = plan.tf2 / "boot"
        log("[1/3] TF2 boot folder, init script")
        ops.mkdir(boot)
        ops.copy_file(plan.init_script, boot / "init", policy="overwrite-newer", enforce_lf=True)
        log("[2/3] rootfs into TF2/boot")
        counts = ops.copy_tree(rootfs, boot, policy="skip")
        notes.append(f"rootfs: {counts['copied']} copied, {counts['skipped']} already present")
        if plan.bootloader:
            bl = _unwrap(_stage(plan.bootloader, work, "bootloader"))
            extra = sorted(k.name for k in bl.iterdir() if k.name.lower() not in BOOTLOADER_TOP)
            if extra:
                raise UsageError("bootloader archive has unexpected top-level entries "
                                 f"{extra}; expected only {sorted(BOOTLOADER_TOP)}")
            log("[3/3] bootloader onto TF1")
            counts = ops.copy_tree(bl, plan.tf1, policy="checksum")
            notes.append(f"bootloader: {counts['copied']} copied, {counts['overwritten']} replaced, "
                         f"{counts['skipped']} unchanged")
        else:
            log("[3/3] bootloader: not requested")
    notes.append("First boot of GarlicOS creates RetroArch/ and Library/ on the card; ROMs, BIOS and ports "
                 "can then be added with the other commands.")
    return notes
