"""Tkinter guided wizard for rg35xx-provisioner.

Flow: Start -> Cards -> [What to do] -> [Backup] -> [Platforms/cores] -> [Ports] -> [ROMs]
      -> Review -> Run (dry-run preview first, then apply).  Restore has its own short path.
Everything that touches the cards runs through the same engine as the CLI (workflow.run_job).
"""
from __future__ import annotations

import json
import queue
import tempfile
import threading
import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from rich.console import Console

from . import __version__
from .backup import available_cores, available_platforms
from .cardinspect import format_report, inspect_card
from .context import DEFAULT_CACHE, UsageError, build_ctx
from .detect import list_drives, validate_card
from .models import CATEGORIES, PortSource, Profile
from .oslayout import PLATFORMS, OSMode, Resolver
from .ports import _find_file, effective_arch, load_catalog
from .fsops import human
from .workflow import STEP_ORDER, Job, run_job

PAD = 10
CATEGORY_HELP = {
    "saves": "Save files and save states (recommended - the one thing you can't re-download)",
    "bios": "BIOS files",
    "configs": "Emulator / frontend configuration",
    "cores": "RetroArch cores / emulators",
    "roms": "Game folders (can be large)",
    "themes": "Themes and boot logos",
}
STEP_HELP = {
    "backup": "Back up selected parts of the card to this PC first",
    "platforms": "Create platform folders and choose emulator cores",
    "ports": "Download and install homebrew / PC ports",
    "roms": "Copy ROMs from folders on this PC onto the card",
}


# --------------------------------------------------------------------------- state
@dataclass
class WizardState:
    mode: str = "provision"                      # provision | backup | restore
    os_mode: OSMode | None = None
    tf1: str = ""
    tf2: str = ""
    steps: set[str] = field(default_factory=lambda: {"backup", "platforms", "ports", "roms"})
    profile: Profile = field(default_factory=Profile)
    snapshot: str = ""
    restore_categories: list[str] | None = None
    restore_collision: str = "overwrite-newer"
    cache: Path = DEFAULT_CACHE
    catalog: dict = field(default_factory=dict)   # port id -> Port, filled by the Ports page

    def sync_profile(self) -> None:
        self.profile.os_mode = self.os_mode
        self.profile.tf1 = Path(self.tf1) if self.tf1 else None
        self.profile.tf2 = Path(self.tf2) if self.tf2 else None

    def job(self) -> Job:
        return Job(self.mode, set(self.steps), self.snapshot, self.restore_categories, self.restore_collision)

    def resolver(self) -> Resolver | None:
        if not (self.os_mode and self.tf1):
            return None
        return Resolver(self.os_mode, Path(self.tf1), Path(self.tf2) if self.tf2 else None)

    def make_ctx(self, console: Console, dry_run: bool):
        """Round-trip through a profile file so the GUI uses exactly the CLI's context building."""
        self.sync_profile()
        self.cache.mkdir(parents=True, exist_ok=True)
        fd = tempfile.NamedTemporaryFile("w", suffix=".yaml", dir=self.cache, delete=False)
        fd.close()
        path = Path(fd.name)
        try:
            self.profile.dump(path)
            return build_ctx(profile_path=path, tf1=self.profile.tf1, tf2=self.profile.tf2, dry_run=dry_run,
                             yes=True, cache=self.cache, console=console)
        finally:
            path.unlink(missing_ok=True)

    def describe(self) -> str:
        """Plain-language summary shown on the review page."""
        p = self.profile
        topo = "two cards (TF1 system + TF2 data)" if self.tf2 else "one card"
        lines = [f"Firmware:  {self.os_mode.label if self.os_mode else '?'}",
                 f"Cards:     {topo}", f"  TF1 = {self.tf1}"]
        if self.tf2:
            lines.append(f"  TF2 = {self.tf2}")
        lines.append("")
        if self.mode == "restore":
            cats = ", ".join(self.restore_categories) if self.restore_categories else "everything in the snapshot"
            lines += [f"Restore snapshot: {self.snapshot}", f"  parts: {cats}",
                      f"  when a file already exists: {self.restore_collision}"]
            return "\n".join(lines)
        steps = ["backup"] if self.mode == "backup" else [s for s in STEP_ORDER if s in self.steps]
        lines.append("Steps: " + (" -> ".join(steps) or "(none)"))
        if "backup" in steps:
            b = p.backup
            lines.append(f"  Backup: {', '.join(b.categories)} as {b.format} into {b.dir}")
            if b.roms_platforms:
                lines.append(f"    only ROM platforms: {', '.join(b.roms_platforms)}")
            if b.cores:
                lines.append(f"    only cores: {', '.join(b.cores)}")
        if "platforms" in steps:
            lines.append(f"  Platforms: {', '.join(p.platforms.enabled) or '(none)'}")
            for k, v in p.platforms.cores.items():
                lines.append(f"    {k} -> {v}")
        if "ports" in steps:
            lines.append(f"  Ports: {', '.join(p.ports.selected) or '(none)'}")
        if "roms" in steps:
            lines.append(f"  ROM folders: {', '.join(map(str, p.roms.sources)) or '(none)'}  "
                         f"(existing files: {p.roms.collision})")
        return "\n".join(lines)


