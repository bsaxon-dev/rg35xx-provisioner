import json
import time
import tkinter as tk
from pathlib import Path

import pytest
import yaml

import rg35xx_provisioner.gui as gui
import rg35xx_provisioner.ports as ports
from rg35xx_provisioner.oslayout import OSMode
from rg35xx_provisioner.workflow import Job, run_job


@pytest.fixture
def wiz(tmp_path, monkeypatch):
    """A real Tk wizard, hidden, with modal dialogs recorded instead of shown."""
    w = None
    for _ in range(6):  # Tcl init can fail transiently on Windows (file briefly locked); retry before giving up
        try:
            w = gui.Wizard(gui.WizardState(cache=tmp_path / "cache"))
            break
        except tk.TclError as e:
            err = e
            time.sleep(0.4)
    if w is None:
        pytest.skip(f"Tk unavailable: {err}")
    w.withdraw()
    w.dialogs = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda t, m: w.dialogs.append(("error", m)))
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda t, m: w.dialogs.append(("info", m)))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda t, m: (w.dialogs.append(("ask", m)), True)[1])
    yield w
    w.destroy()


def page(w, cls):
    return next(p for p in w.pages if isinstance(p, cls))


def start(w, os_value="garlicos", mode="provision"):
    p = page(w, gui.StartPage)
    p.mode.set(mode)
    p.os.set(os_value)
    assert w.go_next()


def set_cards(w, tf1, tf2=None):
    p = page(w, gui.CardsPage)
    p.tf1.set(str(tf1))
    p.tf2.set(str(tf2) if tf2 else "")


# ---------------------------------------------------------------- navigation / validation
def test_start_requires_firmware_choice(wiz):
    assert not wiz.go_next()
    assert wiz.dialogs and "firmware" in wiz.dialogs[-1][1]
    assert isinstance(wiz.current, gui.StartPage)


def test_cards_page_validation(wiz, garlic1, tmp_path):
    start(wiz)
    assert isinstance(wiz.current, gui.CardsPage)
    assert not wiz.go_next() and "TF1" in wiz.dialogs[-1][1]
    set_cards(wiz, tmp_path / "nope")
    assert not wiz.go_next()                                    # nonexistent card is an error
    set_cards(wiz, garlic1, garlic1)
    assert not wiz.go_next() and "different" in wiz.dialogs[-1][1]
    set_cards(wiz, garlic1)
    assert wiz.go_next()
    assert wiz.wstate.tf1 == str(garlic1)


def test_firmware_mismatch_asks_to_confirm(wiz, garlic1, monkeypatch):
    start(wiz, "stock")
    set_cards(wiz, garlic1)
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda t, m: False)
    assert not wiz.go_next()
    assert isinstance(wiz.current, gui.CardsPage)


def test_page_flow_skips_unselected_steps(wiz, garlic1):
    start(wiz)
    set_cards(wiz, garlic1)
    assert wiz.go_next()
    steps = page(wiz, gui.StepsPage)
    assert isinstance(wiz.current, gui.StepsPage)
    for k, v in steps.vars.items():
        v.set(k == "roms")
    assert wiz.go_next()
    assert isinstance(wiz.current, gui.RomsPage)               # backup/platform/ports pages skipped
    assert wiz.go_next() and isinstance(wiz.current, gui.ReviewPage)
    wiz.go_back()
    assert isinstance(wiz.current, gui.RomsPage)


def test_steps_page_needs_a_step(wiz, garlic1):
    start(wiz)
    set_cards(wiz, garlic1)
    wiz.go_next()
    for v in page(wiz, gui.StepsPage).vars.values():
        v.set(False)
    assert not wiz.go_next()


# ---------------------------------------------------------------- page contents / commits
def test_backup_page_lists_card_contents_and_commits(wiz, garlic1):
    (garlic1 / "Roms/SFC").mkdir()
    start(wiz, mode="backup")
    set_cards(wiz, garlic1)
    wiz.go_next()
    bp = page(wiz, gui.BackupPage)
    assert wiz.current is bp
    assert set(bp.plat.vars) == {"GBA", "SFC"} and set(bp.core.vars) == {"gpsp_libretro.so"}
    bp.cats.set_all(False)
    assert not wiz.go_next()                                    # nothing ticked
    bp.cats.vars["saves"].set(True)
    bp.cats.vars["roms"].set(True)
    assert all(v.get() for v in bp.plat.vars.values())          # everything starts ticked
    bp.plat.vars["SFC"].set(False)                              # only GBA ticked
    bp.fmt.set("zip")
    assert wiz.go_next()
    b = wiz.wstate.profile.backup
    assert b.categories == ["saves", "roms"] and b.roms_platforms == ["GBA"] and b.format == "zip"
    assert b.cores == []                                        # all cores ticked -> empty == all


