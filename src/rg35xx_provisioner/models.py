"""Declarative provision-profile.yaml schema."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .oslayout import OSMode

CATEGORIES = ("saves", "bios", "configs", "cores", "roms", "themes")
Collision = Literal["skip", "overwrite-newer", "overwrite-all", "checksum"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BackupSpec(_Model):
    dir: Path = Path("backups")
    format: Literal["dir", "zip", "tar.zst"] = "dir"
    categories: list[Literal["saves", "bios", "configs", "cores", "roms", "themes"]] = ["saves"]
    roms_platforms: list[str] = []   # empty = every platform folder
    cores: list[str] = []            # empty = every core/emulator
    auto_before_apply: bool = False


class PlatformSpec(_Model):
    enabled: list[str] = []
    cores: dict[str, str] = {}       # platform code -> core file / emulator name


class PortSource(_Model):
    type: Literal["manifest", "github"] = "manifest"
    name: str = ""
    url: str | None = None           # manifest URL (type=manifest)
    repo: str | None = None          # "owner/name" (type=github)


class PortsSpec(_Model):
    sources: list[PortSource] = []
    selected: list[str] = []
    arch: str | None = None          # None = firmware default (armhf on GarlicOS 1, unfiltered otherwise)


class RomsSpec(_Model):
    sources: list[Path] = []
    collision: Collision = "skip"
    checksum_algo: Literal["sha1", "md5"] = "sha1"
    sync_images: bool = True
    force_images: bool = False                       # write Imgs/ even where the OS layout is unverified (stock)
    folder_aliases: dict[str, str] = {}              # source folder name -> platform code
    extensions: dict[str, list[str]] = {}            # per-platform extension overrides


class Profile(_Model):
    os_mode: OSMode | None = None
    tf1: Path | None = None
    tf2: Path | None = None
    backup: BackupSpec = Field(default_factory=BackupSpec)
    platforms: PlatformSpec = Field(default_factory=PlatformSpec)
    ports: PortsSpec = Field(default_factory=PortsSpec)
    roms: RomsSpec = Field(default_factory=RomsSpec)
    game_data_sources: dict[str, Path] = {}          # port id -> folder with owned game files

    @classmethod
    def load(cls, path: Path) -> "Profile":
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls.model_validate(data)

    def dump(self, path: Path) -> None:
        data = self.model_dump(mode="json", exclude_none=True)
        Path(path).write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
