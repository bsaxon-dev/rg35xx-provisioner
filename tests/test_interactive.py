import json

import pytest
import yaml
from typer.testing import CliRunner

import rg35xx_provisioner.ports as ports
from rg35xx_provisioner.backup import available_cores, available_platforms, create_snapshot
from rg35xx_provisioner.cli import app
from rg35xx_provisioner.interactive import parse_selection
from rg35xx_provisioner.roms import migrate_roms

r = CliRunner()


def lines(*answers):
    return "\n".join(answers) + "\n"


# ---------------------------------------------------------------- parsing
@pytest.mark.parametrize("raw,n,expected", [
    ("", 5, None), ("all", 3, [0, 1, 2]), ("none", 3, []), ("1,3", 5, [0, 2]),
    ("2-4", 5, [1, 2, 3]), ("1, 1,2", 5, [0, 1]), ("3-3", 5, [2]),
])
def test_parse_selection(raw, n, expected):
    assert parse_selection(raw, n) == expected


@pytest.mark.parametrize("raw", ["0", "6", "a", "3-2", "1-", "-2", "1,9"])
def test_parse_selection_rejects(raw):
    with pytest.raises(ValueError):
        parse_selection(raw, 5)


def test_bad_input_reprompts(garlic1, tmp_path):
    # categories: first answer invalid, second picks 'saves' (1)
    res = r.invoke(app, ["backup", "-i", "--os", "garlicos", "--tf1", str(garlic1), "--out", str(tmp_path / "bk")],
                   input=lines("99", "1"))
    assert res.exit_code == 0, res.output
    assert "outside 1-6" in res.output
    assert len(list((tmp_path / "bk").iterdir())) == 1


# ---------------------------------------------------------------- interactive backup
def test_backup_interactive_platform_and_core_selection(garlic1, tmp_path):
    (garlic1 / "Roms/SFC").mkdir()
    (garlic1 / "Roms/SFC/x.sfc").write_bytes(b"1")
    (garlic1 / "Roms/GBA/y.gba").write_bytes(b"2")
    (garlic1 / "CFW/retroarch/.retroarch/cores/fceumm_libretro.so").write_bytes(b"c")
    # categories 4,5 = cores,roms; platforms [GBA,SFC] -> 2 (SFC only); cores sorted [fceumm, gpsp] -> 1
    res = r.invoke(app, ["backup", "-i", "--os", "garlicos", "--tf1", str(garlic1), "--out", str(tmp_path / "bk")],
                   input=lines("4,5", "2", "1"))
    assert res.exit_code == 0, res.output
    (snap,) = (tmp_path / "bk").iterdir()
    rels = {f["rel"] for f in json.loads((snap / "manifest.json").read_text())["files"]}
    assert rels == {"Roms/SFC/x.sfc", "CFW/retroarch/.retroarch/cores/fceumm_libretro.so"}


def test_backup_interactive_select_all_means_everything(garlic1, tmp_path):
    (garlic1 / "Roms/GBA/y.gba").write_bytes(b"2")
    res = r.invoke(app, ["backup", "-i", "--os", "garlicos", "--tf1", str(garlic1), "--out", str(tmp_path / "bk")],
                   input=lines("5", "all"))
    assert res.exit_code == 0, res.output
    (snap,) = (tmp_path / "bk").iterdir()
    assert json.loads((snap / "manifest.json").read_text())["roms_platforms"] == []


def test_available_lists_span_both_cards(garlic2):
    from rg35xx_provisioner.oslayout import OSMode, Resolver
    tf1, tf2 = garlic2
    res = Resolver(OSMode.GARLICOS, tf1, tf2)
    assert available_platforms(res) == ["GBA", "SFC"]
    assert available_cores(res) == ["gpsp_libretro.so"]


