from typer.testing import CliRunner

from rg35xx_provisioner.cli import app

r = CliRunner()


def test_apply_dry_run_cli(garlic1, rom_src, tmp_path):
    prof = tmp_path / "p.yaml"
    prof.write_text(f"os_mode: garlicos\nplatforms:\n  enabled: [GBA, FC]\nroms:\n  sources: ['{rom_src.as_posix()}']\n")
    res = r.invoke(app, ["--dry-run", "apply", "--profile", str(prof), "--tf1", str(garlic1),
                         "--cache-dir", str(tmp_path / "c")])
    assert res.exit_code == 0, res.output
    assert "GarlicOS" in res.output and "DRY RUN" in res.output
    assert not (garlic1 / "Roms/FC").exists()


def test_apply_real_stock(stock1, rom_src, tmp_path):
    prof = tmp_path / "p.yaml"
    prof.write_text(f"roms:\n  sources: ['{rom_src.as_posix()}']\n")
    res = r.invoke(app, ["apply", "--yes", "--os", "stock", "--profile", str(prof), "--tf1", str(stock1),
                         "--cache-dir", str(tmp_path / "c")])
    assert res.exit_code == 0, res.output
    assert (stock1 / "Roms/GBA/game.gba").exists()


def test_missing_os_noninteractive_errors(garlic1):
    res = r.invoke(app, ["backup", "--tf1", str(garlic1)])
    assert res.exit_code == 2 and "OS mode not set" in res.output


def test_init_writes_profile(tmp_path):
    out = tmp_path / "x.yaml"
    res = r.invoke(app, ["init", str(out), "--os", "stock"])
    assert res.exit_code == 0 and "os_mode: stock" in out.read_text()