def test_backup_page_requires_a_platform_when_roms_ticked(wiz, garlic1):
    start(wiz, mode="backup")
    set_cards(wiz, garlic1)
    wiz.go_next()
    bp = page(wiz, gui.BackupPage)
    bp.cats.set_all(False)
    bp.cats.vars["roms"].set(True)
    bp.plat.set_all(False)
    assert not wiz.go_next() and "platform" in wiz.dialogs[-1][1]


def test_restore_mode_never_shows_backup_page(wiz, garlic1):
    start(wiz, mode="restore")
    assert not any(isinstance(p, gui.BackupPage) for p in wiz.active())


def test_platforms_page_garlic_vs_stock(wiz, garlic1):
    start(wiz)
    set_cards(wiz, garlic1)
    wiz.go_next()
    for v in page(wiz, gui.StepsPage).vars.values():
        v.set(False)
    page(wiz, gui.StepsPage).vars["platforms"].set(True)
    wiz.go_next()
    pp = page(wiz, gui.PlatformsPage)
    assert wiz.current is pp
    assert pp.rows["GBA"][0].get()                              # detected on the card -> pre-ticked
    pp.rows["FC"][0].set(True)
    pp.rows["FC"][1].set("gpsp_libretro.so")
    assert wiz.go_next()
    spec = wiz.wstate.profile.platforms
    assert set(spec.enabled) == {"FC", "GBA"} and spec.cores == {"FC": "gpsp_libretro.so"}


def test_platforms_page_stock_disables_cores(wiz, stock1):
    start(wiz, "stock")
    set_cards(wiz, stock1)
    wiz.go_next()
    for k, v in page(wiz, gui.StepsPage).vars.items():
        v.set(k == "platforms")
    wiz.go_next()
    pp = page(wiz, gui.PlatformsPage)
    assert str(pp.rows["GBA"][2]["state"]) == "disabled"
    pp.rows["GBA"][1].set("something")
    wiz.go_next()
    assert wiz.wstate.profile.platforms.cores == {}


def test_ports_page_loads_filters_and_commits(wiz, garlic1, tmp_path, port_zip):
    m = tmp_path / "m.json"
    m.write_text(json.dumps({"ports": [
        {"id": "g", "url": port_zip.as_uri(), "os": ["garlicos"]},
        {"id": "s", "url": port_zip.as_uri(), "os": ["stock"]}]}))
    start(wiz)
    set_cards(wiz, garlic1)
    wiz.go_next()
    for k, v in page(wiz, gui.StepsPage).vars.items():
        v.set(k == "ports")
    wiz.go_next()
    pp = page(wiz, gui.PortsPage)
    pp.sources.add(str(m))
    pp.load()
    assert list(pp.list.vars) == ["g"]                          # stock-only port filtered out
    pp.list.vars["g"].set(True)
    assert wiz.go_next()
    assert wiz.wstate.profile.ports.selected == ["g"]
    assert wiz.wstate.profile.ports.sources[0].type == "manifest"


def test_port_source_detection():
    assert gui.PortsPage.to_source("owner/repo").type == "github"
    assert gui.PortsPage.to_source("https://x.test/m.json").type == "manifest"


def test_roms_page_commit(wiz, garlic1, rom_src):
    start(wiz)
    set_cards(wiz, garlic1)
    wiz.go_next()
    for k, v in page(wiz, gui.StepsPage).vars.items():
        v.set(k == "roms")
    wiz.go_next()
    rp = page(wiz, gui.RomsPage)
    rp.sources.add(str(rom_src))
    rp.col.set("checksum")
    rp.imgs.set(False)
    wiz.go_next()
    r = wiz.wstate.profile.roms
    assert r.sources == [rom_src] and r.collision == "checksum" and r.sync_images is False


