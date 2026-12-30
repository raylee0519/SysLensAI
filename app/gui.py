"""SysLens AI as a normal window: setup on first start, then the list of changes and their explanations."""
import json
import queue
import sys
import threading
import tkinter as tk
from datetime import datetime, timezone
from pathlib import Path

import customtkinter as ctk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import first_run  # noqa: E402
import watcher  # noqa: E402
from explain import GPU_NEEDS_MIB, Explainer  # noqa: E402
from paths import DATA, FROZEN, HOME, RESOURCES, reason  # noqa: E402

PAPER, CARD, LINE, INK, SOFT, ACCENT, HOVER = "#EEF2F0", "#FFFFFF", "#D5DDD9", "#14211D", "#52635C", "#1D5C4A", "#17493B"
OPINION = {"normal": ("Looks normal", "#1F6B45", "#E3F1E9"), "suspicious": ("Looks suspicious", "#A3341A", "#FBE7E1"),
           "unsure": ("Not enough evidence", "#6B5310", "#F6EED6")}
QUIET = ("", SOFT, "#F1F4F2")
MAX_ROWS = 200
BAR = {"scrollbar_button_color": "#C6D0CB", "scrollbar_button_hover_color": "#9DABA5"}
SETUP_FILE = DATA / "setup.json"
ICON = (RESOURCES if FROZEN else HOME / "app") / "syslens.ico"


def font(size, bold=False):
    return ctk.CTkFont("Segoe UI", size, "bold" if bold else "normal")


