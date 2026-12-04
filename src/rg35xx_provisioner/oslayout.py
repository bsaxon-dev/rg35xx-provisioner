"""OS layouts (GarlicOS vs Stock), platform catalogue and the TF1/TF2 path resolver."""
from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field
from pathlib import Path


class OSMode(str, enum.Enum):
    GARLICOS = "garlicos"      # GarlicOS 1.x (original RG35XX): CFW/, Roms/, BIOS/, Saves/
    GARLICOS2 = "garlicos2"    # GarlicOS 2.x (RG35XX Plus/H/SP): boot/, Library/<system>, RetroArch/{system,saves,states}
    STOCK = "stock"

    @property
    def label(self) -> str:
        return {
            OSMode.GARLICOS: "GarlicOS 1 (original RG35XX)",
            OSMode.GARLICOS2: "GarlicOS 2 (RG35XX Plus/H/SP)",
            OSMode.STOCK: "Stock OS (Anbernic firmware)",
        }[self]


def default_arch(os_mode: OSMode) -> str | None:
    """Port architecture to filter by when the profile does not say. None = do not filter.
    GarlicOS 2 userland bitness is unconfirmed, so it is deliberately not guessed."""
    return "armhf" if os_mode is OSMode.GARLICOS else None


class SafetyError(RuntimeError):
    """Raised when an operation would touch a protected firmware/boot path."""


# --------------------------------------------------------------------------- platforms
@dataclass(frozen=True)
class Platform:
    code: str
    name: str
    extensions: frozenset[str]
    aliases: tuple[str, ...] = ()


def _p(code, name, exts, aliases=()):
    return Platform(code, name, frozenset(exts), tuple(a.lower() for a in aliases))


PLATFORMS: dict[str, Platform] = {
    p.code: p
    for p in [
        _p("FC", "Nintendo NES / Famicom", ["nes", "fds", "unf", "unif"], ["nes", "famicom", "fc"]),
        _p("SFC", "Super Nintendo", ["sfc", "smc", "fig", "swc"], ["snes", "sfc", "super nintendo", "superfamicom"]),
        _p("GB", "Game Boy", ["gb"], ["gameboy", "game boy", "gb"]),
        _p("GBC", "Game Boy Color", ["gbc"], ["gameboycolor", "gbc"]),
        _p("GBA", "Game Boy Advance", ["gba"], ["gameboyadvance", "gba"]),
        _p("MD", "Sega Mega Drive / Genesis", ["md", "gen", "smd"], ["genesis", "megadrive", "mega drive", "md"]),
        _p("SMS", "Sega Master System", ["sms"], ["mastersystem", "master system", "sms"]),
        _p("GG", "Sega Game Gear", ["gg"], ["gamegear", "game gear", "gg"]),
        _p("PCE", "PC Engine / TurboGrafx-16", ["pce", "sgx"], ["pcengine", "turbografx", "tg16", "pce"]),
        _p("PS", "Sony PlayStation", ["pbp", "ccd", "img", "mdf"], ["psx", "ps1", "playstation", "ps"]),
        _p("ARCADE", "Arcade (MAME/FBNeo)", [], ["mame", "fba", "fbneo", "arcade"]),
        _p("NEOGEO", "Neo Geo", [], ["neo geo", "neo-geo", "neogeo"]),
        _p("PORTS", "Homebrew / PC ports", ["sh"], ["ports", "port"]),
    ]
}

# Extensions shared by several platforms: the platform must come from the folder name.
AMBIGUOUS_EXTENSIONS = frozenset({"zip", "7z", "chd", "bin", "cue", "iso", "m3u"})
# Shared extension lists used to accept files in a platform folder.
SHARED_EXTENSIONS: dict[str, frozenset[str]] = {
    "FC": frozenset({"zip", "7z"}),
    "SFC": frozenset({"zip", "7z"}),
    "GB": frozenset({"zip", "7z"}),
    "GBC": frozenset({"zip", "7z"}),
    "GBA": frozenset({"zip", "7z"}),
    "MD": frozenset({"zip", "7z", "bin"}),
    "SMS": frozenset({"zip", "7z"}),
    "GG": frozenset({"zip", "7z"}),
    "PCE": frozenset({"zip", "7z", "chd", "cue", "bin"}),
    "PS": frozenset({"chd", "cue", "bin", "iso", "m3u", "zip"}),
    "ARCADE": frozenset({"zip", "7z", "chd"}),
    "NEOGEO": frozenset({"zip", "7z"}),
    "PORTS": frozenset({"zip"}),
}

