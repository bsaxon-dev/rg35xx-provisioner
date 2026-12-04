"""microSD safeguard + GarlicOS 2 installer."""
import json
import zipfile

import pytest
from typer.testing import CliRunner

import rg35xx_provisioner.sdguard as sdg
from rg35xx_provisioner.cli import app
from rg35xx_provisioner.fsops import Ops
from rg35xx_provisioner.install import InstallGuard, InstallPlan, install_garlicos2
from rg35xx_provisioner.oslayout import SafetyError
from rg35xx_provisioner.sdguard import DiskInfo, GuardError, check_disk, confirmation_matches

GB = 1024 ** 3
r = CliRunner()


def disk(**kw):
    base = dict(id="Disk 3", model="Generic SD", size=32 * GB, bus="SD", removable=True, is_system=False, fs="exFAT")
    base.update(kw)
    return DiskInfo(**base)


# ------------------------------------------------------------------ rules
def test_sd_card_accepted():
    assert check_disk(disk()).ok


def test_usb_reader_accepted_with_warning():
    v = check_disk(disk(bus="USB"))
    assert v.ok and v.warnings


@pytest.mark.parametrize("kw", [
    dict(is_system=True),
    dict(bus="NVME", removable=False),
    dict(bus="SATA", removable=False),
    dict(bus="USB", removable=False),          # external hard drive
    dict(bus=""),
    dict(size=1 * GB),
    dict(size=2048 * GB),
])
def test_unsafe_disks_refused(kw):
    assert not check_disk(disk(**kw)).ok


def test_confirmation_is_size_ignoring_space_and_case():
    d = disk(size=int(29.7 * GB))
    assert confirmation_matches(d, "29.7gb") and confirmation_matches(d, " 29.7 GB ")
    assert not confirmation_matches(d, "32 GB") and not confirmation_matches(d, "")


# ------------------------------------------------------------------ OS lookups with canned output
def test_windows_lookup(tmp_path):
    out = json.dumps(dict(Number=3, Model="SD Reader", Size=32 * GB, Bus="USB", IsBoot=False, IsSystem=False,
                          DriveType="Removable", FS="exFAT"))
    info = sdg.lookup_disk(tmp_path, runner=lambda c: out, platform="windows") if tmp_path.drive else None
    if info is None:
        pytest.skip("needs a drive letter path")
    assert info.id == "Disk 3" and info.removable and info.fs == "exFAT" and not info.is_system


def test_windows_disk_zero_is_system(tmp_path):
    if not tmp_path.drive:
        pytest.skip("needs a drive letter path")
    out = json.dumps(dict(Number=0, Model="x", Size=32 * GB, Bus="SD", IsBoot=False, IsSystem=False,
                          DriveType="Removable", FS="exFAT"))
    assert sdg.lookup_disk(tmp_path, runner=lambda c: out, platform="windows").is_system


LSBLK = {"blockdevices": [
    {"name": "/dev/sda", "pkname": None, "type": "disk", "size": 500 * GB, "model": "SSD", "tran": "sata", "rm": False,
     "hotplug": False, "fstype": None, "mountpoints": [None],
     "children": [{"name": "/dev/sda1", "pkname": "/dev/sda", "type": "part", "size": 500 * GB, "model": None,
                   "tran": None, "rm": False, "hotplug": False, "fstype": "ext4", "mountpoints": ["/"]}]},
    {"name": "/dev/mmcblk0", "pkname": None, "type": "disk", "size": 32 * GB, "model": None, "tran": None, "rm": False,
     "hotplug": True, "fstype": None, "mountpoints": [None],
     "children": [{"name": "/dev/mmcblk0p1", "pkname": "/dev/mmcblk0", "type": "part", "size": 32 * GB, "model": None,
                   "tran": None, "rm": False, "hotplug": True, "fstype": "exfat", "mountpoints": ["/media/me/CARD"]}]},
]}


def linux_runner(source):
    def run(cmd):
        return source if cmd[0] == "findmnt" else json.dumps(LSBLK)
    return run


def test_linux_sd_card(tmp_path):
    info = sdg.lookup_disk(tmp_path, runner=linux_runner("/dev/mmcblk0p1\n"), platform="linux")
    assert info.id == "/dev/mmcblk0" and info.bus == "MMC" and info.removable and not info.is_system
    assert info.fs == "exfat" and check_disk(info).ok


def test_linux_root_disk_refused(tmp_path):
    info = sdg.lookup_disk(tmp_path, runner=linux_runner("/dev/sda1\n"), platform="linux")
    assert info.is_system and not check_disk(info).ok


def test_non_block_source_refused(tmp_path):
    with pytest.raises(GuardError):
        sdg.lookup_disk(tmp_path, runner=linux_runner("tmpfs\n"), platform="linux")


def test_require_sd_card_raises_for_system_disk(tmp_path):
    with pytest.raises(GuardError):
        sdg.require_sd_card(tmp_path, runner=linux_runner("/dev/sda1\n"), platform="linux")


# ------------------------------------------------------------------ installer
@pytest.fixture
def kit(tmp_path):
    tf2, tf1 = tmp_path / "tf2", tmp_path / "tf1"
    tf2.mkdir(), tf1.mkdir()
    init = tmp_path / "init"
    init.write_bytes(b"#!/bin/sh\r\necho hi\r\n")
    rootfs = tmp_path / "rootfs"
    rootfs.mkdir()
    (rootfs / "rootfs.f2fs").write_bytes(b"fs")
    return tmp_path, tf1, tf2, init, rootfs