# ---------------------------------------------------------------- platforms / cores picker
def test_platforms_interactive_garlic_sets_cores_and_saves(garlic1, tmp_path):
    prof = tmp_path / "p.yaml"
    prof.write_text("os_mode: garlicos\n")
    (garlic1 / "CFW/retroarch/.retroarch/cores/fceumm_libretro.so").write_bytes(b"c")
    # platforms 1,5 = FC,GBA ; FC core -> 1 (fceumm) ; GBA core blank (keep gpsp? none in profile -> skip)
    res = r.invoke(app, ["platforms", "-i", "--yes", "--save", "--profile", str(prof), "--tf1", str(garlic1),
                         "--cache-dir", str(tmp_path / "c")], input=lines("1,5", "1", "2"))
    assert res.exit_code == 0, res.output
    saved = yaml.safe_load(prof.read_text())
    assert saved["platforms"]["enabled"] == ["FC", "GBA"]
    assert saved["platforms"]["cores"] == {"FC": "fceumm_libretro.so", "GBA": "gpsp_libretro.so"}
    cm = json.loads((garlic1 / "CFW/config/coremapping.json").read_text())
    assert cm["FC"] == "fceumm_libretro.so"
    assert (garlic1 / "CFW/config/coremapping.json.bak").exists()
    assert (garlic1 / "Roms/FC").is_dir()


def test_platforms_interactive_stock_skips_cores(stock1, tmp_path):
    res = r.invoke(app, ["platforms", "-i", "--os", "stock", "--tf1", str(stock1), "--yes"], input=lines("1"))
    assert res.exit_code == 0, res.output
    assert "no known editable core mapping" in res.output
    assert (stock1 / "Roms/FC").is_dir()
    assert not (stock1 / "Roms/FC/Imgs").exists()      # unverified on stock


def test_platforms_interactive_dry_run_writes_nothing(garlic1, tmp_path):
    res = r.invoke(app, ["--dry-run", "platforms", "-i", "--os", "garlicos", "--tf1", str(garlic1)],
                   input=lines("1", "1"))
    assert res.exit_code == 0, res.output
    assert not (garlic1 / "Roms/FC").exists()


# ---------------------------------------------------------------- ports picker
@pytest.fixture
def manifest_profile(tmp_path, port_zip):
    m = tmp_path / "m.json"
    m.write_text(json.dumps({"ports": [
        {"id": "garlic-only", "name": "G", "url": port_zip.as_uri(), "os": ["garlicos"]},
        {"id": "stock-only", "name": "S", "url": port_zip.as_uri(), "os": ["stock"]},
        {"id": "both", "name": "B", "url": port_zip.as_uri()},
    ]}))
    prof = tmp_path / "p.yaml"
    prof.write_text(yaml.safe_dump({"ports": {"sources": [{"type": "manifest", "name": "t", "url": str(m)}]}}))
    return prof


def test_ports_install_interactive_filters_and_saves(garlic2, manifest_profile, port_zip, monkeypatch, tmp_path):
    monkeypatch.setattr(ports, "download", lambda c, p, client=None: port_zip)
    tf1, tf2 = garlic2
    # compatible list for garlicos: [garlic-only, both]; pick 2 -> 'both'
    res = r.invoke(app, ["ports", "install", "-i", "--yes", "--save", "--os", "garlicos", "--profile", str(manifest_profile),
                         "--tf1", str(tf1), "--tf2", str(tf2), "--cache-dir", str(tmp_path / "c")], input=lines("2"))
    assert res.exit_code == 0, res.output
    assert "stock-only" not in res.output.split("Ports for")[-1].split("Numbers")[0]
    assert (tf2 / "Roms/PORTS/Cave Story.sh").read_bytes().count(b"\r") == 0
    assert yaml.safe_load(manifest_profile.read_text())["ports"]["selected"] == ["both"]


def test_ports_install_interactive_stock_shows_stock_ports(stock1, manifest_profile, port_zip, monkeypatch, tmp_path):
    monkeypatch.setattr(ports, "download", lambda c, p, client=None: port_zip)
    # compatible for stock: [stock-only, both]; pick 1
    res = r.invoke(app, ["ports", "install", "-i", "--yes", "--os", "stock", "--profile", str(manifest_profile),
                         "--tf1", str(stock1), "--cache-dir", str(tmp_path / "c")], input=lines("1"))
    assert res.exit_code == 0, res.output
    assert "stock only" in res.output and "garlicos only" not in res.output
    assert (stock1 / "Roms/PORTS/cavestory/data.bin").exists()


def test_ports_install_interactive_none_installs_nothing(garlic1, manifest_profile, tmp_path):
    res = r.invoke(app, ["ports", "install", "-i", "--yes", "--os", "garlicos", "--profile", str(manifest_profile),
                         "--tf1", str(garlic1), "--cache-dir", str(tmp_path / "c")], input=lines("none"))
    assert res.exit_code == 0, res.output
    assert not (garlic1 / "Roms/PORTS").exists()


