"""GarlicOS 2 (RG35XX Plus/H/SP): boot/, Library/<system>, BIOS/ on the GarlicOS card."""
import json

import pytest
from typer.testing import CliRunner

from rg35xx_provisioner.backup import create_snapshot, restore_snapshot
from rg35xx_provisioner.cli import app
from rg35xx_provisioner.detect import guess_os, validate_card
from rg35xx_provisioner.oslayout import OSMode, Resolver, SafetyError, default_arch, resolve_platform_name
from rg35xx_provisioner.platforms import apply_platforms
from rg35xx_provisioner.roms import migrate_roms

r = CliRunner()


@pytest.fixture
def g2(tmp_path):
    """GarlicOS 2 card after first boot: system folders named as the firmware names them."""
    c = tmp_path / "g2card"
    for d in ("boot", "Library/Game Boy Advance", "Library/SNES", "BIOS"):
        (c / d).mkdir(parents=True)
    (c / "boot/rootfs.f2fs").write_bytes(b"fs")
    (c / "boot/init").write_bytes(b"init")
    (c / "Library/Game Boy Advance/zelda.gba").write_bytes(b"rom")
    (c / "Library/Game Boy Advance/zelda.srm").write_bytes(b"save")
    (c / "Library/Game Boy Advance/zelda.state1").write_bytes(b"state")
    (c / "BIOS/gba_bios.bin").write_bytes(b"bios")
    return c


@pytest.fixture
def stock_boot_card(tmp_path):
    c = tmp_path / "stockcard"
    for d in ("device-resources", "Roms"):
        (c / d).mkdir(parents=True)
    (c / "dmenu").write_bytes(b"x")
    (c / "Copying").write_bytes(b"x")
    return c


def test_detection_and_label(g2, garlic1, stock1):
    assert guess_os(g2) is OSMode.GARLICOS2
    assert guess_os(garlic1) is OSMode.GARLICOS and guess_os(stock1) is OSMode.STOCK
    assert "Plus" in OSMode.GARLICOS2.label


def test_folder_names_with_spaces_resolve():
    assert resolve_platform_name("Game Boy Advance") == "GBA"
    assert resolve_platform_name("SNES") == "SFC"
    assert resolve_platform_name("Sega Mega Drive") == "MD" or resolve_platform_name("Mega Drive") == "MD"


def test_validate_single_and_dual(g2, stock_boot_card):
    v = validate_card(OSMode.GARLICOS2, g2, "tf2", dual=True)
    assert not v.warnings and set(v.found) == {"boot", "Library", "BIOS"}
    v1 = validate_card(OSMode.GARLICOS2, stock_boot_card, "tf1", dual=True)
    assert not any("looks like" in w for w in v1.warnings)         # the stock card is expected as TF1
    assert {"dmenu", "device-resources"} <= set(v1.found)
    wrong = validate_card(OSMode.GARLICOS, g2, "tf1")
    assert any("looks like garlicos2" in w for w in wrong.warnings)


def test_guard_protects_boot_and_stock_card(mk_ctx, g2, stock_boot_card):
    ctx = mk_ctx("garlicos2", stock_boot_card, g2)
    for bad in (g2 / "boot/init", g2 / "boot/new", g2 / "CFW/x", stock_boot_card / "dmenu",
                stock_boot_card / "Roms/x.gba", g2 / "notallowed.txt"):
        with pytest.raises(SafetyError):
            ctx.ops.write_bytes(bad, b"x")
    ctx.ops.write_bytes(g2 / "Library/SNES/ok.sfc", b"x")
    ctx.ops.write_bytes(g2 / "BIOS/ok.bin", b"x")


def test_roms_route_to_existing_library_folders_only(mk_ctx, g2, stock_boot_card, rom_src):
    ctx = mk_ctx("garlicos2", stock_boot_card, g2)
    rep = migrate_roms(ctx, [rom_src])
    assert (g2 / "Library/Game Boy Advance/game.gba").exists()
    assert (g2 / "Library/SNES/mario.sfc").exists()
    assert rep.missing_dirs == {"FC"}                              # no NES folder: not invented
    assert not (g2 / "Library/FC").exists() and not (g2 / "Roms").exists()