JUNK_FILES = frozenset({".ds_store", "thumbs.db", "desktop.ini", ".gitkeep"})


def platform_extensions(code: str, overrides: dict[str, list[str]] | None = None) -> frozenset[str]:
    if overrides and code in overrides:
        return frozenset(e.lower().lstrip(".") for e in overrides[code])
    return PLATFORMS[code].extensions | SHARED_EXTENSIONS.get(code, frozenset())


def _norm_name(name: str) -> str:
    return re.sub(r"[\s_\-]+", "", name.strip().lower())


def resolve_platform_name(name: str, extra_aliases: dict[str, str] | None = None) -> str | None:
    """Map a folder name ('Game Boy Advance', 'snes', 'GBA') to a canonical platform code, or None."""
    key = _norm_name(name)
    if extra_aliases:
        for alias, code in extra_aliases.items():
            if _norm_name(alias) == key and code.upper() in PLATFORMS:
                return code.upper()
    for code, plat in PLATFORMS.items():
        if key == code.lower() or key in {_norm_name(a) for a in plat.aliases} | {_norm_name(plat.name)}:
            return code
    return None


# Save-like files (RetroArch .srm / .state[N] / .state.auto, plus .sav/.rtc). Used where saves sit
# beside the games (GarlicOS 2: "copy .srm and state files into the matching folders under Library").
SAVE_FILE_RE = re.compile(r"\.(srm|sav|rtc|state\d*|state\.auto)$", re.I)


# --------------------------------------------------------------------------- layouts
@dataclass(frozen=True)
class Layout:
    os_mode: OSMode
    roms: str
    bios: str
    saves: tuple[str, ...]            # candidate names, first is default
    system_markers: tuple[str, ...]   # directories expected on TF1
    data_markers: tuple[str, ...]     # directories expected on TF2
    config_dir: str | None            # relative to TF1; None = unknown/unsupported
    cores_dir: str | None
    themes_dir: str | None
    coremapping: str | None
    supports_imgs: bool
    # top-level dirs on a card that this tool may ever write into.
    writable_top: frozenset[str] = field(default_factory=frozenset)
    # relative prefixes (below a card root) that are writable even if nested in a protected dir.
    writable_nested: tuple[str, ...] = ()
    # firmware-ish names at the card root that must never be modified or removed.
    protected_root_names: frozenset[str] = frozenset()
    # GarlicOS 2: platform folders are created by the firmware with names we do not control, so
    # destinations are discovered (by alias) and never invented.
    discover_platform_dirs: bool = False
    # Saves live next to the games instead of in their own folder.
    saves_in_roms: bool = False
    # Backup categories this layout cannot back up because their location is unconfirmed.
    unsupported: tuple[str, ...] = ()
    # Extra BIOS locations (relative to a card root), most preferred first. Empty = just `bios`.
    bios_candidates: tuple[str, ...] = ()
    # Where ports/homebrew go (relative to the data card root). None = the PORTS system folder under `roms`.
    ports_subdir: str | None = None


GARLICOS = Layout(
    os_mode=OSMode.GARLICOS,
    roms="Roms", bios="BIOS", saves=("Saves",),
    system_markers=("CFW", "Roms", "BIOS", "Saves"),
    data_markers=("Roms", "BIOS", "Saves"),
    config_dir="CFW/config", cores_dir="CFW/retroarch/.retroarch/cores", themes_dir="CFW/skin",
    coremapping="CFW/config/coremapping.json",
    supports_imgs=True,
    writable_top=frozenset({"roms", "bios", "saves"}),
    writable_nested=("cfw/config", "cfw/skin", "cfw/retroarch/.retroarch/cores"),
    protected_root_names=frozenset({"cfw", "zimage", "boot", "boot.ini", "uimage", "dtb", "gmenu2x", "rootfs.img"}),
)