def local_time(utc):
    try:
        t = datetime.strptime(utc[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).astimezone()
        return f"{t:%b} {t.day}, {t:%H:%M:%S}"
    except ValueError:
        return utc


def history(path, limit=MAX_ROWS):
    """Changes from earlier runs, oldest first. Ids restart at 1 in every run."""
    rows, by_id = [], {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
    for line in lines[-4 * limit:]:
        try:
            d = json.loads(line)
            if d["type"] == "change":
                by_id[d["id"]] = {"case": d, "state": "none"}
                rows.append(by_id[d["id"]])
            elif d["id"] in by_id:
                by_id[d["id"]].update(note=d, state="done")
        except (ValueError, KeyError, TypeError):
            continue
    return rows[-limit:]


class Row(ctk.CTkFrame):
    """One change in the list on the left."""

    def __init__(self, parent, item, on_pick):
        super().__init__(parent, fg_color=CARD, corner_radius=8, border_width=1, border_color=LINE)
        case = item["case"]
        self.grid_columnconfigure(0, weight=1)
        what = f"{watcher.ACTIONS[case['case_type']]} {watcher.NAMES[case['mechanism']]}"
        name = watcher.clean(case["item"])
        self.tag = ctk.CTkLabel(self, text="", font=font(12, True), height=18)
        parts = [ctk.CTkLabel(self, text=name if len(name) < 42 else "..." + name[-39:], font=font(14, True),
                              text_color=INK, anchor="w", height=20),
                 ctk.CTkLabel(self, text=f"{what}  |  {local_time(case['time'])}", font=font(12), text_color=SOFT,
                              anchor="w", height=18), self.tag]
        parts[0].grid(row=0, column=0, sticky="w", padx=14, pady=(10, 0))
        parts[1].grid(row=1, column=0, sticky="w", padx=14, pady=(2, 0))
        self.tag.grid(row=2, column=0, sticky="w", padx=14, pady=(2, 10))
        for w in (self, *parts):
            w.bind("<Button-1>", lambda _: on_pick(item))
        self.show(item)

    def show(self, item):
        text, color, _ = opinion(item)
        self.tag.configure(text=text, text_color=color)

    def select(self, on):
        self.configure(border_color=ACCENT if on else LINE, border_width=2 if on else 1)


def work_area(root):
    """Right and bottom edge of the screen without the taskbar."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        area = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(area), 0):  # SPI_GETWORKAREA
            return area.right, area.bottom
    return root.winfo_screenwidth(), root.winfo_screenheight()


class Popup(tk.Toplevel):
    """Alert in the corner of the screen. Our own window, because Windows can silently drop notifications."""
    SECONDS = 10

    def __init__(self, app, title, body, color=INK):
        super().__init__(app, bg=ACCENT)
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.app, self.item = app, None
        box = ctk.CTkFrame(self, fg_color=CARD, corner_radius=0)
        box.pack(padx=(5, 0), fill="both", expand=True)
        top = ctk.CTkFrame(box, fg_color="transparent")
        top.pack(fill="x", padx=(16, 8), pady=(8, 0))
        name = ctk.CTkLabel(top, text="SysLens AI", font=font(12), text_color=SOFT)
        name.pack(side="left")
        ctk.CTkButton(top, text="\u00d7", width=28, height=26, font=font(16), fg_color="transparent", text_color=SOFT,
                      hover_color=PAPER, command=self.destroy).pack(side="right")
        head = ctk.CTkLabel(box, text=title, font=font(15, True), text_color=color, justify="left", wraplength=340)
        head.pack(anchor="w", padx=16)
        text = ctk.CTkLabel(box, text=body, font=font(13), text_color=INK, justify="left", wraplength=340)
        text.pack(anchor="w", padx=16, pady=(2, 14))
        for w in (box, top, name, head, text):
            w.bind("<Button-1>", lambda _: self.open())
        self.update_idletasks()
        right, bottom = work_area(app)
        self.geometry(f"+{right - self.winfo_reqwidth() - 16}+{bottom - self.winfo_reqheight() - 16}")
        self.deiconify()  # shown without taking the keyboard from the program in use
        self.after(self.SECONDS * 1000, self.destroy)

    def open(self):
        item = self.item
        self.destroy()
        self.app.open_window()
        if item and any(i is item for i in self.app.items):
            self.app.pick(item)


def opinion(item):
    note = item.get("note") or {}
    if note.get("verdict") in OPINION:
        return OPINION[note["verdict"]]
    return ({"waiting": "Being explained", "done": "No explanation"}.get(item["state"], "Not explained"),) + QUIET[1:]


class App(ctk.CTk):
    def __init__(self, win):
        super().__init__(fg_color=PAPER)
        self.win, self.events = win, queue.Queue()
        self.rep = self.explainer = self.picked = None
        self.items, self.rows, self.current = [], [], {}
        self.popup = None
        self.gpu = win.gpu_name(GPU_NEEDS_MIB)
        self.title("SysLens AI")
        self.geometry("1080x700")
        self.minsize(860, 560)
        if sys.platform == "win32" and ICON.is_file():
            self.after(250, lambda: self.iconbitmap(str(ICON)))  # customtkinter sets its own icon after 200 ms
        self.protocol("WM_DELETE_WINDOW", self.close_window)
        self.tray = None
        if sys.platform == "win32":
            from tray import Tray
            self.tray = Tray(ICON, lambda action: self.tell("tray", action=action))
        self.page = None
        self.after(100, self.poll)

    # ---------------------------------------------------------------- plumbing
    def tell(self, kind, /, **data):
        """Called from other threads; only poll() touches the window."""
        self.events.put((kind, data))

    def poll(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                getattr(self, "on_" + kind)(**data)
        except queue.Empty:
            pass
        self.after(100, self.poll)

    def new_page(self):
        if self.page:
            self.page.destroy()
        self.page = ctk.CTkFrame(self, fg_color=PAPER, corner_radius=0)
        self.page.pack(fill="both", expand=True)
        return self.page

    def close_window(self):
        """Keep watching behind the icon next to the clock; without watching or icon, end the program."""
        if not (self.rep and self.tray and self.tray.shown):
            return self.quit_all()
        self.withdraw()
        try:
            told = json.loads(SETUP_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            told = {}
        if not told.get("told_tray"):
            self.on_popup("SysLens AI is still watching", "Click the icon next to the clock to open it again. "
                          "Right-click the icon to quit.")
            SETUP_FILE.write_text(json.dumps({**told, "told_tray": True}), encoding="utf-8")

    def open_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def on_tray(self, action):
        if action == "open":
            self.open_window()
        else:
            self.quit_all()

    def tip(self, text):
        if self.tray:
            self.tray.set_tip(f"SysLens AI: {text}")

    def start(self):
        try:
            skipped = json.loads(SETUP_FILE.read_text(encoding="utf-8")).get("skipped", False)
        except (OSError, ValueError, AttributeError):
            skipped = False
        if skipped or not self.missing():
            self.show_main()
        else:
            self.show_setup()

    def missing(self):
        out = [] if self.win.sysmon_running() else ["sysmon"]
        if not (Path(watcher.find_model()).is_file() and Path(watcher.find_server()).is_file()):
            out.append("model")
        elif self.gpu and Path(watcher.find_server()).parent == first_run.LLAMA and not first_run.GPU_PART.is_file():
            out.append("gpu")  # set up earlier with the CPU version
        return out

    def quit_all(self):
        if self.rep:
            self.rep.close(wait=False)
        if self.tray:
            self.tray.remove()
        self.destroy()

    # ---------------------------------------------------------------- setup
    def show_setup(self):
        need, stopped = self.missing(), False
        if "sysmon" in need:
            stopped = self.win.sysmon_installed()
        p = self.new_page()
        box = ctk.CTkFrame(p, fg_color="transparent", width=680)
        box.place(relx=.5, rely=.5, anchor="center")
        ctk.CTkLabel(box, text="Set up SysLens AI", font=font(30, True), text_color=INK).pack(anchor="w")
        ctk.CTkLabel(box, text="SysLens AI watches the Run keys, services and scheduled tasks of Windows.\n"
                     "Malware uses these places to stay on a PC. Two parts let it say who made a change and explain it.",
                     font=font(15), text_color=SOFT, justify="left").pack(anchor="w", pady=(8, 20))
        self.want = {"sysmon": tk.BooleanVar(value=not stopped), "model": tk.BooleanVar(value=not stopped),
                     "gpu": tk.BooleanVar(value=True)}
        self.checks = {}
        about = "Part of Windows 11. Records which program makes a change. Its log stays on this PC. " \
                "It keeps running after you close SysLens AI."
        if stopped:
            about = "Sysmon is installed on this PC but stopped. SysLens AI does not change an existing setup. " \
                    "Start it yourself, then open SysLens AI again."
        self.option(box, "sysmon", "Turn on Sysmon", "Sysmon is on", about, "sysmon" in need, not stopped)
        self.option(box, "model", "Download Detect Model", "Detect Model is installed", "2.8 GB, plus llama.cpp to run it. Explains each change "
                    "on this PC. Needs Sysmon.", "model" in need, not stopped)
        if "gpu" in need:
            self.option(box, "gpu", "Use the graphics card", "", f"{self.gpu} was found. Downloads the GPU version of "
                        "llama.cpp, which explains changes faster. If the card is busy, the CPU is used.", True, True)
        self.progress_text = ctk.CTkLabel(box, text="", font=font(14), text_color=SOFT, justify="left", wraplength=640)
        self.progress_text.pack(anchor="w", pady=(14, 6))
        self.bar = ctk.CTkProgressBar(box, width=680, height=8, progress_color=ACCENT, fg_color=LINE)
        self.bar.set(0)
        buttons = ctk.CTkFrame(box, fg_color="transparent")
        buttons.pack(anchor="e", pady=(22, 0))
        self.skip = ctk.CTkButton(buttons, text="Skip for now", font=font(14), width=130, height=38, fg_color="transparent",
                                  text_color=INK, border_width=1, border_color="#9DABA5", hover_color=LINE, command=self.skip_setup)
        self.skip.pack(side="left", padx=(0, 10))
        self.go = ctk.CTkButton(buttons, text="Set up", font=font(14, True), width=130, height=38, fg_color=ACCENT,
                                hover_color=HOVER, command=self.run_setup, state="disabled" if stopped else "normal")
        self.go.pack(side="left")

    def option(self, box, key, title, done, about, needed, enabled):
        card = ctk.CTkFrame(box, fg_color=CARD, corner_radius=10, border_width=1, border_color=LINE)
        card.pack(fill="x", pady=5)
        if needed:
            c = ctk.CTkCheckBox(card, text=title, font=font(16, True), text_color=INK, variable=self.want[key],
                                fg_color=ACCENT, hover_color=HOVER, state="normal" if enabled else "disabled",
                                command=self.keep_consistent if key == "sysmon" else None)
            self.checks[key] = c
        else:
            self.want[key].set(False)
            c = ctk.CTkLabel(card, text=done, font=font(16, True), text_color=OPINION["normal"][1])
        c.pack(anchor="w", padx=18, pady=(14, 2))
        ctk.CTkLabel(card, text=about, font=font(14), text_color=SOFT, justify="left", wraplength=600).pack(
            anchor="w", padx=(52 if needed else 18, 18), pady=(0, 14))

    def keep_consistent(self):
        """The model is not used without Sysmon, so do not download it then."""
        if "model" in self.checks:
            on = self.want["sysmon"].get()
            self.want["model"].set(on)
            self.checks["model"].configure(state="normal" if on else "disabled")

    def remember(self, skipped):
        SETUP_FILE.parent.mkdir(parents=True, exist_ok=True)
        try:
            old = json.loads(SETUP_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
        SETUP_FILE.write_text(json.dumps({**old, "skipped": skipped}), encoding="utf-8")

    def skip_setup(self):
        self.remember(True)
        self.show_main()

    def run_setup(self):
        jobs = []
        if self.want["sysmon"].get():
            jobs.append(first_run.turn_on_sysmon)
        if self.want["model"].get():
            if not Path(watcher.find_server()).is_file():
                jobs.append(lambda progress: first_run.get_llama(progress, bool(self.gpu)))
            if not Path(watcher.find_model()).is_file():
                jobs.append(first_run.get_model)
        if "gpu" in self.checks and self.want["gpu"].get():
            jobs.append(lambda progress: first_run.get_llama(progress, True))
        if not jobs:
            return self.skip_setup()
        self.bar.pack(anchor="w", after=self.progress_text)
        for w in (self.go, self.skip, *self.checks.values()):
            w.configure(state="disabled")

        def work():
            last = [None]

            def progress(text, fraction):
                if (text, fraction) != last[0]:
                    last[0] = (text, fraction)
                    self.tell("progress", text=text, fraction=fraction)
            try:
                for job in jobs:
                    job(progress)
                self.tell("setup_done")
            except Exception as e:
                self.tell("setup_failed", text=reason(e))
        threading.Thread(target=work, daemon=True).start()

    def on_progress(self, text, fraction):
        self.progress_text.configure(text=text, text_color=INK)
        if fraction is None:
            if self.bar.cget("mode") != "indeterminate":
                self.bar.configure(mode="indeterminate")
                self.bar.start()
        else:
            if self.bar.cget("mode") != "determinate":
                self.bar.stop()
                self.bar.configure(mode="determinate")
            self.bar.set(fraction)

    def on_setup_done(self):
        self.remember(False)
        self.show_main()

    def on_setup_failed(self, text):
        self.show_setup()  # shows what is done and what is still missing
        self.progress_text.configure(text=f"Setup stopped: {text}.", text_color=OPINION["suspicious"][1])
        self.go.configure(text="Try again")

    # ---------------------------------------------------------------- main window
    def show_main(self):
        p = self.new_page()
        p.grid_columnconfigure(1, weight=1)
        p.grid_rowconfigure(1, weight=1)
        head = ctk.CTkFrame(p, fg_color="transparent")
        head.grid(row=0, column=0, columnspan=2, sticky="ew", padx=24, pady=(18, 14))
        head.grid_columnconfigure(0, weight=1)
        self.status = ctk.CTkLabel(head, text="Reading the current entries...", font=font(22, True), text_color=INK)
        self.status.grid(row=0, column=0, sticky="w")
        self.sub = ctk.CTkLabel(head, text="", font=font(14), text_color=SOFT)
        self.sub.grid(row=1, column=0, sticky="w")
        self.setup_button = ctk.CTkButton(head, text="Set up", font=font(14, True), width=100, height=36, fg_color=ACCENT,
                                          hover_color=HOVER, command=self.reopen_setup)
        self.list = ctk.CTkScrollableFrame(p, width=350, fg_color="transparent", corner_radius=0, **BAR)
        self.list.grid(row=1, column=0, sticky="nsew", padx=(16, 0), pady=(0, 16))
        self.detail = ctk.CTkScrollableFrame(p, fg_color=CARD, corner_radius=10, border_width=1, border_color=LINE, **BAR)
        self.detail.grid(row=1, column=1, sticky="nsew", padx=(12, 24), pady=(0, 22))
        self.detail.bind("<Configure>", self.rewrap, add="+")
        self.wrapped, self.width = [], 560
        self.items, self.rows, self.picked, self.current = [], [], None, {}
        for item in history(DATA / "log.jsonl"):
            self.add(item)
        if self.items:
            self.pick(self.items[-1])
        else:
            self.empty()
        self.begin()

    def reopen_setup(self):
        if self.rep:
            self.rep.close(wait=False)  # the watching thread ends by itself
            self.rep = None
        self.tip("not watching")
        self.show_setup()

    def begin(self):
        """Watch in a second thread, so that the window never freezes."""
        full = self.win.sysmon_running()
        self.explainer = None
        if full and "model" not in self.missing():
            self.explainer = Explainer(watcher.find_server(), watcher.find_model(), pick_gpu=bool(self.gpu),
                                       saved=DATA / "saved")
        tell = self.tell
        rep = self.rep = watcher.Reporter(DATA / "log.jsonl", self.explainer, self.win.check_case,
                                          lambda title, body: tell("popup", title=title, body=body),
                                          ui=lambda what, **d: tell("report", rep=rep, what=what, data=d),
                                          skip=self.win.is_windows_copy)

        def work():
            try:
                (watcher.live if full else watcher.live_basic)(rep, DATA / ("state.json" if full else "state_basic.json"))
            except Exception as e:
                rep.ui("stopped", text=reason(e))
        threading.Thread(target=work, daemon=True).start()

    def on_popup(self, title, body, color=INK, item=None):
        """Newest alert only; the list keeps all of them."""
        if self.popup and self.popup.winfo_exists():
            self.popup.destroy()
        cut = [x if len(x) < 160 else x[:157] + "..." for x in watcher.clean_lines(body)]
        self.popup = Popup(self, watcher.clean(title), "\n".join(cut), color)
        self.popup.item = item

    def on_report(self, rep, what, data):
        if rep is self.rep:  # ignore what an earlier run still had in the queue
            getattr(self, "seen_" + what)(**data)

    def seen_ready(self, entries, full):
        self.status.configure(text=f"Watching {entries:,} entries")
        self.tip(f"watching {entries:,} entries")
        if not full:
            text = "Sysmon is off: SysLens AI cannot see who made a change, and Detect Model is not used."
        elif self.explainer:
            text = "Run keys, services and scheduled tasks. Detect Model explains new changes on this PC."
        else:
            text = "Detect Model is not installed, so changes are shown without an explanation."
        self.sub.configure(text=text)
        if full and self.explainer and "gpu" in self.missing():
            self.sub.configure(text=text + " Your graphics card is not used yet.")
        if self.missing():
            self.setup_button.grid(row=0, column=1, rowspan=2, sticky="e")

    def seen_stopped(self, text):
        self.status.configure(text="Not watching", text_color=OPINION["suspicious"][1])
        self.tip("not watching")
        self.open_window()
        self.sub.configure(text=f"Watching stopped: {text}. Quit SysLens AI and open it again.")

    def seen_change(self, id, case, explain):
        item = {"case": case, "state": "waiting" if explain else "none"}
        self.current[id] = item
        if self.popup and self.popup.winfo_exists() and self.popup.item is None:
            self.popup.item = item  # the popup of this change was opened just before
        follow = self.picked is None or self.picked is (self.items[-1] if self.items else None)
        self.add(item)
        if follow:  # stay on an older change if the user is reading one
            self.pick(item)

    def seen_note(self, id, **note):
        item = self.current.get(id)
        if item:
            item.update(note=note, state="done")
            if note.get("verdict") == "suspicious":  # comes later than the alert, so tell the user again
                self.on_popup(f"Looks suspicious: {item['case']['item']}", "Detect Model's opinion, which can be wrong. "
                              "Click to see why.", OPINION["suspicious"][1], item)
            for i, row in self.rows:
                if i is item:
                    row.show(item)
            if self.picked is item:
                self.pick(item)

    def add(self, item):
        first = self.rows[-1][1] if self.rows else None
        row = Row(self.list, item, self.pick)
        row.pack(fill="x", padx=(8, 6), pady=4, **({"before": first} if first else {}))  # newest on top
        self.items.append(item)
        self.rows.append((item, row))
        if len(self.rows) > MAX_ROWS:
            self.items.pop(0)
            self.rows.pop(0)[1].destroy()

    def clear_detail(self):
        for w in self.detail.winfo_children():
            w.destroy()
        self.wrapped = []

    def text(self, parent, text, size=15, bold=False, color=INK, inset=0, **pack):
        w = ctk.CTkLabel(parent, text=text, font=font(size, bold), text_color=color, justify="left", anchor="w",
                         wraplength=self.width - inset)
        w.pack(anchor="w", **pack)
        self.wrapped.append((w, inset))
        return w

    def rewrap(self, event):
        width = max(240, int(event.width / self._get_window_scaling()) - 56)
        if abs(width - self.width) > 4:
            self.width = width
            for w, inset in self.wrapped:
                w.configure(wraplength=width - inset)

    def empty(self):
        self.clear_detail()
        self.text(self.detail, "No changes yet", 20, True, padx=24, pady=(24, 6))
        self.text(self.detail, "When a program adds, changes or removes a Run key, a service or a scheduled task, "
                  "it appears here.", color=SOFT, padx=24)

    def pick(self, item):
        self.picked = item
        for i, row in self.rows:
            row.select(i is item)
        self.clear_detail()
        case, note, d = item["case"], item.get("note") or {}, self.detail
        self.text(d, watcher.clean(case["item"]), 22, True, padx=24, pady=(20, 0))
        self.text(d, f"{watcher.ACTIONS[case['case_type']]} {watcher.NAMES[case['mechanism']]}, {local_time(case['time'])}",
                  14, color=SOFT, padx=24, pady=(2, 16))
        title, color, tint = opinion(item)
        box = ctk.CTkFrame(d, fg_color=tint, corner_radius=8)
        box.pack(fill="x", padx=24, pady=(0, 8))
        if note.get("verdict"):
            body = watcher.clean(note["reason"])
            foot = f"Detect Model's opinion, which can be wrong. Took {note['seconds']} s"
            foot += f" on the {note['device']}" if note.get("device") else ""
            foot += f" ({note['why_cpu']})." if note.get("why_cpu") else "."
        else:
            body, foot = {"waiting": "Detect Model is reading this change. This can take a while on a PC without a GPU.",
                          "done": f"Detect Model could not answer: {note.get('error', 'unknown reason')}."}.get(
                item["state"], "Detect Model did not look at this change."), ""
        self.text(box, title, 16, True, color, 32, padx=16, pady=(12, 2))
        self.text(box, body, 15, inset=32, padx=16, pady=(0, 4 if foot else 14))
        if foot:
            self.text(box, foot, 13, color=SOFT, inset=32, padx=16, pady=(0, 12))
        fields = [("Runs", case.get("runs") or "Not known"), ("Before", case.get("was"))]
        if "model_input" in case:
            fields.append(("Made by", case.get("made_by") or "Windows (no other program recorded)"))
        fields.append(("Signature", case.get("file_check")))
        for name, value in fields:
            if value:
                self.text(d, name, 13, True, SOFT, padx=24, pady=(12, 0))
                self.text(d, watcher.clean(value), 15, padx=24)
        ctk.CTkButton(d, text="Copy details", font=font(13), width=110, height=32, fg_color="transparent", text_color=INK,
                      border_width=1, border_color="#9DABA5", hover_color=PAPER,
                      command=lambda: self.copy(item, fields)).pack(anchor="w", padx=24, pady=20)
        self.detail._parent_canvas.yview_moveto(0)

    def copy(self, item, fields):
        note = item.get("note") or {}
        lines = [item["case"]["item"], item["case"]["time"][:19] + " UTC"] + [f"{k}: {v}" for k, v in fields if v]
        if note.get("verdict"):
            lines.append(f"Detect Model: {opinion(item)[0]}. {note['reason']}")
        self.clipboard_clear()
        self.clipboard_append("\n".join(watcher.clean(x) for x in lines))


def only_one():
    """False if SysLens AI is already open: two would write the same files."""
    import win32api
    import win32event
    import winerror
    only_one.handle = win32event.CreateMutex(None, False, "Local\\SysLensAI_window")
    return win32api.GetLastError() != winerror.ERROR_ALREADY_EXISTS


def main():
    from tkinter import messagebox
    ctk.set_appearance_mode("light")
    if sys.platform != "win32":
        sys.exit("The window needs Windows. Use watcher.py --replay here.")
    import windows as win
    problem = None
    if not win.is_admin():
        problem = "Please run SysLens AI as administrator. Some entries and the Sysmon log are not readable otherwise."
    elif not only_one():
        from tray import show_running
        if show_running():
            return
        problem = "SysLens AI is already open."
    if problem:
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("SysLens AI", problem)
        return
    app = App(win)
    app.start()
    app.mainloop()


if __name__ == "__main__":
    main()
