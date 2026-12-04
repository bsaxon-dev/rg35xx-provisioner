"""CLI rule: a real write to a card previews first and needs confirmation (or --yes)."""
import pytest
from typer.testing import CliRunner

import rg35xx_provisioner.cli as cli
from rg35xx_provisioner.cli import app

r = CliRunner()


def roms_cmd(card, src, tmp_path, *extra):
    return ["roms", "--os", "garlicos", "--tf1", str(card), "--rom-source", str(src),
            "--cache-dir", str(tmp_path / "c"), *extra]


def test_noninteractive_without_yes_previews_and_refuses(garlic1, rom_src, tmp_path):
    res = r.invoke(app, roms_cmd(garlic1, rom_src, tmp_path))
    assert res.exit_code == 2, res.output
    assert "Preview" in res.output and "re-run with --yes" in res.output
    assert not (garlic1 / "Roms/GBA/game.gba").exists()


def test_yes_skips_preview_and_writes(garlic1, rom_src, tmp_path):
    res = r.invoke(app, roms_cmd(garlic1, rom_src, tmp_path, "--yes"))
    assert res.exit_code == 0, res.output
    assert "Preview - nothing has been written" not in res.output
    assert (garlic1 / "Roms/GBA/game.gba").exists()


def test_dry_run_just_previews_without_prompt(garlic1, rom_src, tmp_path):
    res = r.invoke(app, ["--dry-run", *roms_cmd(garlic1, rom_src, tmp_path)])
    assert res.exit_code == 0 and not (garlic1 / "Roms/GBA/game.gba").exists()


def test_interactive_confirm_yes_applies(garlic1, rom_src, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "is_interactive", lambda: True)
    res = r.invoke(app, roms_cmd(garlic1, rom_src, tmp_path), input="y\n")
    assert res.exit_code == 0, res.output
    assert "Preview" in res.output and "Applying" in res.output
    assert (garlic1 / "Roms/GBA/game.gba").read_bytes() == b"gba"


def test_interactive_confirm_no_cancels(garlic1, rom_src, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "is_interactive", lambda: True)
    res = r.invoke(app, roms_cmd(garlic1, rom_src, tmp_path), input="n\n")
    assert res.exit_code == 1 and "Cancelled" in res.output
    assert not (garlic1 / "Roms/GBA/game.gba").exists()


def test_nothing_to_change_does_not_prompt(garlic1, rom_src, tmp_path):
    assert r.invoke(app, roms_cmd(garlic1, rom_src, tmp_path, "--yes")).exit_code == 0
    again = r.invoke(app, roms_cmd(garlic1, rom_src, tmp_path))          # everything already there -> skip
    assert again.exit_code == 0 and "Nothing to change" in again.output


def test_preview_pass_does_not_download_or_mutate_state(garlic1, tmp_path):
    prof = tmp_path / "p.yaml"
    prof.write_text("os_mode: garlicos\nplatforms:\n  enabled: [FC]\n")
    res = r.invoke(app, ["apply", "--profile", str(prof), "--tf1", str(garlic1), "--cache-dir", str(tmp_path / "c")])
    assert res.exit_code == 2 and not (garlic1 / "Roms/FC").exists()
    res = r.invoke(app, ["apply", "--yes", "--profile", str(prof), "--tf1", str(garlic1), "--cache-dir", str(tmp_path / "c")])
    assert res.exit_code == 0 and (garlic1 / "Roms/FC").is_dir()


@pytest.mark.parametrize("cmd", [["platforms"], ["apply"]])
def test_other_writing_commands_are_guarded(garlic1, tmp_path, cmd):
    prof = tmp_path / "p.yaml"
    prof.write_text("os_mode: garlicos\nplatforms:\n  enabled: [FC]\n")
    res = r.invoke(app, [*cmd, "--profile", str(prof), "--tf1", str(garlic1)])
    assert res.exit_code == 2 and not (garlic1 / "Roms/FC").exists()


def test_restore_is_guarded(garlic1, tmp_path):
    bk = r.invoke(app, ["backup", "--os", "garlicos", "--tf1", str(garlic1), "--out", str(tmp_path / "bk")])
    assert bk.exit_code == 0, bk.output
    (snap,) = (tmp_path / "bk").iterdir()
    (garlic1 / "Saves/a.sav").unlink()
    res = r.invoke(app, ["restore", str(snap), "--os", "garlicos", "--tf1", str(garlic1)])
    assert res.exit_code == 2 and not (garlic1 / "Saves/a.sav").exists()
    ok = r.invoke(app, ["restore", str(snap), "--os", "garlicos", "--tf1", str(garlic1), "--yes"])
    assert ok.exit_code == 0 and (garlic1 / "Saves/a.sav").exists()


def test_backup_is_not_guarded(garlic1, tmp_path):
    """Backups only write to this PC, so they never need the preview/confirm step."""
    res = r.invoke(app, ["backup", "--os", "garlicos", "--tf1", str(garlic1), "--out", str(tmp_path / "bk")])
    assert res.exit_code == 0 and len(list((tmp_path / "bk").iterdir())) == 1