# ---------------------------------------------------------------- review + run
def test_review_text_and_profile_roundtrip(wiz, garlic2, rom_src):
    tf1, tf2 = garlic2
    s = wiz.wstate
    s.os_mode, s.tf1, s.tf2 = OSMode.GARLICOS, str(tf1), str(tf2)
    s.steps = {"platforms", "roms"}
    s.profile.platforms.enabled = ["GBA"]
    s.profile.roms.sources = [rom_src]
    s.sync_profile()
    text = s.describe()
    assert "two cards" in text and "Platforms: GBA" in text and str(rom_src) in text
    out = Path(tf1).parent / "saved.yaml"
    s.profile.dump(out)
    d = yaml.safe_load(out.read_text())
    assert d["os_mode"] == "garlicos" and d["tf2"] == str(tf2)


def test_run_preview_then_apply(wiz, garlic1, rom_src):
    s = wiz.wstate
    s.os_mode, s.tf1, s.steps = OSMode.GARLICOS, str(garlic1), {"roms"}
    s.profile.roms.sources = [rom_src]
    run = page(wiz, gui.RunPage)
    run.start(True, sync=True)                                  # dry run
    assert run.result is not None and not (garlic1 / "Roms/GBA/game.gba").exists()
    assert "Preview only" in run.log.get("1.0", "end")
    assert str(run.b_apply["state"]) == "normal"
    run.start(False, sync=True)                                 # apply (confirm dialog auto-yes)
    assert (garlic1 / "Roms/GBA/game.gba").read_bytes() == b"gba"
    assert any(k == "ask" for k, _ in wiz.dialogs)


def test_run_reports_errors_in_log(wiz, tmp_path):
    s = wiz.wstate
    s.os_mode, s.tf1 = OSMode.GARLICOS, str(tmp_path / "missing-card")
    run = page(wiz, gui.RunPage)
    run.start(True, sync=True)
    assert run.last_error and "does not exist" in run.last_error
    assert "ERROR" in run.log.get("1.0", "end")


def test_run_ports_checklist_shown(wiz, stock1, port_zip, monkeypatch):
    monkeypatch.setattr(ports, "download", lambda c, p, client=None: port_zip)
    m = Path(stock1).parent / "m.json"
    m.write_text(json.dumps({"ports": [{"id": "cavestory", "url": port_zip.as_uri(), "dest_subdir": "cavestory",
                                        "game_data": [{"filename": "data.pak", "description": "retail"}]}]}))
    s = wiz.wstate
    s.os_mode, s.tf1, s.steps = OSMode.STOCK, str(stock1), {"ports"}
    s.profile.ports.sources = [gui.PortsPage.to_source(str(m))]
    s.profile.ports.selected = ["cavestory"]
    run = page(wiz, gui.RunPage)
    run.start(False, sync=True)
    log = run.log.get("1.0", "end")
    assert "data.pak" in log and (stock1 / "Roms/PORTS/cavestory/data.bin").exists()


# ---------------------------------------------------------------- restore flow
def test_restore_flow_via_pages(wiz, garlic1, tmp_path):
    from rg35xx_provisioner.backup import create_snapshot
    from rg35xx_provisioner.context import build_ctx
    from rich.console import Console
    import io
    ctx = build_ctx(os_opt="garlicos", tf1=garlic1, yes=True, cache=tmp_path / "c", console=Console(file=io.StringIO()))
    snap = create_snapshot(ctx, ["saves", "bios"], "dir", tmp_path / "bk")
    (garlic1 / "Saves/a.sav").unlink()
    (garlic1 / "BIOS/gba_bios.bin").unlink()

    start(wiz, mode="restore")
    set_cards(wiz, garlic1)
    wiz.go_next()
    rp = page(wiz, gui.RestorePage)
    assert wiz.current is rp
    assert not wiz.go_next()                                    # no snapshot chosen
    rp.snap.set(str(snap))
    rp.read()
    assert set(rp.cats.vars) == {"saves", "bios"}
    rp.cats.vars["bios"].set(False)
    assert wiz.go_next()
    assert isinstance(wiz.current, gui.ReviewPage) and "Restore snapshot" in wiz.current.text.get("1.0", "end")
    wiz.go_next()
    run = page(wiz, gui.RunPage)
    run.start(False, sync=True)
    assert (garlic1 / "Saves/a.sav").exists() and not (garlic1 / "BIOS/gba_bios.bin").exists()


