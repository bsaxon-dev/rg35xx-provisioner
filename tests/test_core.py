import json

import pytest

from rg35xx_provisioner.backup import create_snapshot, restore_snapshot
from rg35xx_provisioner.context import UsageError
from rg35xx_provisioner.detect import guess_os, validate_card
from rg35xx_provisioner.oslayout import OSMode, SafetyError, resolve_platform_name
from rg35xx_provisioner.platforms import apply_platforms
from rg35xx_provisioner.roms import migrate_roms


# ---------------------------------------------------------------- resolver / detection
def test_garlic_vs_stock_detection(garlic1, stock1):
    assert guess_os(garlic1) is OSMode.GARLICOS
    assert guess_os(stock1) is OSMode.STOCK


def test_conflict_warning(garlic1):
    v = validate_card(OSMode.STOCK, garlic1, "tf1")
    assert any("looks like garlicos" in w for w in v.warnings)


def test_dual_routing(mk_ctx, garlic2):
    tf1, tf2 = garlic2
    ctx = mk_ctx("garlicos", tf1, tf2)
    assert ctx.resolver.roms_dir("SFC") == tf2 / "Roms" / "SFC"
    assert ctx.resolver.ports_dir() == tf2 / "Roms" / "PORTS"
    assert ctx.resolver.coremapping_path() == tf1 / "CFW/config/coremapping.json"


def test_single_card_routing(mk_ctx, stock1):
    ctx = mk_ctx("stock", stock1)
    assert ctx.resolver.saves_dir() == stock1 / "save"
    assert ctx.resolver.roms_dir("GBA") == stock1 / "Roms" / "GBA"


def test_safety_guard_blocks_firmware(mk_ctx, garlic1):
    ctx = mk_ctx("garlicos", garlic1)
    for bad in (garlic1 / "zImage", garlic1 / "CFW/retroarch/retroarch", garlic1 / "newfile.bin"):
        with pytest.raises(SafetyError):
            ctx.ops.write_bytes(bad, b"x")
    ctx.ops.write_bytes(garlic1 / "CFW/config/ok.cfg", b"x")


def test_dry_run_touches_nothing(mk_ctx, garlic1, rom_src):
    ctx = mk_ctx("garlicos", garlic1, dry_run=True)
    migrate_roms(ctx, [rom_src])
    assert not (garlic1 / "Roms/GBA/game.gba").exists()
    assert ctx.ops.totals()["copy"][0] >= 2


# ---------------------------------------------------------------- roms
@pytest.mark.parametrize("fixture,os_mode", [("garlic1", "garlicos"), ("stock1", "stock")])
def test_rom_migration_single(request, mk_ctx, rom_src, fixture, os_mode):
    card = request.getfixturevalue(fixture)
    ctx = mk_ctx(os_mode, card)
    rep = migrate_roms(ctx, [rom_src])
    assert (card / "Roms/GBA/game.gba").exists()
    # Imgs/ is unverified on stock, so it is only written for GarlicOS unless roms.force_images is set
    assert (card / "Roms/GBA/Imgs/game.png").exists() == (os_mode == "garlicos")
    assert (card / "Roms/SFC/mario.sfc").exists()
    assert (card / "Roms/FC/loose.nes").exists()
    assert not list((card / "Roms").rglob("Thumbs.db"))
    assert [p.name for p in rep.unmatched] == ["loose.zip"]


def test_rom_migration_dual_prefers_tf2(mk_ctx, garlic2, rom_src):
    tf1, tf2 = garlic2
    migrate_roms(mk_ctx("garlicos", tf1, tf2), [rom_src])
    assert (tf2 / "Roms/GBA/game.gba").exists()
    assert not (tf1 / "Roms/GBA/game.gba").exists()


def test_stock_dual_rom_migration(mk_ctx, stock2, rom_src):
    tf1, tf2 = stock2
    migrate_roms(mk_ctx("stock", tf1, tf2), [rom_src])
    assert (tf2 / "Roms/SFC/mario.sfc").exists()