# --------------------------------------------------------------------------- widgets
class CheckList(ttk.Frame):
    """Scrollable list of checkboxes with optional descriptions."""

    def __init__(self, parent, height: int = 150):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, height=height, highlightthickness=0)
        bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas)
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self.vars: dict[str, tk.BooleanVar] = {}

    def set_items(self, items: list[tuple[str, str]], checked: set[str] | list[str] = ()) -> None:
        for w in self.inner.winfo_children():
            w.destroy()
        self.vars = {}
        for value, label in items:
            v = tk.BooleanVar(value=value in set(checked))
            self.vars[value] = v
            ttk.Checkbutton(self.inner, text=label, variable=v).pack(anchor="w", pady=1)

    def selected(self) -> list[str]:
        return [k for k, v in self.vars.items() if v.get()]

    def set_all(self, flag: bool) -> None:
        for v in self.vars.values():
            v.set(flag)


class PathList(ttk.Frame):
    """Listbox of paths/strings with Add/Remove."""

    def __init__(self, parent, add_cmd, height: int = 5):
        super().__init__(parent)
        self.lb = tk.Listbox(self, height=height, activestyle="none")
        self.lb.pack(side="left", fill="both", expand=True)
        col = ttk.Frame(self)
        col.pack(side="right", padx=(6, 0), fill="y")
        ttk.Button(col, text="Add...", command=add_cmd).pack(fill="x")
        ttk.Button(col, text="Remove", command=self.remove).pack(fill="x", pady=(4, 0))

    def add(self, text: str) -> None:
        if text and text not in self.items():
            self.lb.insert("end", text)

    def remove(self) -> None:
        for i in reversed(self.lb.curselection()):
            self.lb.delete(i)

    def items(self) -> list[str]:
        return list(self.lb.get(0, "end"))

    def set(self, items) -> None:
        self.lb.delete(0, "end")
        for i in items:
            self.add(str(i))


class QueueWriter:
    def __init__(self, q: queue.Queue):
        self.q = q

    def write(self, s: str) -> int:
        self.q.put(s)
        return len(s)

    def flush(self) -> None: ...
    def isatty(self) -> bool: return False


# --------------------------------------------------------------------------- pages
class Page(ttk.Frame):
    title = ""
    blurb = ""

    def __init__(self, wiz: "Wizard"):
        super().__init__(wiz.body, padding=PAD)
        self.wiz, self.s = wiz, wiz.wstate
        ttk.Label(self, text=self.title, font=("TkDefaultFont", 15, "bold")).pack(anchor="w")
        if self.blurb:
            ttk.Label(self, text=self.blurb, wraplength=780, justify="left").pack(anchor="w", pady=(4, PAD))
        self.content = ttk.Frame(self)
        self.content.pack(fill="both", expand=True)
        self.build()

    def build(self) -> None: ...
    def on_show(self) -> None: ...
    def commit(self) -> str | None: return None
    def visible(self) -> bool: return True
    next_label = "Next >"


class StartPage(Page):
    title = "Welcome"
    blurb = ("This wizard prepares an Anbernic RG35XX SD card: backing it up, setting up emulators, installing "
             "ports and copying ROMs. Nothing is written to your card until you press Apply on the last page, "
             "and you can preview every change first.")

    def build(self):
        self.mode = tk.StringVar(value=self.s.mode)
        self.os = tk.StringVar(value=self.s.os_mode.value if self.s.os_mode else "")
        f = ttk.LabelFrame(self.content, text="What would you like to do?", padding=PAD)
        f.pack(fill="x")
        for val, text in (("provision", "Set up a card (backup, emulators, ports, ROMs)"),
                          ("backup", "Back up a card only"),
                          ("restore", "Restore a previous backup onto a card")):
            ttk.Radiobutton(f, text=text, value=val, variable=self.mode).pack(anchor="w")
        g = ttk.LabelFrame(self.content, text="Which firmware is on the card?", padding=PAD)
        g.pack(fill="x", pady=PAD)
        ttk.Radiobutton(g, text="GarlicOS 2 (RG35XX Plus / H / SP: Library folder, boot folder)", value="garlicos2",
                        variable=self.os).pack(anchor="w")
        ttk.Radiobutton(g, text="GarlicOS 1 (original RG35XX: CFW + Roms folders)", value="garlicos",
                        variable=self.os).pack(anchor="w")
        ttk.Radiobutton(g, text="Stock OS (Anbernic stock firmware)", value="stock", variable=self.os).pack(anchor="w")
        ttk.Label(g, text="Not sure? GarlicOS 2 cards have a Library folder; GarlicOS 1 cards have CFW next to Roms.",
                  foreground="gray40").pack(anchor="w", pady=(4, 0))

    def commit(self):
        if not self.os.get():
            return "Please choose which firmware the card uses."
        self.s.mode = self.mode.get()
        self.s.os_mode = OSMode(self.os.get())