def test_run_job_backup_mode_without_gui(mk_ctx, garlic1, tmp_path):
    ctx = mk_ctx("garlicos", garlic1)
    ctx.profile.backup.dir = tmp_path / "bk"
    res = run_job(ctx, Job(mode="backup"))
    assert res.snapshot and Path(res.snapshot).exists()


def test_gui_command_registered():
    from typer.testing import CliRunner
    from rg35xx_provisioner.cli import app
    assert "gui" in CliRunner().invoke(app, ["--help"]).output


# ---------------------------------------------------------------- game-data page
def _ports_flow(wiz, card, manifest, os_value="garlicos"):
    start(wiz, os_value)
    set_cards(wiz, card)
    wiz.go_next()
    for k, v in page(wiz, gui.StepsPage).vars.items():
        v.set(k == "ports")
    wiz.go_next()
    pp = page(wiz, gui.PortsPage)
    pp.sources.add(str(manifest))
    pp.load()
    return pp


@pytest.fixture
def byod_manifest(tmp_path, port_zip):
    m = tmp_path / "byod.json"
    m.write_text(json.dumps({"ports": [
        {"id": "cave", "name": "Cave", "url": port_zip.as_uri(), "dest_subdir": "cave",
         "game_data": [{"filename": "data.pak", "description": "retail"}, {"filename": "extra.pak"}]},
        {"id": "free", "name": "Free", "url": port_zip.as_uri()}]}))
    return m


def test_gamedata_page_only_for_ports_that_need_it(wiz, garlic1, byod_manifest):
    pp = _ports_flow(wiz, garlic1, byod_manifest)
    pp.list.vars["free"].set(True)
    assert wiz.go_next()
    assert isinstance(wiz.current, gui.ReviewPage)                # no game-data page for a port that needs none
    wiz.go_back()
    assert wiz.current is pp
    pp.list.vars["cave"].set(True)
    assert wiz.go_next() and isinstance(wiz.current, gui.GameDataPage)


def test_gamedata_page_counts_files_and_saves_folder(wiz, garlic1, byod_manifest, tmp_path):
    owned = tmp_path / "owned"
    owned.mkdir()
    (owned / "data.pak").write_bytes(b"x")
    pp = _ports_flow(wiz, garlic1, byod_manifest)
    pp.list.vars["cave"].set(True)
    wiz.go_next()
    gp = page(wiz, gui.GameDataPage)
    assert "No folder chosen" in gp.status["cave"].cget("text")
    gp.rows["cave"].set(str(owned))
    assert gp.check("cave") == 1 and "1 of 2" in gp.status["cave"].cget("text")
    assert wiz.go_next()
    assert wiz.wstate.profile.game_data_sources == {"cave": owned}


def test_gamedata_bad_folder_blocks_and_blank_clears(wiz, garlic1, byod_manifest, tmp_path):
    pp = _ports_flow(wiz, garlic1, byod_manifest)
    pp.list.vars["cave"].set(True)
    wiz.go_next()
    gp = page(wiz, gui.GameDataPage)
    gp.rows["cave"].set(str(tmp_path / "missing"))
    assert not wiz.go_next() and "not found" in wiz.dialogs[-1][1]
    gp.rows["cave"].set("")
    assert wiz.go_next() and "cave" not in wiz.wstate.profile.game_data_sources


def test_gamedata_end_to_end_copies_owned_files(wiz, stock1, byod_manifest, tmp_path, port_zip, monkeypatch):
    monkeypatch.setattr(ports, "download", lambda c, p, client=None: port_zip)
    owned = tmp_path / "owned"
    owned.mkdir()
    (owned / "data.pak").write_bytes(b"x")
    pp = _ports_flow(wiz, stock1, byod_manifest, "stock")
    pp.list.vars["cave"].set(True)
    wiz.go_next()
    page(wiz, gui.GameDataPage).rows["cave"].set(str(owned))
    wiz.go_next()
    run = page(wiz, gui.RunPage)
    run.start(False, sync=True)
    assert (stock1 / "Roms/PORTS/cave/data.pak").exists()
    assert "extra.pak" in run.log.get("1.0", "end")           # the one file not provided is on the checklist


