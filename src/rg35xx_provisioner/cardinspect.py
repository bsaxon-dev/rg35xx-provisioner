"""Read-only card inspector: reports what is actually on a card so layout guesses can be confirmed.

Never writes to the card. The report lists folder structure and counts, not ROM/game file names, so it
is reasonable to share. Config files named coremapping*.json are summarised (keys and value types).
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from pathlib import Path

from .detect import guess_os
from .oslayout import SAVE_FILE_RE, resolve_platform_name

MAX_ENTRIES = 300_000
TREE_DEPTH = 3
CORE_RE = re.compile(r"_libretro\.(so|dll|dylib)$", re.I)
ROM_CONTAINERS = {"roms", "library"}


def _summarise_json(p: Path) -> dict:
    out: dict = {"path": p.as_posix(), "bytes": p.stat().st_size}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        out["error"] = f"unreadable as JSON: {e}"
        return out
    out["top_level_type"] = type(data).__name__
    if isinstance(data, dict):
        out["key_count"] = len(data)
        out["value_types"] = dict(Counter(type(v).__name__ for v in data.values()))
        out["sample"] = {str(k): (v if isinstance(v, (str, int, float, bool)) or v is None else f"<{type(v).__name__}>")
                         for k, v in list(data.items())[:12]}
    elif isinstance(data, list):
        out["item_count"] = len(data)
        out["sample"] = [x if isinstance(x, (str, int, float)) else f"<{type(x).__name__}>" for x in data[:8]]
    return out


def inspect_card(root: Path) -> dict:
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"not a folder: {root}")
    tree: dict[str, dict] = {}
    save_dirs: Counter = Counter()
    save_exts: Counter = Counter()
    core_dirs: dict[str, list[str]] = {}
    coremaps: list[Path] = []
    entries = 0
    truncated = False

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in ("System Volume Information", "$RECYCLE.BIN"))
        d = Path(dirpath)
        rel = d.relative_to(root)
        parts = rel.parts
        depth = len(parts)
        key = "/".join(parts[:TREE_DEPTH]) or "."
        node = tree.setdefault(key, {"path": key, "dirs": 0, "files": 0, "ext": Counter()})
        if depth <= TREE_DEPTH:
            node["dirs"] += len(dirnames) if depth < TREE_DEPTH else 0
        for f in filenames:
            entries += 1
            node["files"] += 1
            ext = Path(f).suffix.lower() or "(none)"
            node["ext"][ext] += 1
            if SAVE_FILE_RE.search(f):
                save_exts[ext if not ext.startswith(".state") else ".state*"] += 1
                save_dirs["/".join(parts) or "."] += 1
            if CORE_RE.search(f):
                core_dirs.setdefault("/".join(parts) or ".", []).append(f)
            if f.lower().startswith("coremapping") and f.lower().endswith(".json"):
                coremaps.append(d / f)
        if entries > MAX_ENTRIES:
            truncated = True
            break

    top = []
    for c in sorted(root.iterdir(), key=lambda x: x.name.lower()):
        top.append({"name": c.name, "type": "dir" if c.is_dir() else "file",
                    **({} if c.is_dir() else {"bytes": c.stat().st_size})})

    containers = {}
    for c in root.iterdir():
        if c.is_dir() and c.name.lower() in ROM_CONTAINERS:
            containers[c.name] = [{"folder": s.name, "platform": resolve_platform_name(s.name),
                                   "files": sum(1 for _ in s.rglob("*") if _.is_file())}
                                  for s in sorted(c.iterdir()) if s.is_dir()]

    bios = [str(Path(p).as_posix()) for p in tree if Path(p).name.lower() == "bios"]
    guessed = guess_os(root)
    return {
        "card_name": root.name or str(root),
        "guessed_firmware": guessed.value if guessed else None,
        "top_level": top,
        "rom_containers": containers,
        "tree": [{**{k: v for k, v in n.items() if k != "ext"}, "top_extensions": n["ext"].most_common(5)}
                 for _, n in sorted(tree.items())],
        "save_like_files": {"by_extension": dict(save_exts),
                            "folders": dict(save_dirs.most_common(20))},
        "libretro_core_folders": {k: {"count": len(v), "examples": sorted(v)[:5]} for k, v in core_dirs.items()},
        "coremapping_files": [_summarise_json(p) for p in coremaps],
        "bios_folders": bios,
        "truncated": truncated,
    }


def format_report(rep: dict) -> str:
    L = [f"Card: {rep['card_name']}   looks like: {rep['guessed_firmware'] or 'unrecognised'}", "", "Top level:"]
    for t in rep["top_level"]:
        L.append(f"  {'[dir] ' if t['type'] == 'dir' else '[file]'} {t['name']}")
    for name, items in rep["rom_containers"].items():
        L += ["", f"{name}/ system folders ({len(items)}):"]
        for i in items:
            L.append(f"  {i['folder']:<28} -> {i['platform'] or '?'}   ({i['files']} files)")
    s = rep["save_like_files"]
    L += ["", "Save-like files (.srm/.sav/.state*): " + (", ".join(f"{k} x{v}" for k, v in s["by_extension"].items()) or "none")]
    for f, n in s["folders"].items():
        L.append(f"  in {f}  ({n})")
    L += ["", "Libretro core folders: " + ("none found" if not rep["libretro_core_folders"] else "")]
    for f, d in rep["libretro_core_folders"].items():
        L.append(f"  {f}  ({d['count']} cores, e.g. {', '.join(d['examples'][:3])})")
    L += ["", "coremapping files: " + ("none found" if not rep["coremapping_files"] else "")]
    for c in rep["coremapping_files"]:
        L.append(f"  {c['path']}: {c.get('top_level_type', '?')}, {c.get('key_count', c.get('item_count', '?'))} entries, "
                 f"value types {c.get('value_types', '?')}")
        for k, v in list(c.get("sample", {}).items() if isinstance(c.get("sample"), dict) else [])[:5]:
            L.append(f"      {k}: {v}")
    L += ["", "BIOS folders: " + (", ".join(rep["bios_folders"]) or "none found")]
    if rep["truncated"]:
        L.append("\n(card was very large; scan stopped early, counts are partial)")
    return "\n".join(L)
