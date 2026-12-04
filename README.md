# rg35xx-provisioner

Back up, configure and provision SD cards for the **Anbernic RG35XX** family (1-card or TF1/TF2 2-card). Python 3.12 + Typer/Rich/httpx/pydantic, shipped as a single-file executable via PyInstaller.

## Firmware modes (`--os`)

| Mode | For | Card layout the tool uses |
|---|---|---|
| `garlicos` | GarlicOS 1.x, original RG35XX | `CFW/` (config, skin, retroarch), `Roms/`, `BIOS/`, `Saves/` |
| `garlicos2` | GarlicOS 2.x, RG35XX **Plus / H / SP** | GarlicOS card: `boot/` (protected), `Library/<system>/`, `Library/Apps/` (ports/homebrew), `RetroArch/{system,saves,states}`; falls back to a root `BIOS/` folder if that is what the card has. In a two-card setup TF1 is the untouched stock card (`dmenu`, `device-resources`, ...) and TF2 is the GarlicOS card |
| `stock` | Anbernic stock firmware | `Roms/`, `bios/`, `save/`, `saves_RA/`, `states_RA/` |

GarlicOS 2 is deliberately conservative: it only writes to existing `Library/<system>` folders, `Library/Apps`, `RetroArch/system|saves|states` and a root `BIOS/` (it never invents system folder names), and `configs`, `cores` and `themes` backups are skipped because their location is not confirmed. BIOS is taken from `RetroArch/system` first, then `BIOS/` (both are backed up when both exist); saves come from `RetroArch/saves` and `RetroArch/states` (copied as-is, per-core subfolders included) plus any save files beside the games under `Library/`. Ports install to `Library/Apps` when that folder exists. Run `inspect` on your card to settle that (below).

## Guided GUI (easiest way in)

Double-click `rg35xx-provisioner-gui.exe` (or run `rg35xx-provisioner gui`). A step-by-step wizard walks you through:

1. **Start** - set up a card, back up only, or restore; pick GarlicOS 2 (Plus/H/SP), GarlicOS 1 or Stock OS.
2. **Cards** - pick TF1 (and optional TF2) from detected drives or browse; the layout is checked and a firmware mismatch is flagged. **Inspect card(s)** produces a read-only report (and a shareable JSON file).
3. **Steps** - tick backup / platforms / ports / ROMs. Pages you don't need are skipped.
4. **Backup, Platforms and cores, Ports, Game data, ROMs** - checklists built from what is actually on the card (per-platform and per-core backup, a core per platform, a compatible-ports list, a folder per port for game files you own, ROM folders and collision rule).
5. **Review** - plain-language summary; optionally save the choices as a `provision-profile.yaml` for repeat CLI runs.
6. **Preview, then Apply** - Preview fills a **Changes** table (will copy / overwrite / create, with sizes) and a log without touching the card; Apply is only enabled after a preview and asks for confirmation. Any "add your own game data" checklist is shown at the end.

The GUI uses the same engine as the CLI, so the safety rules below apply identically. On Linux the GUI needs Tk (`sudo apt install python3-tk`).

## Commands