def test_apply_interactive_runs_pickers(garlic1, manifest_profile, port_zip, monkeypatch, tmp_path):
    monkeypatch.setattr(ports, "download", lambda c, p, client=None: port_zip)
    (garlic1 / "CFW/retroarch/.retroarch/cores/fceumm_libretro.so").write_bytes(b"c")
    # platforms: 1 (FC) -> core 2 (gpsp ... sorted [fceumm, gpsp]) ; ports: 1 (garlic-only)
    res = r.invoke(app, ["apply", "-i", "--yes", "--save", "--os", "garlicos", "--profile", str(manifest_profile),
                         "--tf1", str(garlic1), "--cache-dir", str(tmp_path / "c")], input=lines("1", "1", "1"))
    assert res.exit_code == 0, res.output
    saved = yaml.safe_load(manifest_profile.read_text())
    assert saved["platforms"]["enabled"] == ["FC"] and saved["ports"]["selected"] == ["garlic-only"]
    assert (garlic1 / "Roms/PORTS/Cave Story.sh").exists()


def test_save_without_profile_errors(garlic1):
    res = r.invoke(app, ["platforms", "-i", "--save", "--os", "garlicos", "--tf1", str(garlic1)], input=lines("none"))
    assert res.exit_code == 2 and "--save needs --profile" in res.output


# ---------------------------------------------------------------- init walkthrough
def test_init_interactive_walkthrough(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "prof.yaml"
    rom_dir = tmp_path / "myroms"
    rom_dir.mkdir()
    # categories 1,2 ; platforms 5 (GBA) ; (stock: no cores) ; no port source ; ROM folder ; done
    res = r.invoke(app, ["init", str(out), "-i", "--os", "stock"],
                   input=lines("1,2", "5", "", str(rom_dir), ""))
    assert res.exit_code == 0, res.output
    d = yaml.safe_load(out.read_text())
    assert d["os_mode"] == "stock"
    assert d["backup"]["categories"] == ["saves", "bios"]
    assert d["platforms"]["enabled"] == ["GBA"]
    assert d["roms"]["sources"] == [str(rom_dir)]


def test_init_interactive_ports_sources_and_selection(tmp_path, monkeypatch, port_zip):
    monkeypatch.chdir(tmp_path)
    m = tmp_path / "m.json"
    m.write_text(json.dumps({"ports": [{"id": "both", "url": port_zip.as_uri()}]}))
    out = tmp_path / "prof.yaml"
    res = r.invoke(app, ["init", str(out), "-i", "--os", "garlicos"],
                   input=lines("1", "none", str(m), "", "1", ""))
    assert res.exit_code == 0, res.output
    d = yaml.safe_load(out.read_text())
    assert d["ports"]["sources"][0]["type"] == "manifest"
    assert d["ports"]["selected"] == ["both"]


# ---------------------------------------------------------------- stock verified layout
def test_stock_saves_include_retroarch_dirs(mk_ctx, stock1, tmp_path):
    for d in ("saves_RA/Roms/GBA", "states_RA"):
        (stock1 / d).mkdir(parents=True)
    (stock1 / "saves_RA/Roms/GBA/a.srm").write_bytes(b"1")
    (stock1 / "states_RA/a.state").write_bytes(b"2")
    snap = create_snapshot(mk_ctx("stock", stock1), ["saves"], "dir", tmp_path / "bk")
    rels = {f["rel"] for f in json.loads((snap / "manifest.json").read_text())["files"]}
    assert rels == {"save/a.sav", "saves_RA/Roms/GBA/a.srm", "states_RA/a.state"}


def test_stock_restore_into_retroarch_dirs_allowed(mk_ctx, stock1, tmp_path):
    from rg35xx_provisioner.backup import restore_snapshot
    (stock1 / "states_RA").mkdir()
    (stock1 / "states_RA/a.state").write_bytes(b"2")
    ctx = mk_ctx("stock", stock1)
    snap = create_snapshot(ctx, ["saves"], "dir", tmp_path / "bk")
    (stock1 / "states_RA/a.state").unlink()
    restore_snapshot(ctx, str(snap))
    assert (stock1 / "states_RA/a.state").read_bytes() == b"2"


def test_stock_force_images_opt_in(mk_ctx, stock1, rom_src):
    ctx = mk_ctx("stock", stock1)
    ctx.profile.roms.force_images = True
    migrate_roms(ctx, [rom_src])
    assert (stock1 / "Roms/GBA/Imgs/game.png").exists()