STOCK = Layout(
    os_mode=OSMode.STOCK,
    # Verified (retrogamecorps / retrohandhelds guides): standalone emulators use save/<Roms>/<sys>,
    # RetroArch uses saves_RA/ and states_RA/. All three belong to the "saves" category.
    roms="Roms", bios="BIOS", saves=("save", "Saves", "saves_RA", "states_RA"),
    system_markers=("Roms", "BIOS"),
    data_markers=("Roms", "BIOS"),
    config_dir="Config", cores_dir="Cores", themes_dir="Themes",
    coremapping=None,
    supports_imgs=False,  # unverified for stock; opt in with roms.force_images
    writable_top=frozenset({"roms", "bios", "saves", "save", "saves_ra", "states_ra", "themes", "config", "cores", "emus"}),
    writable_nested=(),
    protected_root_names=frozenset({"zimage", "boot", "boot.ini", "uimage", "dtb", "rootfs.img", "system", "firmware"}),
)

# GarlicOS 2 (RG35XX Plus/H/SP). Two sources, which disagree:
#  * Official GarlicOS/buildroot README: exFAT card with boot/; first boot creates RetroArch/{system,saves,
#    states,screenshots,thumbnails}, Library/<system>/ (each defined by a config.xml) and Library/Apps
#    (homebrew). BIOS goes in RetroArch/system.
#  * RetroHandheldHQ guide (third party): BIOS at the card root BIOS/, saves copied beside the games.
# So BIOS is looked up in RetroArch/system first, then BIOS/ (both are backed up if both exist); saves are
# taken from RetroArch/saves + RetroArch/states AND from save-like files under Library/. The stock card
# keeps dmenu/device-resources/Copying/ReadMe and must not be touched. NOT stated by any source: the
# config.xml format, core assignment, whether saves are per-core folders, launch-script format; so
# configs/cores/themes stay unsupported until `inspect` output from a real card says otherwise.
GARLICOS2 = Layout(
    os_mode=OSMode.GARLICOS2,
    roms="Library", bios="RetroArch/system", saves=("RetroArch/saves", "RetroArch/states"),
    system_markers=("boot", "Library"),
    data_markers=("boot", "Library"),
    config_dir=None, cores_dir=None, themes_dir=None, coremapping=None,
    supports_imgs=False,
    writable_top=frozenset({"library", "bios"}),
    # only the three RetroArch subfolders we use; screenshots/thumbnails and everything else stay untouched
    writable_nested=("retroarch/system", "retroarch/saves", "retroarch/states"),
    bios_candidates=("RetroArch/system", "BIOS"),
    ports_subdir="Library/Apps",
    protected_root_names=frozenset({"boot", "dmenu", "copying", "readme", "device-resources"}),
    discover_platform_dirs=True,
    saves_in_roms=True,
    unsupported=("configs", "cores", "themes"),
)

LAYOUTS = {OSMode.GARLICOS: GARLICOS, OSMode.GARLICOS2: GARLICOS2, OSMode.STOCK: STOCK}


def ci_child(root: Path, name: str) -> Path:
    """Case-insensitive child lookup (FAT cards vs Linux mounts); returns root/name if absent."""
    try:
        for c in root.iterdir():
            if c.name.lower() == name.lower():
                return c
    except OSError:
        pass
    return root / name