| Command | Purpose |
|---|---|
| `gui` | Open the guided wizard |
| `init [file] [-i]` | Create `provision-profile.yaml` (asks GarlicOS vs Stock OS); `-i` walks through backup categories, platforms, cores, port sources + ports, ROM folders |
| `scan [--tf1 --tf2 --os]` | List removable drives, validate card layouts, warn on OS mismatch |
| `inspect <card> [--out report.json]` | **Read-only** report of what is really on a card: top-level folders, system folders, where save files sit, where libretro cores live, `coremapping.json` structure. Folder names and counts only, no ROM file names |
| `backup [-i]` | Timestamped snapshot (`dir`, `zip`, `tar.zst`) of `saves bios configs cores roms themes`; `-i` adds per-platform and per-core checklists built from what is on the card |
| `restore <snapshot>` | Restore categories; refuses if snapshot OS != target OS |
| `platforms [-i] [--save]` | Create platform folders; `-i` picks platforms, then a core per platform from the cores on TF1 (GarlicOS) |
| `ports list` / `ports install [-i] [--save]` | Fetch manifests / GitHub releases, filter by OS + arch; `-i` shows a checklist of compatible ports |
| `roms` | Migrate ROMs from `--rom-source` folders into `Roms/<PLATFORM>/` |
| `apply [-i] [--save]` | Full profile run: backup -> platforms/cores -> ports -> ROMs -> checklist; `-i` runs the platform/core/port pickers first |
| `check-card <path>` | **Read-only** microSD safeguard check: which physical disk the path is on and whether the tool will write to it |
| `install-garlicos2 --tf2 --init-script --rootfs [--tf1 --bootloader]` | Install GarlicOS 2 by **copying files** onto cards you already formatted exFAT (see below) |

Common flags: `--os stock|garlicos|garlicos2` (prompted when omitted and not in the profile), `--tf1`, `--tf2`, `--profile`, `--dry-run` (global or per command), `--yes`, `--cache-dir`.

**Preview first.** Any command that writes to a card (`restore`, `platforms`, `ports install`, `roms`, `apply`) first runs as a dry run and prints the planned changes, then asks "Apply these changes?". Without a terminal it stops after the preview (exit code 2) and tells you to re-run with `--yes`. `--yes` skips the preview and prompt (for scripts); `--dry-run` only previews. `backup` only writes to this PC and is never gated.

Checklists accept `1,3-5`, `all`, `none`, or blank to keep the ticked defaults (defaults come from the profile, else from what already exists on the card). `-i` always prompts, even without a terminal; `--save` writes the picks back to `--profile`.

```powershell
rg35xx-provisioner --dry-run apply --profile my-rg35xx.yaml --tf1 E:\ --tf2 F:\
rg35xx-provisioner backup --os garlicos --tf1 E:\ -c saves -c configs --format zip
rg35xx-provisioner restore 2026-12-03_101500 --os garlicos --tf1 E:\
```

## Installing GarlicOS 2 (file copy, microSD only)