class CardsPage(Page):
    title = "Choose your SD card(s)"
    blurb = ("TF1 is the card with the system / firmware. If you use a second card for ROMs, ports and saves, "
             "add it as TF2. Insert the card(s) and pick the drive, or browse to the folder.")

    def build(self):
        self.tf1, self.tf2 = tk.StringVar(value=self.s.tf1), tk.StringVar(value=self.s.tf2)
        self.drives: list = []
        for label, var, optional in (("TF1 (system card)", self.tf1, False), ("TF2 (second card, optional)", self.tf2, True)):
            f = ttk.LabelFrame(self.content, text=label, padding=PAD)
            f.pack(fill="x", pady=(0, PAD))
            ttk.Entry(f, textvariable=var, width=60).pack(side="left", fill="x", expand=True)
            ttk.Button(f, text="Browse...", command=lambda v=var: self._browse(v)).pack(side="left", padx=4)
            if optional:
                ttk.Button(f, text="Clear", command=lambda v=var: v.set("")).pack(side="left")
        row = ttk.Frame(self.content)
        row.pack(fill="x")
        ttk.Button(row, text="Detect removable drives", command=self.detect).pack(side="left")
        self.combo = ttk.Combobox(row, state="readonly", width=40)
        self.combo.pack(side="left", padx=6)
        ttk.Button(row, text="Use as TF1", command=lambda: self._use(self.tf1)).pack(side="left")
        ttk.Button(row, text="Use as TF2", command=lambda: self._use(self.tf2)).pack(side="left", padx=4)
        self.report = tk.Text(self.content, height=8, wrap="word", state="disabled", relief="flat",
                              background=ttk.Style().lookup("TFrame", "background") or "#f0f0f0")
        self.report.pack(fill="both", expand=True, pady=PAD)
        btns = ttk.Frame(self.content)
        btns.pack(anchor="w")
        ttk.Button(btns, text="Check cards", command=self.check).pack(side="left")
        ttk.Button(btns, text="Inspect card(s) (read-only report)...", command=self.inspect).pack(side="left", padx=6)

    def _browse(self, var):
        d = filedialog.askdirectory(title="Choose the card's root folder")
        if d:
            var.set(d)

    def detect(self):
        self.drives = list_drives()
        self.combo["values"] = [f"{d.path}  ({d.guess.value if d.guess else 'unrecognised'})" for d in self.drives]
        if self.drives:
            self.combo.current(0)
        else:
            self._say("No removable drives found. Insert the card or use Browse.")

    def _use(self, var):
        i = self.combo.current()
        if i >= 0:
            var.set(str(self.drives[i].path))

    def _say(self, text: str):
        self.report.configure(state="normal")
        self.report.delete("1.0", "end")
        self.report.insert("1.0", text)
        self.report.configure(state="disabled")

    def inspect(self):
        """Read-only scan of what is on the card; lets the user save a shareable JSON report."""
        cards = {role: v.get().strip() for role, v in (("tf1", self.tf1), ("tf2", self.tf2)) if v.get().strip()}
        if not cards:
            messagebox.showerror("Please check", "Choose the TF1 card first.")
            return
        reports, text = {}, []
        try:
            for role, p in cards.items():
                reports[role] = inspect_card(Path(p))
                text.append(f"=== {role.upper()} ===\n{format_report(reports[role])}")
        except Exception as e:
            messagebox.showerror("Could not inspect", str(e))
            return
        self._say("\n\n".join(text))
        path = filedialog.asksaveasfilename(defaultextension=".json", initialfile="card-report.json",
                                            title="Save report to share (folder names and counts only)",
                                            filetypes=[("JSON", "*.json")])
        if path:
            Path(path).write_text(json.dumps(reports, indent=2), encoding="utf-8")

    def check(self) -> tuple[list[str], list[str]]:
        errs: list[str] = []
        warns: list[str] = []
        mode = self.s.os_mode
        out = []
        for role, var in (("tf1", self.tf1), ("tf2", self.tf2)):
            p = var.get().strip()
            if not p:
                continue
            v = validate_card(mode, Path(p), role, dual=bool(self.tf2.get().strip()))
            out.append(f"{role.upper()} {p}: found {', '.join(v.found) or 'nothing recognisable'}")
            errs += v.errors
            warns += v.warnings
        out += [f"Problem: {e}" for e in errs] + [f"Warning: {w}" for w in warns]
        self._say("\n".join(out) or "Choose TF1 first.")
        return errs, warns

    def commit(self):
        t1, t2 = self.tf1.get().strip(), self.tf2.get().strip()
        if not t1:
            return "Please choose the TF1 card."
        if t2 and Path(t2).resolve() == Path(t1).resolve():
            return "TF1 and TF2 must be different cards."
        errs, warns = self.check()
        if errs:
            return "\n".join(errs)
        if any("looks like" in w for w in warns) and not messagebox.askyesno(
                "Firmware mismatch", "\n".join(w for w in warns if "looks like" in w) + "\n\nContinue anyway?"):
            return "Choose the right firmware on the first page, or a different card."
        self.s.tf1, self.s.tf2 = t1, t2


class StepsPage(Page):
    title = "What should be done?"
    blurb = "Tick the steps you want. They run in this order. Skip anything you don't need."

    def visible(self):
        return self.s.mode == "provision"

    def build(self):
        self.vars = {}
        for step in STEP_ORDER:
            v = tk.BooleanVar(value=step in self.s.steps)
            self.vars[step] = v
            ttk.Checkbutton(self.content, text=f"{step.capitalize()} - {STEP_HELP[step]}", variable=v).pack(anchor="w", pady=2)
        ttk.Label(self.content, text="Tip: back up first. Your saves are the one thing you cannot re-download.",
                  foreground="gray40").pack(anchor="w", pady=PAD)

    def commit(self):
        steps = {k for k, v in self.vars.items() if v.get()}
        if not steps:
            return "Tick at least one step."
        self.s.steps = steps


