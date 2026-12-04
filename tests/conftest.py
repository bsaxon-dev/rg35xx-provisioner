import io
import json
import zipfile
from pathlib import Path

import pytest
from rich.console import Console

from rg35xx_provisioner.context import build_ctx


def _mk(root: Path, *dirs: str):
    for d in dirs:
        (root / d).mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture
def garlic1(tmp_path):
    r = _mk(tmp_path / "g1", "CFW/retroarch/.retroarch/cores", "CFW/config", "CFW/lang", "CFW/skin", "Roms/GBA", "BIOS", "Saves")
    (r / "CFW/config/coremapping.json").write_text(json.dumps({"GBA": "gpsp_libretro.so"}))
    (r / "CFW/retroarch/.retroarch/cores/gpsp_libretro.so").write_bytes(b"core")
    (r / "CFW/skin/theme.txt").write_text("t")
    (r / "Saves/a.sav").write_bytes(b"sav")
    (r / "BIOS/gba_bios.bin").write_bytes(b"bios")
    (r / "zImage").write_bytes(b"BOOT")
    return r


@pytest.fixture
def garlic2(tmp_path, garlic1):
    t = _mk(tmp_path / "g2", "Roms/SFC", "BIOS", "Saves")
    (t / "Saves/b.sav").write_bytes(b"sav2")
    return garlic1, t


@pytest.fixture
def stock1(tmp_path):
    r = _mk(tmp_path / "s1", "Roms/GBA", "BIOS", "save", "Themes", "Config")
    (r / "save/a.sav").write_bytes(b"sav")
    (r / "Config/emu.cfg").write_text("x")
    return r


@pytest.fixture
def stock2(tmp_path, stock1):
    t = _mk(tmp_path / "s2", "Roms/SFC", "BIOS", "save")
    return stock1, t


@pytest.fixture
def mk_ctx(tmp_path):
    def _f(os_mode, tf1, tf2=None, dry_run=False, **kw):
        return build_ctx(os_opt=os_mode, tf1=tf1, tf2=tf2, dry_run=dry_run, yes=True,
                         cache=tmp_path / "cache", console=Console(file=io.StringIO(), width=200), **kw)
    return _f


@pytest.fixture
def rom_src(tmp_path):
    s = tmp_path / "romsrc"
    (s / "GBA").mkdir(parents=True)
    (s / "GBA/game.gba").write_bytes(b"gba")
    (s / "GBA/Imgs").mkdir()
    (s / "GBA/Imgs/game.png").write_bytes(b"png")
    (s / "GBA/Thumbs.db").write_bytes(b"junk")
    (s / "snes").mkdir()
    (s / "snes/mario.sfc").write_bytes(b"sfc")
    (s / "loose.nes").write_bytes(b"nes")
    (s / "loose.zip").write_bytes(b"ambiguous")
    return s


@pytest.fixture
def port_zip(tmp_path):
    p = tmp_path / "port.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Roms/PORTS/Cave Story.sh", "#!/bin/sh\r\necho hi\r\n")
        z.writestr("Roms/PORTS/cavestory/data.bin", "d")
    p.write_bytes(buf.getvalue())
    return p
