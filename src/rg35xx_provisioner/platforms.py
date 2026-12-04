"""Platform folder + core mapping management."""
from __future__ import annotations

import json

from .context import Ctx, UsageError
from .oslayout import OSMode, PLATFORMS


def apply_platforms(ctx: Ctx) -> list[str]:
    """Create enabled platform folders; on GarlicOS also update CFW/config/coremapping.json (with .bak).

    Never deletes or disables anything: platforms not listed are left untouched.
    Returns human-readable notes for the post-run summary.
    """
    spec = ctx.profile.platforms
    notes: list[str] = []
    res = ctx.resolver
    for code in spec.enabled:
        if code.upper() not in PLATFORMS:
            raise UsageError(f"unknown platform code {code!r}; known: {', '.join(PLATFORMS)}")
    for code in [c.upper() for c in spec.enabled]:
        if res.layout.discover_platform_dirs and not res.roms_dir(code).is_dir():
            notes.append(f"{code}: no matching folder in {res.layout.roms}/ - GarlicOS 2 creates system folders "
                         "itself (boot it once, or create the folder with the firmware's own name).")
            continue
        ctx.ops.mkdir(res.roms_dir(code))
        if (res.layout.supports_imgs or ctx.profile.roms.force_images) and code != "PORTS":
            ctx.ops.mkdir(res.roms_dir(code) / "Imgs")

    if not spec.cores:
        return notes
    if res.layout.coremapping is None:
        notes.append(f"{ctx.os_mode.label} has no known editable core mapping; 'platforms.cores' was ignored.")
        return notes

    path = res.coremapping_path()
    assert path is not None
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise UsageError(f"{path} is not valid JSON ({e}); refusing to overwrite it.")
        if not isinstance(data, dict):
            raise UsageError(f"{path} has an unexpected structure; refusing to overwrite it.")
    changed = False
    cores_dir = res.cores_dir()
    for code, core in spec.cores.items():
        code = code.upper()
        if code not in PLATFORMS:
            raise UsageError(f"unknown platform code {code!r} in platforms.cores")
        if cores_dir.is_dir() and not (cores_dir / core).exists():
            notes.append(f"core '{core}' for {code} not found in {cores_dir}")
        cur = data.get(code)
        if isinstance(cur, dict):
            if cur.get("core") != core:
                cur["core"] = core; changed = True
        elif cur != core:
            data[code] = core; changed = True
    if changed:
        ctx.ops.backup_file(path)
        ctx.ops.write_bytes(path, (json.dumps(data, indent=2) + "\n").encode(), note="coremapping")
        notes.append(f"updated {path.name} ({len(spec.cores)} mapping(s); .bak written)")
    return notes