def test_installer_copies_init_and_rootfs(kit):
    _, tf1, tf2, init, rootfs = kit
    ops = Ops(resolver=InstallGuard(tf2))
    install_garlicos2(InstallPlan(tf2, init, rootfs), ops, log=lambda m: None)
    assert (tf2 / "boot" / "rootfs.f2fs").read_bytes() == b"fs"
    assert (tf2 / "boot" / "init").read_bytes() == b"#!/bin/sh\necho hi\n"      # LF enforced


def test_installer_dry_run_writes_nothing(kit):
    _, tf1, tf2, init, rootfs = kit
    ops = Ops(resolver=InstallGuard(tf2), dry_run=True)
    install_garlicos2(InstallPlan(tf2, init, rootfs), ops, log=lambda m: None)
    assert not (tf2 / "boot").exists() and ops.actions


def test_installer_from_zip_with_wrapper(kit):
    tmp, tf1, tf2, init, _ = kit
    z = tmp / "rootfs.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("boot/rootfs.f2fs", b"zipfs")
    install_garlicos2(InstallPlan(tf2, init, z), Ops(resolver=InstallGuard(tf2)), log=lambda m: None)
    assert (tf2 / "boot" / "rootfs.f2fs").read_bytes() == b"zipfs"


def test_bootloader_goes_to_tf1(kit):
    tmp, tf1, tf2, init, rootfs = kit
    bl = tmp / "bl"
    (bl / "device-resources").mkdir(parents=True)
    (bl / "device-resources" / "a.bin").write_bytes(b"1")
    (bl / "dmenu.bin").write_bytes(b"2")
    install_garlicos2(InstallPlan(tf2, init, rootfs, tf1, bl), Ops(resolver=InstallGuard(tf2, tf1)), log=lambda m: None)
    assert (tf1 / "dmenu.bin").read_bytes() == b"2" and (tf1 / "device-resources" / "a.bin").exists()


def test_bootloader_with_unexpected_entries_rejected(kit):
    tmp, tf1, tf2, init, rootfs = kit
    bl = tmp / "bl"
    bl.mkdir()
    (bl / "dmenu.bin").write_bytes(b"2")
    (bl / "evil.txt").write_bytes(b"x")
    with pytest.raises(Exception, match="unexpected"):
        install_garlicos2(InstallPlan(tf2, init, rootfs, tf1, bl), Ops(resolver=InstallGuard(tf2, tf1)),
                          log=lambda m: None)
    assert not (tf1 / "evil.txt").exists()


def test_guard_blocks_everything_else(kit):
    _, tf1, tf2, *_ = kit
    g = InstallGuard(tf2, tf1)
    g.check_writable(tf2 / "boot" / "x")
    g.check_writable(tf1 / "dmenu.bin")
    for bad in (tf2 / "Library" / "x", tf2 / "x", tf1 / "Roms" / "x", tf1 / "boot" / "x", tf2.parent / "other"):
        with pytest.raises(SafetyError):
            g.check_writable(bad)


# ------------------------------------------------------------------ CLI
def patch_lookup(monkeypatch, info):
    monkeypatch.setattr(sdg, "lookup_disk", lambda p, *a, **k: info)


def install_args(kit, *extra):
    _, tf1, tf2, init, rootfs = kit
    return ["install-garlicos2", "--tf2", str(tf2), "--init-script", str(init), "--rootfs", str(rootfs), *extra]


def test_cli_refuses_system_disk(kit, monkeypatch):
    patch_lookup(monkeypatch, disk(is_system=True))
    res = r.invoke(app, install_args(kit, "--yes") if False else install_args(kit))
    assert res.exit_code == 1 and not (kit[2] / "boot").exists()


def test_cli_refuses_non_exfat(kit, monkeypatch):
    patch_lookup(monkeypatch, disk(fs="FAT32"))
    res = r.invoke(app, install_args(kit))
    assert res.exit_code == 1 and "exFAT" in res.output and not (kit[2] / "boot").exists()


def test_cli_preview_only_without_terminal(kit, monkeypatch):
    patch_lookup(monkeypatch, disk())
    res = r.invoke(app, install_args(kit))
    assert res.exit_code == 2 and "Preview" in res.output and not (kit[2] / "boot").exists()


def test_cli_wrong_size_writes_nothing(kit, monkeypatch):
    patch_lookup(monkeypatch, disk())
    res = r.invoke(app, install_args(kit, "--confirm-disk", "64 GB"))
    assert res.exit_code == 1 and not (kit[2] / "boot").exists()


def test_cli_correct_size_installs(kit, monkeypatch):
    patch_lookup(monkeypatch, disk())
    res = r.invoke(app, install_args(kit, "--confirm-disk", "32 GB"))
    assert res.exit_code == 0, res.output
    assert (kit[2] / "boot" / "rootfs.f2fs").exists() and (kit[2] / "boot" / "init").exists()


def test_cli_dry_run_writes_nothing(kit, monkeypatch):
    patch_lookup(monkeypatch, disk())
    res = r.invoke(app, ["--dry-run", *install_args(kit)])
    assert res.exit_code == 0 and not (kit[2] / "boot").exists()
