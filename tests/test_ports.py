import zipfile

import pytest

import rg35xx_provisioner.ports as ports
from rg35xx_provisioner.context import UsageError
from rg35xx_provisioner.oslayout import OSMode
from rg35xx_provisioner.ports import Port, extract_archive, install_port, parse_github_releases, parse_manifest


def _port(port_zip, **kw):
    return Port(id="cavestory", url=port_zip.as_uri(), **kw)


def test_compat_filtering():
    p = Port(id="a", url="u", os=["garlicos"], arch=["armhf"])
    assert p.supports(OSMode.GARLICOS, "armhf") and p.os_specific
    assert not p.supports(OSMode.STOCK, "armhf")
    assert not p.supports(OSMode.GARLICOS, "aarch64")
    assert Port(id="b", url="u").supports(OSMode.STOCK, "armhf")


def test_github_release_parsing():
    data = [{"tag_name": "v1", "assets": [
        {"name": "Foo-garlicos-armhf.zip", "browser_download_url": "http://x/a.zip", "size": 5},
        {"name": "notes.txt", "browser_download_url": "http://x/n.txt"}]}]
    (p,) = parse_github_releases(data, "gh")
    assert p.os == ["garlicos"] and p.arch == ["armhf"] and p.version == "v1"


def test_manifest_parsing():
    (p,) = parse_manifest({"ports": [{"id": "x", "url": "u", "os": ["stock"]}]}, "m")
    assert p.source == "m" and p.os == ["stock"]


def test_install_normalizes_lf_and_wrapper(mk_ctx, garlic2, port_zip, monkeypatch):
    tf1, tf2 = garlic2
    ctx = mk_ctx("garlicos", tf1, tf2)
    monkeypatch.setattr(ports, "download", lambda c, p, client=None: port_zip)
    install_port(ctx, _port(port_zip))
    sh = tf2 / "Roms/PORTS/Cave Story.sh"
    assert sh.read_bytes() == b"#!/bin/sh\necho hi\n"
    assert (tf2 / "Roms/PORTS/cavestory/data.bin").exists()
    assert not (tf1 / "Roms/PORTS").exists()


def test_byod_copy_and_checklist(mk_ctx, stock1, port_zip, tmp_path, monkeypatch):
    monkeypatch.setattr(ports, "download", lambda c, p, client=None: port_zip)
    owned = tmp_path / "owned"
    owned.mkdir()
    (owned / "have.dat").write_bytes(b"d")
    ctx = mk_ctx("stock", stock1)
    ctx.profile.game_data_sources = {"cavestory": owned}
    port = _port(port_zip, dest_subdir="cavestory",
                 game_data=[{"filename": "have.dat"}, {"filename": "missing.pak", "description": "retail"}])
    todo = install_port(ctx, port)
    assert (stock1 / "Roms/PORTS/cavestory/have.dat").exists()
    assert len(todo) == 1 and "missing.pak" in todo[0] and "Roms" in todo[0]


def test_zip_slip_rejected(tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("../evil.txt", "x")
    with pytest.raises(UsageError):
        extract_archive(z, tmp_path / "out")


def test_dry_run_does_not_download(mk_ctx, garlic1):
    ctx = mk_ctx("garlicos", garlic1, dry_run=True)
    install_port(ctx, Port(id="p", url="http://invalid.invalid/p.zip", size=1000))
    assert not (garlic1 / "Roms/PORTS").exists()