class BackupPage(Page):
    title = "Backup"
    blurb = "Choose what to copy from the card into a timestamped folder or archive on this PC."

    def visible(self):
        return self.s.mode == "backup" or (self.s.mode == "provision" and "backup" in self.s.steps)

    def build(self):
        b = self.s.profile.backup
        self.cats = CheckList(self.content, height=110)
        self.cats.pack(fill="x")
        self.cats.set_items([(c, f"{c} - {CATEGORY_HELP[c]}") for c in CATEGORIES], b.categories)
        r = ttk.Frame(self.content)
        r.pack(fill="x", pady=PAD)
        ttk.Label(r, text="Format:").pack(side="left")
        self.fmt = ttk.Combobox(r, values=["dir", "zip", "tar.zst"], state="readonly", width=8)
        self.fmt.set(b.format)
        self.fmt.pack(side="left", padx=6)
        ttk.Label(r, text="Save to:").pack(side="left", padx=(PAD, 0))
        self.out = tk.StringVar(value=str(b.dir))
        ttk.Entry(r, textvariable=self.out, width=34).pack(side="left", padx=6)
        ttk.Button(r, text="Browse...", command=lambda: self.out.set(filedialog.askdirectory() or self.out.get())).pack(side="left")
        cols = ttk.Frame(self.content)
        cols.pack(fill="both", expand=True)
        self.plat = CheckList(cols, height=110)
        self.core = CheckList(cols, height=110)
        for title, w in (("ROM platforms (used when 'roms' is ticked)", self.plat),
                         ("Cores (used when 'cores' is ticked)", self.core)):
            f = ttk.LabelFrame(cols, text=title, padding=4)
            f.pack(side="left", fill="both", expand=True, padx=(0, 6))
            w.pack(in_=f, fill="both", expand=True)

    def on_show(self):
        res = self.s.resolver()
        b = self.s.profile.backup
        plats = available_platforms(res) if res else []
        cores = available_cores(res) if res else []
        self.plat.set_items([(p, p) for p in plats], b.roms_platforms or plats)
        self.core.set_items([(c, c) for c in cores], b.cores or cores)

    def commit(self):
        cats = self.cats.selected()
        if not cats:
            return "Tick at least one thing to back up."
        plats, cores = self.plat.selected(), self.core.selected()
        if "roms" in cats and self.plat.vars and not plats:
            return "Tick at least one ROM platform (or untick 'roms')."
        if "cores" in cats and self.core.vars and not cores:
            return "Tick at least one core (or untick 'cores')."
        b = self.s.profile.backup
        b.categories = cats  # type: ignore[assignment]
        b.format = self.fmt.get()  # type: ignore[assignment]
        b.dir = Path(self.out.get() or "backups")
        b.roms_platforms = [] if len(plats) == len(self.plat.vars) else plats
        b.cores = [] if len(cores) == len(self.core.vars) else cores