def test_collision_policies(mk_ctx, garlic1, rom_src):
    ctx = mk_ctx("garlicos", garlic1)
    dst = garlic1 / "Roms/GBA/game.gba"
    dst.write_bytes(b"old")
    migrate_roms(ctx, [rom_src])
    assert dst.read_bytes() == b"old"            # skip is default
    ctx.profile.roms.collision = "checksum"
    migrate_roms(ctx, [rom_src])
    assert dst.read_bytes() == b"gba"            # differing checksum overwritten


# ---------------------------------------------------------------- platforms
def test_coremapping_bak(mk_ctx, garlic1):
    ctx = mk_ctx("garlicos", garlic1)
    ctx.profile.platforms.enabled = ["GBA", "FC"]
    ctx.profile.platforms.cores = {"GBA": "gpsp_libretro.so", "FC": "fceumm_libretro.so"}
    notes = apply_platforms(ctx)
    cm = garlic1 / "CFW/config"
    assert json.loads((cm / "coremapping.json").read_text())["FC"] == "fceumm_libretro.so"
    assert json.loads((cm / "coremapping.json.bak").read_text()) == {"GBA": "gpsp_libretro.so"}
    assert (garlic1 / "Roms/FC").is_dir()
    assert any("fceumm" in n for n in notes)  # core missing warning


def test_stock_ignores_core_mapping(mk_ctx, stock1):
    ctx = mk_ctx("stock", stock1)
    ctx.profile.platforms.cores = {"GBA": "x"}
    assert any("ignored" in n for n in apply_platforms(ctx))


# ---------------------------------------------------------------- backup / restore
@pytest.mark.parametrize("fmt", ["dir", "zip", "tar.zst"])
def test_backup_restore_roundtrip(mk_ctx, garlic2, tmp_path, fmt):
    tf1, tf2 = garlic2
    ctx = mk_ctx("garlicos", tf1, tf2)
    snap = create_snapshot(ctx, ["saves", "configs"], fmt, tmp_path / "bk")
    assert snap and snap.exists()
    (tf1 / "Saves/a.sav").unlink()
    (tf2 / "Saves/b.sav").unlink()
    counts = restore_snapshot(ctx, str(snap))
    assert (tf1 / "Saves/a.sav").read_bytes() == b"sav"
    assert (tf2 / "Saves/b.sav").read_bytes() == b"sav2"
    assert counts["copied"] >= 2


def test_restore_refuses_other_os(mk_ctx, garlic1, stock1, tmp_path):
    snap = create_snapshot(mk_ctx("garlicos", garlic1), ["saves"], "dir", tmp_path / "bk")
    with pytest.raises(UsageError, match="across firmware"):
        restore_snapshot(mk_ctx("stock", stock1), str(snap))


def test_selective_roms_and_cores(mk_ctx, garlic1, tmp_path):
    (garlic1 / "Roms/SFC").mkdir()
    (garlic1 / "Roms/SFC/x.sfc").write_bytes(b"1")
    (garlic1 / "Roms/GBA/y.gba").write_bytes(b"2")
    ctx = mk_ctx("garlicos", garlic1)
    snap = create_snapshot(ctx, ["roms", "cores"], "dir", tmp_path / "bk", ["SFC"], ["gpsp"])
    m = json.loads((snap / "manifest.json").read_text())
    rels = {f["rel"] for f in m["files"]}
    assert "Roms/SFC/x.sfc" in rels and "Roms/GBA/y.gba" not in rels
    assert "CFW/retroarch/.retroarch/cores/gpsp_libretro.so" in rels


def test_stock_backup_uses_save_dir(mk_ctx, stock1, tmp_path):
    snap = create_snapshot(mk_ctx("stock", stock1), ["saves"], "dir", tmp_path / "bk")
    assert (snap / "tf1/save/a.sav").exists()


def test_dry_run_backup_writes_nothing(mk_ctx, garlic1, tmp_path):
    assert create_snapshot(mk_ctx("garlicos", garlic1, dry_run=True), ["saves"], "dir", tmp_path / "bk") is None
    assert not (tmp_path / "bk").exists()


def test_platform_names():
    assert resolve_platform_name("SNES") == "SFC"
    assert resolve_platform_name("Genesis") == "MD"
    assert resolve_platform_name("nothing") is None