# --------------------------------------------------------------------------- resolver
class Resolver:
    """Resolves every on-card path for the selected OS and TF1/TF2 topology.

    TF1 always holds the OS/system files. In two-card mode the user-data trees
    (Roms, BIOS, Saves, Ports) are routed to TF2.
    """

    def __init__(self, os_mode: OSMode, tf1: Path, tf2: Path | None = None):
        self.os_mode = os_mode
        self.layout = LAYOUTS[os_mode]
        self.tf1 = Path(tf1)
        self.tf2 = Path(tf2) if tf2 else None

    @property
    def dual(self) -> bool:
        return self.tf2 is not None

    @property
    def system_root(self) -> Path:
        return self.tf1

    @property
    def data_root(self) -> Path:
        return self.tf2 or self.tf1

    def data_roots(self) -> list[tuple[str, Path]]:
        out = [("tf1", self.tf1)]
        if self.tf2:
            out.append(("tf2", self.tf2))
        return out

    def card_root(self, label: str) -> Path:
        return self.tf2 if label == "tf2" and self.tf2 else self.tf1

    def roms_dir(self, platform: str | None = None, root: Path | None = None) -> Path:
        base = ci_child(root or self.data_root, self.layout.roms)
        if not platform:
            return base
        if self.layout.discover_platform_dirs and base.is_dir():
            for child in sorted(base.iterdir()):
                if child.is_dir() and resolve_platform_name(child.name) == platform.upper():
                    return child
        return ci_child(base, platform)

    def ports_dir(self) -> Path:
        if self.layout.ports_subdir:
            return self.rel_dir(self.layout.ports_subdir, self.data_root)
        return self.roms_dir("PORTS")

    def bios_dirs(self, root: Path | None = None) -> list[Path]:
        """Every existing BIOS folder, preferred first (GarlicOS 2 can have RetroArch/system and BIOS/)."""
        r = root or self.data_root
        names = self.layout.bios_candidates or (self.layout.bios,)
        return [p for p in (self.rel_dir(n, r) for n in names) if p.is_dir()]

    def bios_dir(self, root: Path | None = None) -> Path:
        """The BIOS folder to use: the first existing candidate, else the preferred (default) one."""
        found = self.bios_dirs(root)
        return found[0] if found else self.rel_dir(self.layout.bios, root or self.data_root)

    def saves_dir(self, root: Path | None = None) -> Path:
        r = root or self.data_root
        for n in self.layout.saves:
            c = self.rel_dir(n, r)
            if c.exists():
                return c
        return self.rel_dir(self.layout.saves[0], r) if self.layout.saves else r

    def rel_dir(self, rel: str, root: Path | None = None) -> Path:
        """Case-insensitive lookup of a '/'-separated path below a card root (default: TF1)."""
        p = root or self.system_root
        for part in rel.split("/"):
            p = ci_child(p, part)
        return p

    def saves_dirs(self, root: Path | None = None) -> list[Path]:
        """Every existing save/state directory (stock splits saves across several)."""
        r = root or self.data_root
        seen: dict[str, Path] = {}
        for n in self.layout.saves:
            c = self.rel_dir(n, r)
            if c.is_dir():
                seen.setdefault(n.lower(), c)
        return list(seen.values())

    def config_dir(self) -> Path | None:
        return self.rel_dir(self.layout.config_dir) if self.layout.config_dir else None

    def cores_dir(self) -> Path | None:
        return self.rel_dir(self.layout.cores_dir) if self.layout.cores_dir else None

    def themes_dir(self) -> Path | None:
        return self.rel_dir(self.layout.themes_dir) if self.layout.themes_dir else None

    def coremapping_path(self) -> Path | None:
        return self.rel_dir(self.layout.coremapping) if self.layout.coremapping else None

    # ------------------------------------------------------------------ safety
    def card_of(self, path: Path) -> Path | None:
        p = _norm(path)
        for root in (self.tf1, self.tf2):
            if root is not None:
                r = _norm(root)
                if p == r or r in p.parents:
                    return root
        return None

    def check_writable(self, path: Path) -> None:
        """Raise SafetyError unless `path` is inside a location this tool may modify."""
        root = self.card_of(path)
        if root is None:
            return  # outside the SD cards (local cache/backups): not our concern
        rel = _norm(path).relative_to(_norm(root))
        parts = [x.lower() for x in rel.parts]
        if not parts:
            raise SafetyError(f"refusing to write to card root {root}")
        lay = self.layout
        if parts[0] in lay.protected_root_names and not any(
            "/".join(parts).startswith(n) for n in lay.writable_nested
        ):
            raise SafetyError(f"protected firmware path: {path}")
        if parts[0] in lay.writable_top:
            return
        if any("/".join(parts).startswith(n) for n in lay.writable_nested):
            return
        raise SafetyError(
            f"{path} is outside the writable areas for {self.os_mode.value} "
            f"({', '.join(sorted(lay.writable_top))})"
        )

    def is_saves_path(self, path: Path) -> bool:
        root = self.card_of(path)
        if root is None:
            return False
        rel = _norm(path).relative_to(_norm(root))
        joined = "/".join(x.lower() for x in rel.parts)
        return any(joined == s.lower() or joined.startswith(s.lower() + "/") for s in self.layout.saves)


def _norm(p: Path) -> Path:
    return Path(str(Path(p).resolve()).lower()) if _is_case_insensitive() else Path(p).resolve()


def _is_case_insensitive() -> bool:
    import os
    return os.name == "nt"