GarlicOS 2 is installed by copying files, not by writing a disk image. `install-garlicos2` does exactly that, using files **you download yourself** from the official GarlicOS repos (nothing is downloaded or bundled; check each project's licence):

1. Format the GarlicOS card (TF2) as **exFAT** yourself. The tool never formats or images a disk.
2. Get the `init` file (GarlicOS/init_template), the armhf rootfs (GarlicOS/buildroot release) and, optionally, the bootloader for the stock card (GarlicOS/bootloader_anbernic_rg35xxplus).
3. Run: `rg35xx-provisioner install-garlicos2 --tf2 E:\ --init-script init --rootfs rootfs.7z [--tf1 F:\ --bootloader bootloader.zip]` (`.7z` needs 7-Zip installed, or pass the extracted folder).

It previews every file first, then asks you to type the card's size to confirm (or pass `--confirm-disk "29.7 GB"`, once per card). It writes only to `TF2/boot/` and, with `--bootloader`, the two bootloader entries (`device-resources`, `dmenu.bin`) on TF1; every other path raises `SafetyError`.

**microSD-only safeguard.** Before writing, the OS is asked which physical disk the card path lives on. Writing is refused unless the disk: is an SD/MMC card (or a removable USB card reader; a warning is shown because a USB stick looks the same), is not the system/boot disk or disk 0, and is between 2 GB and 1 TiB. Network/UNC paths, fixed/NVMe/SATA disks and non-removable USB drives are refused. TF1 and TF2 must be different disks, and TF2 must already be exFAT. Try it with `check-card E:\`.

Not covered: GarlicOS 1 and the stock firmware are raw disk images; use balenaEtcher or Rufus for those (they have their own system-drive protection). Verified on this PC only that `check-card` correctly refuses the system drive; no real SD card has been tried, and the exact init/rootfs file layout is taken from the GarlicOS READMEs, not tested on a device.

## Safety model
- All writes go through one layer (`fsops.Ops`): dry-run, collision rules, LF enforcement for `.sh`, junk-file filtering.
- A path guard allow-lists writable areas per OS. GarlicOS 1: `Roms/ BIOS/ Saves/ CFW/config CFW/skin CFW/retroarch/.retroarch/cores`; boot files and every other `CFW/` path raise `SafetyError`. GarlicOS 2: only `Library/`, `BIOS/` and `RetroArch/system|saves|states` (not `RetroArch/screenshots`/`thumbnails`); `boot/` and the stock card's bootloader files are protected. Stock: `Roms BIOS save saves_RA states_RA Themes Config Cores`.
- The tool never deletes files. `coremapping.json` gets a `.bak` first. Stock config changes ask for confirmation.
- Archive extraction rejects path traversal; downloads verify `sha256` when the manifest gives one.

## Assumptions to verify on real hardware
I could not test against a physical device or the firmware images. These are encoded in `src/rg35xx_provisioner/oslayout.py` and are meant to be adjusted:
- GarlicOS 1 layout (`CFW/{retroarch,config,lang,skin}`, `Roms/`, `BIOS/`, `Saves/`) comes from your spec; the cores path `CFW/retroarch/.retroarch/cores` and a flat `"ARCADE": "<core>.so"` style `coremapping.json` are confirmed by public guides. Where GarlicOS 1 keeps `Saves/` is not confirmed by any source I found.
- GarlicOS 2 layout is documented by two sources that disagree. The official GarlicOS/buildroot README: exFAT card, `boot/`, first boot creates `RetroArch/{system,saves,states,screenshots,thumbnails}` and `Library/<system>/` (each defined by a `config.xml`), BIOS in `RetroArch/system`, homebrew in `Library/Apps`. The third-party RetroHandheldHQ guide (updated Sept 2026): BIOS in a root `BIOS/`, saves copied beside the games. The tool supports both: BIOS from `RetroArch/system` then `BIOS/`, saves from `RetroArch/saves`+`states` and from save files under `Library/`, ports to `Library/Apps`. **Still unverified by any source**: the `config.xml` format, how cores are assigned to systems, whether saves are per-core folders (the tree is copied as-is), the launch-script format for `Library/Apps` (extension, shebang, line endings), second-card behaviour, and where cores/config/themes live. Port architecture is not guessed (no filtering unless you set `ports.arch`). Run `inspect` on your card and the layout can be corrected from the report.
- Stock layout, verified from public guides: `Roms/<system>`, `bios/`, and saves split across `save/`, `saves_RA/` (RetroArch saves) and `states_RA/` (save states); the `saves` category covers all three. Still unverified: `Themes/ Config/ Cores/` on stock, and whether stock reads `Imgs/` box art (off by default; opt in with `roms.force_images: true`). Stock has no editable core map here, so `platforms.cores` is ignored for stock. DS (Drastic) saves on the RG35XX Plus reportedly live in the device's Linux root filesystem, not on the card, so they are not backed up.
- No port sources ship by default. Add your own in the profile (see `examples/`). The example manifest URL is a placeholder.

## Develop / build
```powershell
python -m venv .venv; .\.venv\Scripts\pip install -e ".[dev]"; .\.venv\Scripts\pytest
.\build_windows.ps1        # dist\rg35xx-provisioner.exe (CLI) + dist\rg35xx-provisioner-gui.exe (wizard)
```
```bash
./build_linux.sh           # run on each arch (x86_64, arm64); PyInstaller can't cross-compile
```
`.github/workflows/release.yml` builds the CLI and the windowed GUI for Windows x64, Linux x86_64 and Linux arm64 on `v*` tags (Linux installs Tk and runs the tests under `xvfb`). The workflow has not been run yet.