class PlatformsPage(Page):
    title = "Platforms and emulator cores"
    blurb = ("Tick the systems you want on the device. On GarlicOS you can also choose which emulator core each "
             "system uses (written to coremapping.json, with a .bak copy made first). Nothing is ever removed.")

    def visible(self):
        return self.s.mode == "provision" and "platforms" in self.s.steps

    def build(self):
        self.rows: dict[str, tuple[tk.BooleanVar, tk.StringVar, ttk.Combobox]] = {}
        outer = CheckList(self.content, height=260)
        outer.pack(fill="both", expand=True)
        grid = outer.inner
        ttk.Label(grid, text="Enable", font=("TkDefaultFont", 9, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(grid, text="Core (GarlicOS)", font=("TkDefaultFont", 9, "bold")).grid(row=0, column=1, sticky="w", padx=PAD)
        for i, (code, p) in enumerate(PLATFORMS.items(), 1):
            en, core = tk.BooleanVar(), tk.StringVar()
            ttk.Checkbutton(grid, text=f"{code} - {p.name}", variable=en).grid(row=i, column=0, sticky="w", pady=1)
            cb = ttk.Combobox(grid, textvariable=core, width=34)
            cb.grid(row=i, column=1, padx=PAD, sticky="w")
            self.rows[code] = (en, core, cb)
        self.note = ttk.Label(self.content, text="", foreground="gray40")
        self.note.pack(anchor="w")

    def on_show(self):
        res = self.s.resolver()
        garlic = bool(res and res.layout.coremapping)
        cores = available_cores(res) if (res and garlic) else []
        present = set(available_platforms(res)) if res else set()
        spec = self.s.profile.platforms
        enabled = set(spec.enabled) or (present & set(PLATFORMS))
        for code, (en, core, cb) in self.rows.items():
            en.set(code in enabled)
            core.set(spec.cores.get(code, ""))
            cb["values"] = [""] + cores
            cb.configure(state="normal" if garlic else "disabled")
        self.note.configure(text="" if garlic else "This firmware has no known editable core mapping, so core choices are disabled.")

    def commit(self):
        spec = self.s.profile.platforms
        spec.enabled = [c for c, (en, _, _) in self.rows.items() if en.get()]
        spec.cores = ({c: core.get() for c, (en, core, _) in self.rows.items() if en.get() and core.get()}
                      if self.s.os_mode is OSMode.GARLICOS else {})  # only GarlicOS 1 has a known mapping file


class PortsPage(Page):
    title = "Homebrew and PC ports"
    blurb = ("Add one or more port sources (a manifest URL/file, or a GitHub owner/repo), then load the list. "
             "Only ports compatible with your firmware and architecture are shown.")

    def visible(self):
        return self.s.mode == "provision" and "ports" in self.s.steps

    def build(self):
        spec = self.s.profile.ports
        self.sources = PathList(self.content, self._add_source, height=3)
        self.sources.pack(fill="x")
        self.sources.set([s.repo or s.url or "" for s in spec.sources])
        r = ttk.Frame(self.content)
        r.pack(fill="x", pady=PAD)
        ttk.Label(r, text="Architecture (blank = firmware default):").pack(side="left")
        self.arch = tk.StringVar(value=spec.arch or "")
        ttk.Entry(r, textvariable=self.arch, width=10).pack(side="left", padx=6)
        ttk.Button(r, text="Load ports", command=self.load).pack(side="left", padx=PAD)
        self.status = ttk.Label(r, text="", foreground="gray40")
        self.status.pack(side="left")
        self.list = CheckList(self.content, height=170)
        self.list.pack(fill="both", expand=True)
        self.selected = set(spec.selected)

    def _add_source(self):
        win = tk.Toplevel(self)
        win.title("Add port source")
        win.transient(self.winfo_toplevel())
        v = tk.StringVar()
        ttk.Label(win, text="Manifest URL / file path, or GitHub owner/repo:").pack(padx=PAD, pady=(PAD, 2))
        e = ttk.Entry(win, textvariable=v, width=60)
        e.pack(padx=PAD)
        e.focus_set()

        def ok():
            self.sources.add(v.get().strip())
            win.destroy()
        ttk.Button(win, text="Add", command=ok).pack(pady=PAD)
        win.bind("<Return>", lambda _e: ok())

    @staticmethod
    def to_source(raw: str) -> PortSource:
        gh = raw.count("/") == 1 and "://" not in raw and not Path(raw).exists()
        return PortSource(type="github", name=raw, repo=raw) if gh else PortSource(type="manifest", name=raw, url=raw)

    def _sync_spec(self):
        spec = self.s.profile.ports
        spec.sources = [self.to_source(x) for x in self.sources.items()]
        spec.arch = self.arch.get().strip() or None

    def load(self):
        self._sync_spec()
        self.selected |= set(self.list.selected())
        self.status.configure(text="Loading...")
        self.update_idletasks()
        try:
            console = Console(file=QueueWriter(queue.Queue()), width=100)
            ctx = self.s.make_ctx(console, True)
            cat = [p for p in load_catalog(ctx) if p.supports(ctx.os_mode, effective_arch(ctx))]
        except Exception as e:
            self.status.configure(text="")
            messagebox.showerror("Could not load ports", str(e))
            return
        items = []
        for p in cat:
            tag = f"{p.os[0]} only" if p.os_specific else (", ".join(p.os) or "any firmware")
            items.append((p.id, f"{p.name or p.id} {p.version}  [{tag}]"))
        self.s.catalog = {p.id: p for p in cat}
        self.list.set_items(items, self.selected)
        self.status.configure(text=f"{len(items)} compatible port(s)" if items else "No compatible ports found.")

    def commit(self):
        self._sync_spec()
        spec = self.s.profile.ports
        chosen = self.list.selected() if self.list.vars else sorted(self.selected)
        spec.selected = chosen


class GameDataPage(Page):
    title = "Your game data for ports"
    blurb = ("Some ports need files from your own copy of the game (they can't be downloaded for you). Point each "
             "port at the folder where you keep them and they'll be copied into place. Skip any you don't have "
             "yet; you'll get a checklist of what's missing at the end.")

    def ports_needing_data(self):
        cat = self.s.catalog
        return [cat[i] for i in self.s.profile.ports.selected if i in cat and cat[i].game_data]

    def visible(self):
        return self.s.mode == "provision" and "ports" in self.s.steps and bool(self.ports_needing_data())

    def build(self):
        self.rows: dict[str, tk.StringVar] = {}
        self.status: dict[str, ttk.Label] = {}
        self.box = ttk.Frame(self.content)
        self.box.pack(fill="both", expand=True)

    def on_show(self):
        for w in self.box.winfo_children():
            w.destroy()
        self.rows, self.status = {}, {}
        existing = self.s.profile.game_data_sources
        for i, p in enumerate(self.ports_needing_data()):
            f = ttk.LabelFrame(self.box, text=f"{p.name or p.id}", padding=PAD)
            f.pack(fill="x", pady=(0, PAD))
            ttk.Label(f, text="Needs: " + ", ".join(g.filename + (f" ({g.description})" if g.description else "")
                                                    for g in p.game_data), wraplength=760, justify="left").pack(anchor="w")
            r = ttk.Frame(f)
            r.pack(fill="x", pady=(4, 0))
            var = tk.StringVar(value=str(existing.get(p.id, "")))
            self.rows[p.id] = var
            ttk.Entry(r, textvariable=var, width=62).pack(side="left", fill="x", expand=True)
            ttk.Button(r, text="Browse...", command=lambda v=var, pid=p.id: self._browse(v, pid)).pack(side="left", padx=4)
            lab = ttk.Label(f, text="", foreground="gray40")
            lab.pack(anchor="w")
            self.status[p.id] = lab
            self.check(p.id)

    def _browse(self, var, pid):
        d = filedialog.askdirectory(title="Folder containing your game files")
        if d:
            var.set(d)
            self.check(pid)

    def check(self, pid: str) -> int:
        """Show how many of the required files are found in the chosen folder."""
        p = self.s.catalog.get(pid)
        folder = self.rows[pid].get().strip()
        if not p or not folder:
            self.status[pid].configure(text="No folder chosen - you'll get a checklist instead.")
            return 0
        found = sum(1 for g in p.game_data if _find_file(Path(folder), g.filename))
        self.status[pid].configure(text=f"Found {found} of {len(p.game_data)} required file(s) in that folder.")
        return found

    def commit(self):
        src = self.s.profile.game_data_sources
        for pid, var in self.rows.items():
            v = var.get().strip()
            if v and not Path(v).is_dir():
                return f"Folder not found for {pid}: {v}"
            if v:
                src[pid] = Path(v)
            else:
                src.pop(pid, None)


class RomsPage(Page):
    title = "ROMs"
    blurb = ("Pick folders on this PC that contain your ROMs. Files are sorted into the right platform folder by "
             "folder name (e.g. 'GBA', 'SNES') or by file extension. Junk files like Thumbs.db are ignored.")

    def visible(self):
        return self.s.mode == "provision" and "roms" in self.s.steps

    def build(self):
        spec = self.s.profile.roms
        self.sources = PathList(self.content, self._add, height=6)
        self.sources.pack(fill="x")
        self.sources.set(spec.sources)
        r = ttk.Frame(self.content)
        r.pack(fill="x", pady=PAD)
        ttk.Label(r, text="If a file already exists on the card:").pack(side="left")
        self.col = ttk.Combobox(r, values=["skip", "overwrite-newer", "overwrite-all", "checksum"], state="readonly", width=16)
        self.col.set(spec.collision)
        self.col.pack(side="left", padx=6)
        self.imgs = tk.BooleanVar(value=spec.sync_images)
        ttk.Checkbutton(self.content, text="Also copy box art (Imgs/<name>.png) where the firmware supports it",
                        variable=self.imgs).pack(anchor="w")
        ttk.Label(self.content, text="'skip' never overwrites anything and is the safest choice.",
                  foreground="gray40").pack(anchor="w", pady=(4, 0))

    def _add(self):
        d = filedialog.askdirectory(title="Choose a ROM folder")
        if d:
            self.sources.add(d)

    def commit(self):
        spec = self.s.profile.roms
        spec.sources = [Path(x) for x in self.sources.items()]
        spec.collision = self.col.get()  # type: ignore[assignment]
        spec.sync_images = self.imgs.get()


class RestorePage(Page):
    title = "Restore a backup"
    blurb = ("Choose a snapshot folder or archive (.zip / .tar.zst) made by this tool. It can only be restored "
             "onto a card with the same firmware it was taken from.")

    def visible(self):
        return self.s.mode == "restore"

    def build(self):
        self.snap = tk.StringVar(value=self.s.snapshot)
        r = ttk.Frame(self.content)
        r.pack(fill="x")
        ttk.Entry(r, textvariable=self.snap, width=60).pack(side="left", fill="x", expand=True)
        ttk.Button(r, text="Folder...", command=lambda: self._pick(True)).pack(side="left", padx=4)
        ttk.Button(r, text="Archive...", command=lambda: self._pick(False)).pack(side="left")
        ttk.Button(self.content, text="Read snapshot", command=self.read).pack(anchor="w", pady=PAD)
        self.cats = CheckList(self.content, height=120)
        self.cats.pack(fill="x")
        r2 = ttk.Frame(self.content)
        r2.pack(fill="x", pady=PAD)
        ttk.Label(r2, text="If a file already exists on the card:").pack(side="left")
        self.col = ttk.Combobox(r2, values=["overwrite-newer", "skip", "overwrite-all", "checksum"], state="readonly", width=16)
        self.col.set(self.s.restore_collision)
        self.col.pack(side="left", padx=6)
        self.info = ttk.Label(self.content, text="", foreground="gray40")
        self.info.pack(anchor="w")

    def _pick(self, folder: bool):
        p = filedialog.askdirectory() if folder else filedialog.askopenfilename(
            filetypes=[("Snapshots", "*.zip *.zst"), ("All files", "*.*")])
        if p:
            self.snap.set(p)
            self.read()

    def read(self):
        p = Path(self.snap.get())
        mf = p / "manifest.json"
        if p.is_dir() and mf.exists():
            data = json.loads(mf.read_text(encoding="utf-8"))
            cats = data.get("categories", [])
            self.cats.set_items([(c, f"{c} - {CATEGORY_HELP.get(c, '')}") for c in cats], cats)
            self.info.configure(text=f"Taken {data.get('created', '?')} for {data.get('os_mode', '?')}.")
            snap_os = data.get("os_mode")
            if self.s.os_mode and snap_os and snap_os != self.s.os_mode.value:
                self.info.configure(text=self.info.cget("text") + f"  WARNING: you chose {self.s.os_mode.value}.")
        elif p.exists():
            self.cats.set_items([], [])
            self.info.configure(text="Archive selected: everything inside will be restored.")
        else:
            self.info.configure(text="Not found.")

    def commit(self):
        p = self.snap.get().strip()
        if not p or not Path(p).exists():
            return "Choose a snapshot folder or archive."
        self.s.snapshot = p
        sel = self.cats.selected()
        if self.cats.vars and not sel:
            return "Tick at least one thing to restore."
        self.s.restore_categories = sel or None
        self.s.restore_collision = self.col.get()


class ReviewPage(Page):
    title = "Review"
    blurb = "Check this is what you expect. You can still go back. The next page lets you preview before anything is written."

    def build(self):
        self.text = tk.Text(self.content, wrap="word", height=18, state="disabled")
        self.text.pack(fill="both", expand=True)
        ttk.Button(self.content, text="Save these choices as a profile...", command=self.save).pack(anchor="w", pady=PAD)

    def on_show(self):
        self.s.sync_profile()
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", self.s.describe())
        self.text.configure(state="disabled")

    def save(self):
        self.s.sync_profile()
        path = filedialog.asksaveasfilename(defaultextension=".yaml", initialfile="provision-profile.yaml",
                                            filetypes=[("YAML", "*.yaml")])
        if path:
            self.s.profile.dump(Path(path))
            messagebox.showinfo("Saved", f"Saved to {path}\nRe-run later with:\nrg35xx-provisioner apply --profile \"{path}\"")

    next_label = "Continue >"


class RunPage(Page):
    title = "Preview and apply"
    blurb = ("Step 1: press Preview. It shows every change (and sizes) without touching the card. "
             "Step 2: if it looks right, press Apply.")
    next_label = "Close"

    def build(self):
        r = ttk.Frame(self.content)
        r.pack(fill="x")
        self.b_prev = ttk.Button(r, text="Preview (no changes)", command=lambda: self.start(True))
        self.b_prev.pack(side="left")
        self.b_apply = ttk.Button(r, text="Apply to card", command=lambda: self.start(False), state="disabled")
        self.b_apply.pack(side="left", padx=PAD)
        self.bar = ttk.Progressbar(r, mode="indeterminate", length=160)
        self.bar.pack(side="left")
        self.tabs = ttk.Notebook(self.content)
        self.tabs.pack(fill="both", expand=True, pady=PAD)
        logf, chf = ttk.Frame(self.tabs), ttk.Frame(self.tabs)
        self.tabs.add(logf, text="Log")
        self.tabs.add(chf, text="Changes")
        self.log = tk.Text(logf, wrap="none", height=18, font=("Consolas", 9))
        sb = ttk.Scrollbar(logf, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)
        top = ttk.Frame(chf)
        top.pack(fill="x")
        self.summary = ttk.Label(top, text="Run a preview to see the planned changes here.")
        self.summary.pack(side="left")
        self.show_skipped = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Show unchanged/skipped files", variable=self.show_skipped,
                        command=self._refill).pack(side="right")
        cols = ("action", "size", "path")
        self.tree = ttk.Treeview(chf, columns=cols, show="headings", height=14)
        for c, w, t in (("action", 110, "Action"), ("size", 90, "Size"), ("path", 600, "Where")):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="e" if c == "size" else "w")
        tsb = ttk.Scrollbar(chf, command=self.tree.yview)
        self.tree.configure(yscrollcommand=tsb.set)
        tsb.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        for tag, colour in (("copy", "#1a7f37"), ("write", "#1a7f37"), ("overwrite", "#b35900"),
                            ("mkdir", "#0b5cad"), ("backup", "#0b5cad"), ("skip", "#888888")):
            self.tree.tag_configure(tag, foreground=colour)
        self.actions: list = []
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.result = None
        self.last_error: str | None = None

    def on_show(self):
        self.b_apply.configure(state="disabled")
        self.s.sync_profile()

    def _fill_changes(self, actions, dry_run: bool = True) -> None:
        self.actions = list(actions)
        self._dry = dry_run
        self._refill()

    def _refill(self) -> None:
        self.tree.delete(*self.tree.get_children())
        counts: dict[str, int] = {}
        total = 0
        for a in self.actions:
            counts[a.kind] = counts.get(a.kind, 0) + 1
            if a.kind not in ("skip", "mkdir"):
                total += a.size
            if a.kind == "skip" and not self.show_skipped.get():
                continue
            verb = a.kind if not getattr(self, "_dry", True) else {"copy": "will copy", "write": "will write",
                                                                   "overwrite": "will overwrite", "mkdir": "will create",
                                                                   "backup": "will back up", "skip": "unchanged"}.get(a.kind, a.kind)
            self.tree.insert("", "end", values=(verb, human(a.size) if a.size else "", str(a.dst)), tags=(a.kind,))
        if not self.actions:
            self.summary.configure(text="No changes.")
            return
        parts = [f"{n} {k}" for k, n in sorted(counts.items())]
        self.summary.configure(text=f"{', '.join(parts)}  -  {human(total)} of file data")

    def _append(self, text: str):
        self.log.insert("end", text)
        self.log.see("end")

    def start(self, dry_run: bool, sync: bool = False) -> None:
        if self.busy:
            return
        if not dry_run:
            if self.s.os_mode is OSMode.STOCK and (self.s.profile.platforms.cores or self.s.mode == "restore"):
                if not messagebox.askyesno("Stock OS", "This changes stock OS configuration files. Continue?"):
                    return
            if not messagebox.askyesno("Apply changes", "Write these changes to the SD card(s) now?\n\n"
                                       "The tool never deletes files, but make sure you have a backup of anything important."):
                return
        self.log.delete("1.0", "end")
        self._fill_changes([])
        self.busy, self.result, self.last_error = True, None, None
        self.b_prev.configure(state="disabled")
        self.b_apply.configure(state="disabled")
        self.bar.start(12)
        self.q = queue.Queue()

        def work():
            try:
                ctx = self.s.make_ctx(Console(file=QueueWriter(self.q), width=110, force_terminal=False,
                                              color_system=None), dry_run)
                self.q.put(("done", run_job(ctx, self.s.job()), dry_run))
            except Exception as e:  # surfaced in the log and a dialog
                self.q.put(("error", str(e), dry_run))
        if sync:
            work()
            self.poll()
        else:
            threading.Thread(target=work, daemon=True).start()
            self.after(100, self.poll)

    def poll(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                if isinstance(item, str):
                    self._append(item)
                    continue
                self._finish(item)
                return
        except queue.Empty:
            pass
        if self.busy:
            self.after(100, self.poll)

    def _finish(self, item) -> None:
        kind, payload, dry_run = item
        self.busy = False
        self.bar.stop()
        self.b_prev.configure(state="normal")
        if kind == "error":
            self.last_error = payload
            self._append(f"\nERROR: {payload}\n")
            messagebox.showerror("Something went wrong", payload)
            return
        self.result = payload
        self._fill_changes(payload.actions, dry_run)
        self._append("\n" + "=" * 60 + "\n")
        if payload.snapshot:
            self._append(f"Backup saved to: {payload.snapshot}\n")
        for n in payload.notes:
            self._append(f"Note: {n}\n")
        for e in payload.errors:
            self._append(f"Problem: {e}\n")
        if payload.checklist:
            self._append("\nTo finish: add your own game data\n")
            for line in payload.checklist:
                self._append(f"  [ ] {line}\n")
        if dry_run:
            self._append("\nPreview only - nothing was written. If this looks right, press 'Apply to card'.\n")
            self.b_apply.configure(state="normal")
        else:
            self._append("\nDone. Safely eject the card(s) before removing them.\n")


# --------------------------------------------------------------------------- wizard shell
PAGE_CLASSES = [StartPage, CardsPage, StepsPage, BackupPage, PlatformsPage, PortsPage, GameDataPage, RomsPage,
                RestorePage, ReviewPage, RunPage]


class Wizard(tk.Tk):
    def __init__(self, state: WizardState | None = None):
        super().__init__()
        self.title(f"RG35XX Provisioner {__version__}")
        self.geometry("900x680")
        self.minsize(780, 560)
        self.wstate = state or WizardState()
        self.header = ttk.Label(self, text="", foreground="gray40", padding=(PAD, 6))
        self.header.pack(fill="x")
        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True)
        nav = ttk.Frame(self, padding=PAD)
        nav.pack(fill="x")
        self.b_back = ttk.Button(nav, text="< Back", command=self.go_back)
        self.b_next = ttk.Button(nav, text="Next >", command=self.go_next)
        ttk.Button(nav, text="Cancel", command=self.destroy).pack(side="left")
        self.b_next.pack(side="right")
        self.b_back.pack(side="right", padx=6)
        self.pages: list[Page] = [cls(self) for cls in PAGE_CLASSES]
        self.current: Page | None = None
        self.show(self.pages[0])

    def active(self) -> list[Page]:
        return [p for p in self.pages if p.visible()]

    def show(self, page: Page) -> None:
        if self.current is not None:
            self.current.pack_forget()
        self.current = page
        page.pack(fill="both", expand=True)
        page.on_show()
        act = self.active()
        i = act.index(page)
        self.header.configure(text=f"Step {i + 1} of {len(act)}")
        self.b_back.configure(state="normal" if i > 0 else "disabled")
        self.b_next.configure(text=page.next_label)

    def go_next(self) -> bool:
        page = self.current
        if page is self.pages[-1]:
            self.destroy()
            return True
        err = page.commit()
        if err:
            messagebox.showerror("Please check", err)
            return False
        act = self.active()
        self.show(act[act.index(page) + 1])
        return True

    def go_back(self) -> None:
        act = self.active()
        i = act.index(self.current)
        if i > 0:
            self.show(act[i - 1])


def launch() -> None:
    Wizard().mainloop()


if __name__ == "__main__":
    launch()
