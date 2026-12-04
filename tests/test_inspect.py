import json

from typer.testing import CliRunner

from rg35xx_provisioner.cardinspect import format_report, inspect_card
from rg35xx_provisioner.cli import app

r = CliRunner()


def test_inspect_garlic1_reports_structure_cores_and_coremapping(garlic1):
    (garlic1 / "Saves/a.srm").write_bytes(b"1")
    (garlic1 / "Roms/GBA/secret game name.gba").write_bytes(b"x")
    rep = inspect_card(garlic1)
    assert rep["guessed_firmware"] == "garlicos"
    assert {"CFW", "Roms", "BIOS", "Saves", "zImage"} <= {t["name"] for t in rep["top_level"]}
    assert rep["libretro_core_folders"]["CFW/retroarch/.retroarch/cores"]["count"] == 1
    (cm,) = rep["coremapping_files"]
    assert cm["top_level_type"] == "dict" and cm["value_types"] == {"str": 1} and cm["sample"]["GBA"] == "gpsp_libretro.so"
    assert ".srm" in rep["save_like_files"]["by_extension"]
    assert rep["rom_containers"]["Roms"] == [{"folder": "GBA", "platform": "GBA", "files": 1}]


def test_report_never_lists_rom_names(garlic1):
    (garlic1 / "Roms/GBA/secret game name.gba").write_bytes(b"x")
    text = json.dumps(inspect_card(garlic1)) + format_report(inspect_card(garlic1))
    assert "secret game name" not in text


def test_inspect_garlicos2_finds_saves_beside_games(tmp_path):
    c = tmp_path / "g2"
    (c / "boot").mkdir(parents=True)
    (c / "boot/rootfs.f2fs").write_bytes(b"x")
    (c / "Library/Game Boy Advance").mkdir(parents=True)
    (c / "Library/Game Boy Advance/a.srm").write_bytes(b"1")
    (c / "Library/Game Boy Advance/a.state2").write_bytes(b"1")
    (c / "BIOS").mkdir()
    rep = inspect_card(c)
    assert rep["guessed_firmware"] == "garlicos2"
    assert rep["save_like_files"]["by_extension"] == {".srm": 1, ".state*": 1}
    assert rep["save_like_files"]["folders"] == {"Library/Game Boy Advance": 2}
    assert rep["rom_containers"]["Library"][0]["platform"] == "GBA"
    assert rep["bios_folders"] == ["BIOS"]
    assert "Library/Game Boy Advance" in format_report(rep) or "Game Boy Advance" in format_report(rep)


def test_inspect_is_read_only(garlic1):
    before = sorted(p.relative_to(garlic1).as_posix() + str(p.stat().st_mtime_ns) for p in garlic1.rglob("*"))
    inspect_card(garlic1)
    after = sorted(p.relative_to(garlic1).as_posix() + str(p.stat().st_mtime_ns) for p in garlic1.rglob("*"))
    assert before == after


def test_inspect_unreadable_coremapping(garlic1):
    (garlic1 / "CFW/config/coremapping.json").write_text("{ not json")
    (cm,) = inspect_card(garlic1)["coremapping_files"]
    assert "unreadable" in cm["error"]


def test_inspect_cli_writes_json(garlic1, tmp_path):
    out = tmp_path / "rep.json"
    res = r.invoke(app, ["inspect", str(garlic1), "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert "looks like: garlicos" in res.output and json.loads(out.read_text())["guessed_firmware"] == "garlicos"
    assert r.invoke(app, ["inspect", str(tmp_path / "nope")]).exit_code == 1