# ---------------------------------------------------------------- change table
def test_changes_table_after_preview_and_apply(wiz, garlic1, rom_src):
    s = wiz.wstate
    s.os_mode, s.tf1, s.steps = OSMode.GARLICOS, str(garlic1), {"roms"}
    s.profile.roms.sources = [rom_src]
    run = page(wiz, gui.RunPage)
    run.start(True, sync=True)
    rows = [run.tree.item(i)["values"] for i in run.tree.get_children()]
    assert rows and all(str(r[0]).startswith("will") for r in rows)
    assert any("game.gba" in str(r[2]) for r in rows)
    assert "copy" in run.summary.cget("text")
    run.start(False, sync=True)
    rows = [run.tree.item(i)["values"] for i in run.tree.get_children()]
    assert any(r[0] == "copy" for r in rows)                      # past tense after applying
    run.show_skipped.set(True)
    run._refill()


def test_changes_table_hides_skipped_by_default(wiz, garlic1, rom_src):
    s = wiz.wstate
    s.os_mode, s.tf1, s.steps = OSMode.GARLICOS, str(garlic1), {"roms"}
    s.profile.roms.sources = [rom_src]
    run = page(wiz, gui.RunPage)
    run.start(False, sync=True)
    run.start(True, sync=True)                                    # second pass: everything already there
    assert not run.tree.get_children() or all(run.tree.item(i)["values"][0] != "unchanged" for i in run.tree.get_children())
    run.show_skipped.set(True)
    run._refill()
    assert any(run.tree.item(i)["values"][0] == "unchanged" for i in run.tree.get_children())


# ---------------------------------------------------------------- inspect button
def test_inspect_button_reports_both_cards_and_saves_json(wiz, garlic2, tmp_path, monkeypatch):
    tf1, tf2 = garlic2
    start(wiz)
    set_cards(wiz, tf1, tf2)
    out = tmp_path / "report.json"
    monkeypatch.setattr(gui.filedialog, "asksaveasfilename", lambda **k: str(out))
    page(wiz, gui.CardsPage).inspect()
    saved = json.loads(out.read_text())
    assert set(saved) == {"tf1", "tf2"} and saved["tf1"]["guessed_firmware"] == "garlicos"
    text = page(wiz, gui.CardsPage).report.get("1.0", "end")
    assert "=== TF1 ===" in text and "=== TF2 ===" in text


# ---------------------------------------------------------------- GarlicOS 2 through the wizard
def test_wizard_garlicos2_two_card_flow(wiz, tmp_path, rom_src):
    boot_card = tmp_path / "stock"
    (boot_card / "device-resources").mkdir(parents=True)
    (boot_card / "dmenu").write_bytes(b"x")
    g2 = tmp_path / "g2"
    for d in ("boot", "Library/Game Boy Advance", "BIOS"):
        (g2 / d).mkdir(parents=True)
    (g2 / "boot/rootfs.f2fs").write_bytes(b"x")
    start(wiz, "garlicos2")
    set_cards(wiz, boot_card, g2)
    assert wiz.go_next()                                          # no firmware-mismatch prompt for the stock TF1
    assert not any(k == "ask" and "Firmware mismatch" in m for k, m in wiz.dialogs)
    for k, v in page(wiz, gui.StepsPage).vars.items():
        v.set(k in ("platforms", "roms"))
    wiz.go_next()
    pp = page(wiz, gui.PlatformsPage)
    assert all(str(row[2]["state"]) == "disabled" for row in pp.rows.values())     # no known core mapping
    assert pp.rows["GBA"][0].get()                                # detected Library folder pre-ticks GBA
    pp.rows["FC"][0].set(True)                                    # no NES folder exists on the card
    wiz.go_next()
    page(wiz, gui.RomsPage).sources.add(str(rom_src))
    wiz.go_next()
    run = page(wiz, gui.RunPage)
    wiz.go_next()                                                 # review -> run
    run.start(False, sync=True)
    assert (g2 / "Library/Game Boy Advance/game.gba").exists()
    assert not (g2 / "Library/FC").exists()
    assert "No Library folder" in run.log.get("1.0", "end")