def test_platforms_does_not_create_unknown_folders(mk_ctx, g2):
    ctx = mk_ctx("garlicos2", g2)
    ctx.profile.platforms.enabled = ["GBA", "FC"]
    ctx.profile.platforms.cores = {"GBA": "x_libretro.so"}
    notes = apply_platforms(ctx)
    assert not (g2 / "Library/FC").exists()
    assert any("FC" in n and "creates system folders" in n for n in notes)
    assert any("no known editable core mapping" in n for n in notes)


def test_backup_saves_found_beside_games_and_unsupported_warned(mk_ctx, g2, tmp_path):
    ctx = mk_ctx("garlicos2", g2)
    snap = create_snapshot(ctx, ["saves", "roms", "configs", "cores"], "dir", tmp_path / "bk")
    m = json.loads((snap / "manifest.json").read_text())
    by_cat = {}
    for f in m["files"]:
        by_cat.setdefault(f["category"], set()).add(f["rel"])
    assert by_cat["saves"] == {"Library/Game Boy Advance/zelda.srm", "Library/Game Boy Advance/zelda.state1"}
    assert by_cat["roms"] == {"Library/Game Boy Advance/zelda.gba"}      # saves not duplicated under roms
    assert "configs" not in by_cat and "cores" not in by_cat
    out = ctx.console.file.getvalue()
    assert "'configs' is not supported for garlicos2" in out


def test_backup_restore_roundtrip(mk_ctx, g2, tmp_path):
    ctx = mk_ctx("garlicos2", g2)
    snap = create_snapshot(ctx, ["saves", "bios"], "zip", tmp_path / "bk")
    (g2 / "Library/Game Boy Advance/zelda.srm").unlink()
    (g2 / "BIOS/gba_bios.bin").unlink()
    restore_snapshot(ctx, str(snap))
    assert (g2 / "Library/Game Boy Advance/zelda.srm").read_bytes() == b"save"
    assert (g2 / "BIOS/gba_bios.bin").exists()


def test_restore_refuses_garlicos1_snapshot(mk_ctx, g2, garlic1, tmp_path):
    from rg35xx_provisioner.context import UsageError
    snap = create_snapshot(mk_ctx("garlicos", garlic1), ["saves"], "dir", tmp_path / "bk")
    with pytest.raises(UsageError, match="across firmware"):
        restore_snapshot(mk_ctx("garlicos2", g2), str(snap))


def test_ports_need_existing_ports_folder(mk_ctx, g2, port_zip, monkeypatch):
    import rg35xx_provisioner.ports as ports
    from rg35xx_provisioner.context import UsageError
    monkeypatch.setattr(ports, "download", lambda c, p, client=None: port_zip)
    ctx = mk_ctx("garlicos2", g2)
    with pytest.raises(UsageError, match="no PORTS folder"):
        ports.install_port(ctx, ports.Port(id="p", url="x"))


def test_port_compat_is_per_firmware_and_arch_is_not_guessed(mk_ctx, g2):
    from rg35xx_provisioner.ports import Port, effective_arch
    assert default_arch(OSMode.GARLICOS2) is None and default_arch(OSMode.GARLICOS) == "armhf"
    assert effective_arch(mk_ctx("garlicos2", g2)) is None
    assert not Port(id="a", url="u", os=["garlicos"]).supports(OSMode.GARLICOS2, None)   # v1 ports are not v2 ports
    assert Port(id="b", url="u", os=["garlicos2"]).supports(OSMode.GARLICOS2, "aarch64")


def test_cli_roms_and_scan_with_garlicos2(g2, stock_boot_card, rom_src):
    res = r.invoke(app, ["roms", "--yes", "--os", "garlicos2", "--tf1", str(stock_boot_card), "--tf2", str(g2),
                         "--rom-source", str(rom_src)])
    assert res.exit_code == 0, res.output
    assert "GarlicOS 2" in res.output and "No Library folder for FC" in res.output
    scan = r.invoke(app, ["scan", "--os", "garlicos2", "--tf1", str(stock_boot_card), "--tf2", str(g2)])
    assert scan.exit_code == 0, scan.output
