#!/usr/bin/env python3
"""
lrdigimon.pyw - window for lrdigimon_engine.py

Double-click to run, or "python lrdigimon.pyw" to see any errors.
Keep lrdigimon_engine.py and lrdigimon_notify.py in the same folder. Settings are
saved beside this file in lrdigimon_settings.json.
"""
import collections, datetime as dt, json, os, queue, re, sys, threading, time, tkinter as tk
import tkinter.font as tkfont
import webbrowser
from tkinter import filedialog, messagebox, ttk

import lrdigimon_engine as engine
import lrdigimon_notify as notify

SETTINGS = os.path.join(engine.HOME, "lrdigimon_settings.json")
DEFAULTS = {"program": "", "folder": "", "mycall": "",
            "logger": engine.LOGGER, "logs": {"Logger32": engine.LOGGER32},
            "voice": True, "voice_name": "", "beep": True, "say_call": False, "on_top": False,
            "alerts": dict(engine.ALERT_ON), "min_decodes": engine.MIN_DECODES,
            "repeat_min": engine.REPEAT_MIN, "show": "All stations", "paint": True,
            "block_na": False, "phone_on": False, "phone_token": "", "phone_chat": "",
            "phone_repeat": 30, "phone_kinds": ["ENTITY", "DIGITAL", "BAND"],
            "geometry": ""}
ALERT_LABELS = {"ENTITY": "New DXCC", "DIGITAL": "New digital", "BAND": "New band",
                "CONFIRM": "Unconfirmed", "DIGBAND": "Digital band",
                "YEAR": "New this year", "GRID": "6m grid"}
VIEWS = ["All stations", "Relevant", "Needed", "CQ calls"]
CUSTOM = "Other folder..."
DEFAULT_VOICE = "Windows default"
LOG_TYPES = {"Log4OM": [("Log4OM logbook", "*.SQLite *.sqlite *.db"), ("All files", "*")],
             "N3FJP": [("N3FJP log", "*.mdb"), ("All files", "*")],
             "ADIF": [("ADIF log", "*.adi *.adif"), ("All files", "*")]}
CATCH_UP_MIN = 30           # on starting, show what was decoded this recently
NORTH_AMERICA = {291, 1}    # USA and Canada; Alaska and Hawaii are separate DXCC
PAINT_MIN = 30              # color a needed call for this long after it was heard
STALE_MIN = 10              # dim a needed station not heard for this long
KEEP_DECODES = 3000

BG, PANEL, EDGE, TEXT, DIM = "#14181d", "#1c2229", "#323b46", "#e4e8ec", "#8b96a3"
ACCENT = "#4ea1ff"
TAGS = {"ENTITY": "#ff6b6b", "DIGITAL": "#ff6b6b", "BAND": "#5fd38a",
        "CONFIRM": "#f2c14e", "DIGBAND": "#c3a6ff", "YEAR": "#5cc8e8",
        "GRID": "#e58fd6", "me": "#ff9f43", "cq": TEXT, "plain": DIM}


def utcnow():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def load_settings():
    s = json.loads(json.dumps(DEFAULTS))
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            saved = json.load(f)
        s.update({k: v for k, v in saved.items()
                  if k in s and k not in ("alerts", "logs") and isinstance(v, type(s[k]))})
        s["alerts"].update({k: bool(v) for k, v in saved.get("alerts", {}).items()
                            if k in s["alerts"]})
        if saved.get("logger32"):                   # settings from the first version
            s["logs"]["Logger32"] = saved["logger32"]
        s["logs"].update({k: v for k, v in saved.get("logs", {}).items()
                          if k in engine.LOGGERS and isinstance(v, str)})
        s["phone_kinds"] = [k for k in s["phone_kinds"] if k in ALERT_LABELS]
        if s["logger"] not in engine.LOGGERS:
            s["logger"] = "Logger32"
    except (OSError, ValueError, AttributeError):
        pass
    return s


class Worker(threading.Thread):
    """Reads the log and the decodes; reports to the window through a queue."""

    def __init__(self, logger, path, folder, out, paint, block_na):
        super().__init__(daemon=True)
        self.logger, self.path = logger, path
        self.folder, self.out = folder, out
        self.recheck = threading.Event()    # alert choices changed
        self.stopping = threading.Event()
        self.ignored = set()
        self.paint, self.block_na = paint, block_na

    def blocked(self, call, band, ent):
        return call in self.ignored or (
            self.block_na and band != "6m" and ent in NORTH_AMERICA)

    def send(self, kind, data=None):
        if not self.stopping.is_set():
            self.out.put((self, kind, data))

    def run(self):
        try:
            self.send("status", "Reading log...")
            cty = engine.load_countries(self.path if self.logger == "Logger32"
                                        else engine.LOGGER32)
            log = engine.open_log(self.logger, self.path, cty)
            self.send("countries", cty)
        except engine.LogError as e:
            return self.send("fatal", str(e))
        except Exception as e:
            return self.send("fatal", f"Couldn't read the {self.logger} log.\n\n{e}")
        self.send_log(log)
        painter = engine.Painter(TAGS)
        try:
            self.watch(log, engine.Watcher(log, cty), painter)
        finally:
            painter.show({})                # leave no colors behind

    def watch(self, log, watch, painter):
        heard, tail = {}, None
        while not self.stopping.is_set():
            try:
                if tail is None:
                    if not os.path.isdir(self.folder):
                        self.send("status", f"Folder not found: {self.folder}")
                        self.stopping.wait(5)
                        continue
                    tail = engine.Tail(self.folder, back=4 << 20)
                    cutoff = utcnow() - dt.timedelta(minutes=CATCH_UP_MIN)
                    batch = [watch.decode(*d) for d in tail.read() if d[0] >= cutoff]
                    for r in batch:
                        r["alert"] = False          # already in the past: stay quiet
                else:
                    if log.refresh():
                        self.send_log(log)
                        self.recheck.set()
                    batch = [watch.decode(*d) for d in tail.read()]
                for r in batch:
                    if self.blocked(r["call"], r["band"], r["ent"]):
                        r["needs"], r["alert"] = {}, False
                    if not r["call"] or not r["band"]:
                        continue
                    # Every station is kept, needed or not, so that changing the
                    # alert choices can bring one back.
                    key = r["call"], r["band"]
                    old = heard.get(key)
                    r["count"] = old["count"] + 1 if old else 1
                    r["best"] = max(old["best"], r["snr"]) if old else r["snr"]
                    r["listed"] = r["sure"] or bool(old and old["listed"])
                    heard[key] = r
                if self.recheck.is_set():
                    self.recheck.clear()
                    for key, r in heard.items():
                        needs = {} if self.blocked(*key, r["ent"]) else watch.needs(*key)
                        heard[key] = {**r, "needs": needs, "alert": False}
                    changed = True
                else:
                    changed = bool(batch)
                if changed:
                    self.send("needed", {k: r for k, r in heard.items()
                                         if r["needs"] and r["listed"]})
                if batch:
                    self.send("decodes", batch)
                self.send("tick", (tail.path, tail.band))
                recent = utcnow() - dt.timedelta(minutes=PAINT_MIN)
                painter.show({call: next(iter(r["needs"]))
                              for (call, band), r in heard.items()
                              if r["needs"] and band == tail.band and r["when"] > recent}
                             if self.paint else {})
            except OSError as e:
                self.send("status", f"Will retry: {e}")
            except Exception as e:
                self.send("status", f"Error: {type(e).__name__}: {e}")
            self.stopping.wait(1)

    def send_log(self, log):
        self.send("log", (log.count, log.source, log.worked, log.confirmed))


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"LRDigiMon {engine.__version__}")
        self.cfg = load_settings()
        self.scale = max(1.0, self.winfo_fpixels("1i") / 96)
        self.style_up()
        self.queue, self.worker, self.voice = queue.Queue(), None, None
        self.decodes = collections.deque(maxlen=KEEP_DECODES)
        self.needed, self.cty, self.log = {}, None, None
        self.last_decode = self.path = self.band = self.home = None
        self.problem = ""
        self.notifier = notify.Notifier(lambda: self.cfg)
        self.apply_engine()
        self.build()
        self.start_worker()
        threading.Thread(daemon=True, target=lambda: self.queue.put(
            (None, "voices", engine.Voice.names()))).start()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self.pump)
        self.after(1000, self.clock)

    # ------------------------------------------------------------ appearance
    def px(self, n):
        return round(n * self.scale)

    def style_up(self):
        have = set(tkfont.families())
        ui = next((f for f in ("Segoe UI", "DejaVu Sans") if f in have), "TkDefaultFont")
        mono = next((f for f in ("Consolas", "DejaVu Sans Mono") if f in have),
                    "TkFixedFont")
        self.f_ui, self.f_mono = tkfont.Font(family=ui, size=10), \
            tkfont.Font(family=mono, size=10)
        self.f_bold = tkfont.Font(family=ui, size=11, weight="bold")
        self.configure(bg=BG)
        self.option_add("*TCombobox*Listbox.background", PANEL)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.option_add("*TCombobox*Listbox.font", self.f_ui)
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure(".", background=BG, foreground=TEXT, font=self.f_ui,
                     bordercolor=EDGE, lightcolor=EDGE, darkcolor=EDGE,
                     troughcolor=BG, fieldbackground=PANEL, insertcolor=TEXT)
        st.configure("Head.TLabel", font=self.f_bold)
        st.configure("Dim.TLabel", foreground=DIM)
        st.configure("TButton", background=PANEL, padding=(self.px(10), self.px(3)))
        st.map("TButton", background=[("active", EDGE)])
        st.map("TCheckbutton", background=[("active", BG)],
               indicatorcolor=[("selected", ACCENT), ("!selected", PANEL)])
        for w in ("TCombobox", "TSpinbox"):
            st.configure(w, arrowcolor=TEXT, background=PANEL)
            st.map(w, fieldbackground=[("readonly", PANEL)],
                   foreground=[("readonly", TEXT)],
                   selectbackground=[("readonly", PANEL)],
                   selectforeground=[("readonly", TEXT)])
        st.configure("TNotebook", borderwidth=0)
        st.configure("TNotebook.Tab", background=BG, foreground=DIM,
                     padding=(self.px(14), self.px(5)))
        st.map("TNotebook.Tab", background=[("selected", PANEL)],
               foreground=[("selected", TEXT)])
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                     foreground=TEXT, borderwidth=0, font=self.f_mono,
                     rowheight=self.f_mono.metrics("linespace") + self.px(6))
        st.configure("Treeview.Heading", background=BG, foreground=DIM,
                     relief="flat", font=self.f_ui)
        st.map("Treeview.Heading", background=[("active", BG)])
        st.map("Treeview", background=[("selected", "#2c4a6b")],
               foreground=[("selected", "#ffffff")])
        st.configure("Vertical.TScrollbar", background=EDGE, arrowcolor=DIM)
        st.map("Vertical.TScrollbar", background=[("disabled", PANEL)],
               arrowcolor=[("disabled", EDGE)])
        st.configure("TPanedwindow", background=BG)
        st.configure("Sash", sashthickness=self.px(8), background=EDGE)

    def table(self, parent, cols, height):
        """cols: (id, heading, width, anchor); the last one stretches."""
        box = ttk.Frame(parent)
        t = ttk.Treeview(box, columns=[c[0] for c in cols], show="headings",
                         height=height, selectmode="browse")
        for i, (cid, head, width, anchor) in enumerate(cols):
            t.heading(cid, text=head, anchor=anchor)
            t.column(cid, width=self.px(width), minwidth=self.px(30), anchor=anchor,
                     stretch=i == len(cols) - 1)
        bar = ttk.Scrollbar(box, command=t.yview)
        t.configure(yscrollcommand=bar.set)
        t.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        for tag, color in TAGS.items():
            t.tag_configure(tag, foreground=color)
        t.tag_configure("stale", foreground="#66717d")
        t.box = box
        return t

    # ---------------------------------------------------------------- layout
    def build(self):
        c, pad = self.cfg, self.px(8)
        self.vars = {k: tk.BooleanVar(self, c[k])
                     for k in ("voice", "beep", "say_call", "on_top", "paint",
                                "block_na")}

        row = ttk.Frame(self, padding=(pad, pad, pad, 0))
        row.pack(fill="x")
        ttk.Label(row, text="Program", width=8).pack(side="left")
        self.programs = engine.decoders()
        self.program = ttk.Combobox(row, state="readonly", width=20,
                                    values=[*self.programs, CUSTOM])
        self.program.pack(side="left", padx=(0, pad * 2))
        self.program.bind("<<ComboboxSelected>>", self.pick_program)
        self.choose_first_program()
        ttk.Label(row, text="Logger").pack(side="left")
        self.logger = ttk.Combobox(row, state="readonly", width=10, values=engine.LOGGERS)
        self.logger.set(c["logger"])
        self.logger.pack(side="left", padx=self.px(6))
        self.logger.bind("<<ComboboxSelected>>", self.pick_logger)
        ttk.Button(row, text="Choose log...", command=self.choose_log
                   ).pack(side="left", padx=(0, pad * 2))
        ttk.Label(row, text="My call").pack(side="left")
        self.mycall = ttk.Entry(row, width=9)
        self.mycall.insert(0, c["mycall"])
        self.mycall.pack(side="left", padx=self.px(6))
        self.mycall.bind("<KeyRelease>", self.set_mycall)
        ttk.Checkbutton(row, text="Keep on top", variable=self.vars["on_top"],
                        command=self.toggles).pack(side="right")

        row = ttk.Frame(self, padding=(pad, pad, pad, 0))
        row.pack(fill="x")
        ttk.Label(row, text="Sound", width=8).pack(side="left")
        for key, text in (("voice", "Voice"), ("beep", "Beep"),
                          ("say_call", "Say callsign")):
            ttk.Checkbutton(row, text=text, variable=self.vars[key],
                            command=self.toggles).pack(side="left", padx=(0, pad))
            if key == "voice":
                self.voices = {DEFAULT_VOICE: ""}       # the rest arrive shortly
                self.voice_box = ttk.Combobox(row, state="readonly", width=15,
                                              values=[DEFAULT_VOICE])
                self.voice_box.set(self.short(c["voice_name"]) or DEFAULT_VOICE)
                self.voice_box.pack(side="left", padx=(0, pad * 2))
                self.voice_box.bind("<<ComboboxSelected>>", self.pick_voice)
        ttk.Button(row, text="Test sound", command=self.test_sound).pack(side="left")
        ttk.Checkbutton(row, text="Color calls in WSJT-X", variable=self.vars["paint"],
                        command=self.toggles).pack(side="left", padx=(pad * 2, 0))
        sound_row = row

        row = ttk.Frame(self, padding=(pad, pad, pad, pad))
        row.pack(fill="x")
        ttk.Label(row, text="Alert on", width=8).pack(side="left")
        self.alert_vars = {}
        for key, text in ALERT_LABELS.items():
            v = self.alert_vars[key] = tk.BooleanVar(self, c["alerts"][key])
            ttk.Checkbutton(row, text=text, variable=v, command=self.alert_choices
                            ).pack(side="left", padx=(0, pad))
        ttk.Checkbutton(row, text="Block US/Canada (except 6m)",
                        variable=self.vars["block_na"], command=self.block
                        ).pack(side="right")
        row = sound_row
        self.spins = {}
        for key, text, lo, hi in (("repeat_min", "Repeat (min)", 1, 240),
                                  ("min_decodes", "Min decodes", 1, 5)):
            s = self.spins[key] = ttk.Spinbox(row, from_=lo, to=hi, width=4,
                                              command=self.alert_choices)
            s.set(c[key])
            s.pack(side="right", padx=(self.px(4), 0))
            s.bind("<FocusOut>", lambda e: self.alert_choices())
            s.bind("<Return>", lambda e: self.alert_choices())
            ttk.Label(row, text=text).pack(side="right", padx=(pad, 0))

        self.status = ttk.Label(self, padding=(pad, self.px(5)), style="Dim.TLabel")
        self.status.pack(side="bottom", fill="x")

        tabs = ttk.Notebook(self)
        tabs.pack(fill="both", expand=True, padx=pad)
        live = ttk.PanedWindow(tabs, orient="vertical")
        tabs.add(live, text="Live")

        top = ttk.Frame(live, padding=(0, pad, 0, self.px(4)))
        live.add(top, weight=2)
        bar = ttk.Frame(top)
        bar.pack(fill="x", pady=(0, self.px(4)))
        ttk.Label(bar, text="Needed stations", style="Head.TLabel").pack(side="left")
        ttk.Label(bar, style="Dim.TLabel",
                  text="double-click to copy the call, right-click for more"
                  ).pack(side="left", padx=pad)
        self.need_table = self.table(top, [
            ("utc", "Last UTC", 72, "w"), ("band", "Band", 52, "w"),
            ("call", "Call", 110, "w"), ("snr", "dB", 44, "e"),
            ("best", "Best", 48, "e"), ("hz", "Hz", 54, "e"),
            ("n", "Heard", 56, "e"), ("cq", "CQ", 38, "center"),
            ("grid", "Grid", 54, "w"), ("country", "Country", 200, "w"),
            ("why", "Why you need it", 300, "w")], 7)
        self.need_table.box.pack(fill="both", expand=True)
        self.empty = ttk.Label(self.need_table, text="Nothing you need yet. "
                               "This list fills in as stations are decoded.",
                               background=PANEL, foreground=DIM)

        low = ttk.Frame(live, padding=(0, self.px(4), 0, 0))
        live.add(low, weight=3)
        bar = ttk.Frame(low)
        bar.pack(fill="x", pady=(0, self.px(4)))
        ttk.Label(bar, text="Decodes", style="Head.TLabel").pack(side="left")
        self.view = ttk.Combobox(bar, state="readonly", values=VIEWS, width=12)
        self.view.set(c["show"] if c["show"] in VIEWS else VIEWS[0])
        self.view.pack(side="left", padx=pad)
        self.view.bind("<<ComboboxSelected>>", self.change_view)
        self.view_hint = ttk.Label(bar, style="Dim.TLabel")
        self.view_hint.pack(side="left")
        ttk.Button(bar, text="Clear", command=self.clear).pack(side="right")
        self.dec_table = self.table(low, [
            ("utc", "UTC", 72, "w"), ("band", "Band", 52, "w"), ("snr", "dB", 44, "e"),
            ("dt", "DT", 44, "e"), ("hz", "Hz", 54, "e"),
            ("msg", "Message", 250, "w"), ("country", "Country", 200, "w"),
            ("note", "Note", 300, "w")], 12)
        self.dec_table.box.pack(fill="both", expand=True)

        need = ttk.Frame(tabs, padding=(0, pad, 0, 0))
        tabs.add(need, text="What I still need")
        bar = ttk.Frame(need)
        bar.pack(fill="x", pady=(0, self.px(4)))
        bands = [b for *_, b in engine.PLAN if b != "60m"]
        self.n_band = ttk.Combobox(bar, state="readonly", width=12,
                                   values=["Any band", *bands])
        self.n_mode = ttk.Combobox(bar, state="readonly", width=12,
                                   values=["Any mode", "Digital"])
        self.n_state = ttk.Combobox(bar, state="readonly", width=22,
                                    values=["Unworked + unconfirmed", "Never worked",
                                            "Unconfirmed"])
        for box in (self.n_band, self.n_mode, self.n_state):
            box.current(0)
            box.pack(side="left", padx=(0, pad))
            box.bind("<<ComboboxSelected>>", lambda e: self.fill_needs())
        self.n_count = ttk.Label(bar, style="Dim.TLabel")
        self.n_count.pack(side="left")
        self.n_table = self.table(need, [("pfx", "Prefix", 80, "w"),
                                         ("country", "Entity", 330, "w"),
                                         ("state", "Status", 300, "w")], 20)
        self.n_table.box.pack(fill="both", expand=True)

        self.build_phone(tabs)

        for t in (self.need_table, self.dec_table):
            t.bind("<Double-1>", self.copy_call)
            t.bind("<Button-3>", self.menu)
        self.hint()
        self.show_needed()
        self.attributes("-topmost", c["on_top"])
        self.minsize(self.px(1120), self.px(480))
        self.geometry(c["geometry"] or f"{self.px(1180)}x{self.px(740)}")

    # ----------------------------------------------------------------- phone
    def build_phone(self, tabs):
        c, pad = self.cfg, self.px(8)
        page = ttk.Frame(tabs, padding=(pad * 2, pad * 2))
        tabs.add(page, text="Phone")

        def line(gap=pad):
            row = ttk.Frame(page)
            row.pack(fill="x", pady=(0, gap))
            return row

        def words(text, style="Dim.TLabel"):
            ttk.Label(page, text=text, style=style, justify="left").pack(
                anchor="w", pady=(0, pad))

        words("Send alerts to your phone with Telegram", "Head.TLabel")
        words("Free, on Android and iPhone, through your own Telegram bot. LRDigiMon has "
              "to be running. If you made a bot for LRspots, the same one works here.")
        words("1.  In Telegram, open BotFather, send /newbot, then pick a name and a "
              "username ending in \"bot\".\n     It replies with your bot's token. "
              "Paste it here.\n"
              "2.  Open your new bot (BotFather sends you its link) and press Start.\n"
              "3.  Press Find my chat ID, then Send test. Then turn on Send to Telegram.")

        self.phone = {"phone_on": tk.BooleanVar(self, c["phone_on"]),
                      "phone_token": tk.StringVar(self, c["phone_token"]),
                      "phone_chat": tk.StringVar(self, c["phone_chat"])}
        row = line()
        ttk.Checkbutton(row, text="Send to Telegram", variable=self.phone["phone_on"]
                        ).pack(side="left", padx=(0, pad * 2))
        ttk.Button(row, text="Open BotFather",
                   command=lambda: webbrowser.open(notify.BOTFATHER)).pack(side="left")
        row = line()
        ttk.Label(row, text="Bot token", width=11).pack(side="left")
        token = ttk.Entry(row, width=52, show="\u2022", textvariable=self.phone["phone_token"])
        token.pack(side="left", padx=(0, pad))
        show = tk.BooleanVar(self, False)
        ttk.Checkbutton(row, text="Show", variable=show, command=lambda: token.configure(
            show="" if show.get() else "\u2022")).pack(side="left")
        page.show = show                    # tkinter forgets variables nothing holds
        row = line()
        ttk.Label(row, text="Chat ID", width=11).pack(side="left")
        ttk.Entry(row, width=18, textvariable=self.phone["phone_chat"]).pack(
            side="left", padx=(0, pad))
        self.phone_buttons = [
            ttk.Button(row, text="Find my chat ID", command=lambda: self.phone_job("find")),
            ttk.Button(row, text="Send test", command=lambda: self.phone_job("test"))]
        for b in self.phone_buttons:
            b.pack(side="left", padx=(0, pad))
        self.phone_note = ttk.Label(page)
        self.phone_note.pack(anchor="w", pady=(0, pad * 2))

        words("What to send", "Head.TLabel")
        row = line()
        self.phone_kinds = {}
        for key, text in ALERT_LABELS.items():
            v = self.phone_kinds[key] = tk.BooleanVar(self, key in c["phone_kinds"])
            ttk.Checkbutton(row, text=text, variable=v, command=self.phone_changed).pack(
                side="left", padx=(0, pad))
        words("An alert type has to be ticked at the top of the window as well.")
        row = line()
        ttk.Label(row, text="Send the same station on the same band at most every"
                  ).pack(side="left")
        self.phone_repeat = ttk.Spinbox(row, from_=1, to=1440, width=5,
                                        command=self.phone_changed)
        self.phone_repeat.set(c["phone_repeat"])
        self.phone_repeat.pack(side="left", padx=self.px(6))
        for event in ("<FocusOut>", "<Return>"):
            self.phone_repeat.bind(event, lambda e: self.phone_changed())
        ttk.Label(row, text="minutes").pack(side="left")
        words("Changes are saved as you make them. The token is kept in "
              "lrdigimon_settings.json, so don't share that file.")
        for v in self.phone.values():
            v.trace_add("write", lambda *a: self.phone_changed())

    def phone_changed(self):
        for key, v in self.phone.items():
            value = v.get()
            self.cfg[key] = value.strip() if isinstance(value, str) else value
        self.cfg["phone_kinds"] = [k for k, v in self.phone_kinds.items() if v.get()]
        try:
            self.cfg["phone_repeat"] = min(1440, max(1, int(self.phone_repeat.get())))
        except ValueError:
            self.phone_repeat.set(self.cfg["phone_repeat"])
        self.notifier.last_error = ""
        self.save()

    def phone_say(self, text, ok=True):
        self.phone_note.configure(text=text, foreground=TAGS["BAND" if ok else "ENTITY"])

    def phone_job(self, job):
        """Talk to Telegram without freezing the window."""
        token, chat = self.cfg["phone_token"], self.cfg["phone_chat"]
        if not token:
            return self.phone_say("Paste your bot's token first. BotFather sends it.", False)
        if job == "test" and not chat:
            return self.phone_say("Press Find my chat ID first.", False)
        self.phone_say("Looking..." if job == "find" else "Sending...")
        for b in self.phone_buttons:
            b.state(["disabled"])

        def work():
            try:
                if job == "find":
                    result = notify.find_chat_id(token)
                else:
                    result = notify.send(token, chat, "LRDigiMon test",
                                         "If you can read this, alerts will reach this phone. 73")
                self.queue.put((None, "phone", (job, result, "")))
            except Exception as e:
                why = str(e) if isinstance(e, notify.TelegramError) else type(e).__name__
                self.queue.put((None, "phone", (job, None, why)))
        threading.Thread(target=work, daemon=True).start()

    def phone_done(self, job, result, error):
        for b in self.phone_buttons:
            b.state(["!disabled"])
        if error:
            self.phone_say(("Couldn't find it: " if job == "find" else "Couldn't send: ")
                           + error, False)
        elif job == "find":
            chat, who = result
            self.phone["phone_chat"].set(chat)
            self.phone_say(f"Found your chat{' with ' + who if who else ''}. "
                           "Now press Send test.")
        else:
            self.phone_say("Sent. Check your phone." + (
                "" if self.cfg["phone_on"] else " Then turn on Send to Telegram."))

    # -------------------------------------------------------------- settings
    def choose_first_program(self):
        c = self.cfg
        if c["program"] in self.programs:
            c["folder"] = self.programs[c["program"]]
        elif not (c["program"] == CUSTOM and c["folder"]):
            # First run: whichever program has decoded most recently.
            def newest(name):
                try:
                    folder = self.programs[name]
                    return max(os.stat(os.path.join(folder, f)).st_mtime
                               for f in os.listdir(folder) if f.upper().endswith("ALL.TXT"))
                except (OSError, ValueError):
                    return 0
            c["program"] = max(self.programs, key=newest)
            c["folder"] = self.programs[c["program"]]
        self.program.set(c["program"])

    def pick_program(self, _=None):
        name = self.program.get()
        if name == CUSTOM:
            folder = filedialog.askdirectory(
                parent=self, title="Folder that contains ALL.TXT",
                initialdir=self.cfg["folder"] or engine.LOCAL)
            if not folder:
                self.program.set(self.cfg["program"])
                return
        else:
            folder = self.programs[name]
        same = os.path.normcase(folder) == os.path.normcase(self.cfg["folder"])
        self.cfg.update(program=name, folder=folder)
        self.save()
        if not same:                        # WSJT-X and Improved share a folder
            self.start_worker()

    def pick_logger(self, _=None):
        kind = self.logger.get()
        if kind == self.cfg["logger"]:
            return
        path = self.cfg["logs"].get(kind) or (engine.find_n3fjp() if kind == "N3FJP" else "")
        if path:
            self.use_log(kind, path)
        else:
            self.choose_log()               # first time with this logger

    def choose_log(self):
        kind = self.logger.get()
        now = self.cfg["logs"].get(kind, "")
        if kind == "Logger32":
            path = filedialog.askdirectory(parent=self, title="Logger32 folder",
                                           initialdir=now)
        else:
            path = filedialog.askopenfilename(
                parent=self, title=f"Choose your {kind} log", filetypes=LOG_TYPES[kind],
                initialdir=os.path.dirname(now) or os.path.expanduser("~"))
        if path:
            self.use_log(kind, path)
        else:
            self.logger.set(self.cfg["logger"])     # cancelled: leave things alone

    def use_log(self, kind, path):
        self.cfg["logger"] = kind
        self.cfg["logs"][kind] = path
        self.save()
        self.start_worker()

    def set_mycall(self, _=None):
        self.cfg["mycall"] = self.mycall.get().strip().upper()
        self.home = self.cty.find(self.cfg["mycall"]) if self.cty else None
        self.refill()
        self.save()

    def toggles(self):
        for k, v in self.vars.items():
            self.cfg[k] = v.get()
        self.attributes("-topmost", self.cfg["on_top"])
        if not self.cfg["voice"] and self.voice:
            self.voice.stop()               # cut off mid-sentence
            self.voice = None
        if self.worker:
            self.worker.paint = self.cfg["paint"]
            self.worker.block_na = self.cfg["block_na"]
        self.save()

    def block(self):
        self.toggles()
        self.worker.recheck.set()
        self.refill()

    def alert_choices(self):
        self.cfg["alerts"] = {k: v.get() for k, v in self.alert_vars.items()}
        for key, spin in self.spins.items():
            try:
                lo, hi = int(spin.cget("from")), int(spin.cget("to"))
                self.cfg[key] = min(hi, max(lo, int(spin.get())))
            except ValueError:
                pass
            spin.set(self.cfg[key])
        self.apply_engine()
        if self.worker:
            self.worker.recheck.set()
        self.save()

    def apply_engine(self):
        engine.ALERT_ON.update(self.cfg["alerts"])
        engine.MIN_DECODES = self.cfg["min_decodes"]
        engine.REPEAT_MIN = self.cfg["repeat_min"]

    def save(self):
        try:
            with open(SETTINGS + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2)
            os.replace(SETTINGS + ".tmp", SETTINGS)
        except OSError as e:
            self.problem = f"Couldn't save settings: {e}"

    # ---------------------------------------------------------------- worker
    def start_worker(self):
        ignored = set()
        if self.worker:
            self.worker.stopping.set()
            self.worker.join(2)             # lets it take its colors back
            ignored = self.worker.ignored
        self.path = self.band = self.last_decode = None
        self.problem = "Reading log..."
        self.clear()
        self.needed, self.log = {}, None
        self.show_needed()
        kind = self.cfg["logger"]
        self.worker = Worker(kind, self.cfg["logs"].get(kind, ""), self.cfg["folder"],
                             self.queue, self.cfg["paint"], self.cfg["block_na"])
        self.worker.ignored = ignored
        self.worker.start()

    def pump(self):
        try:
            while True:
                sender, kind, data = self.queue.get_nowait()
                if kind == "voices":
                    self.got_voices(data)
                elif kind == "phone":
                    self.phone_done(*data)
                elif sender is self.worker:
                    self.handle(kind, data)
        except queue.Empty:
            pass
        self.after(150, self.pump)

    def handle(self, kind, data):
        if kind == "decodes":
            self.last_decode = max(r["when"] for r in data)
            self.add_decodes(data)
            for r in data:
                if r["alert"]:
                    self.notifier.on_alert(r)
                    self.announce(engine.spoken(r, self.cfg["say_call"]))
        elif kind == "needed":
            self.needed = data
            self.show_needed()
        elif kind == "tick":
            self.path, self.band = data
            self.problem = ""
        elif kind == "log":
            self.log = data
            self.fill_needs()
        elif kind == "countries":
            self.cty = data
            self.home = data.find(self.cfg["mycall"])
        elif kind == "status":
            self.problem = data
        elif kind == "fatal":
            self.problem = data.splitlines()[0]
            messagebox.showerror("LRDigiMon", data, parent=self)
        self.show_status()

    def announce(self, text):
        if self.cfg["beep"]:
            engine.beep()
        if self.cfg["voice"]:
            if not (self.voice and self.voice.say(text)):
                self.voice = engine.Voice(self.cfg["voice_name"])         # first use, or it had stopped
                if not self.voice.say(text):
                    self.problem = "Windows speech didn't start"

    @staticmethod
    def short(name):
        return re.sub(r"^Microsoft | Desktop$", "", name)

    def got_voices(self, names):
        self.voices = {DEFAULT_VOICE: "", **{self.short(n): n for n in names}}
        self.voice_box["values"] = list(self.voices)

    def pick_voice(self, _=None):
        self.cfg["voice_name"] = self.voices.get(self.voice_box.get(), "")
        self.save()
        if self.voice:
            self.voice.stop()
            self.voice = None
        if self.cfg["voice"]:
            self.test_sound()                   # hear it straight away

    def test_sound(self):
        self.announce("Test alert. Armenia, " +
                      ("E K stroke R X 3 D P K, " if self.cfg["say_call"] else "") +
                      "new on 40m")

    # ---------------------------------------------------------------- tables
    def show_needed(self):
        t, now = self.need_table, utcnow()
        chosen = t.selection()
        t.delete(*t.get_children())
        for (call, band), r in sorted(self.needed.items(),
                                      key=lambda kv: kv[1]["when"], reverse=True):
            stale = now - r["when"] > dt.timedelta(minutes=STALE_MIN)
            t.insert("", "end", iid=f"{call} {band}",
                     tags=("stale" if stale else next(iter(r["needs"])),),
                     values=(f"{r['when']:%H:%M:%S}", band, call, f"{r['snr']:+d}",
                             f"{r['best']:+d}", r["offset"], r["count"],
                             "CQ" if r["cq"] else "", r["grid"] or "", r["country"],
                             ", ".join(r["needs"].values())))
        if chosen and t.exists(chosen[0]):
            t.selection_set(chosen)
        if self.needed:
            self.empty.place_forget()
        else:
            self.empty.place(relx=.5, rely=.5, anchor="center")

    def for_me(self, r):
        first = r["msg"].split()[0].strip("<>") if r["msg"].split() else ""
        return bool(self.cfg["mycall"]) and first == self.cfg["mycall"]

    def wanted(self, r):
        view = self.view.get()
        if (self.cfg["block_na"] and r["ent"] in NORTH_AMERICA and r["band"] != "6m"
                and not self.for_me(r)):        # but never hide someone calling you
            return False
        if view == "All stations":
            return True
        if view == "CQ calls":
            return r["cq"]
        if r["needs"]:
            return True
        return view == "Relevant" and (
            self.for_me(r) or r["cq"] and bool(r["ent"]) and r["ent"] != self.home)

    def add_decodes(self, batch):
        t = self.dec_table
        follow = t.yview()[1] > .999            # don't jump if scrolled back
        for r in batch:
            self.decodes.append(r)
            if not self.wanted(r):
                continue
            if self.for_me(r):
                tag, note = "me", "Calling you"
                if r["needs"]:
                    note += ": " + ", ".join(r["needs"].values())
            elif r["needs"]:
                tag, note = next(iter(r["needs"])), ", ".join(r["needs"].values())
            else:
                tag, note = ("cq" if r["cq"] else "plain"), ""
            if r["worked"]:
                note = (note + "; " if note else "") + f"worked on {r['band']}"
            t.insert("", "end", tags=(tag,), values=(
                f"{r['when']:%H:%M:%S}", r["band"] or "", f"{r['snr']:+d}", r["dt"],
                r["offset"], r["msg"].rstrip(" *^"), r["country"], note))
        rows = t.get_children()
        if len(rows) > KEEP_DECODES:
            t.delete(*rows[:len(rows) - KEEP_DECODES])
        if follow and rows:
            t.see(rows[-1])

    def refill(self):
        old = list(self.decodes)
        self.clear()
        self.add_decodes(old)
        rows = self.dec_table.get_children()
        if rows:
            self.dec_table.see(rows[-1])

    def change_view(self, _=None):
        self.cfg["show"] = self.view.get()
        self.hint()
        self.refill()
        self.save()

    def hint(self):
        self.view_hint["text"] = {
            "Relevant": "needed stations, anyone calling you, and DX calling CQ",
            "Needed": "only stations you need", "CQ calls": "everyone calling CQ",
            "All stations": "everyone heard, calling CQ or not"}[self.view.get()]

    def clear(self):
        self.decodes.clear()
        self.dec_table.delete(*self.dec_table.get_children())

    def fill_needs(self):
        if not (self.log and self.cty):
            return
        _, _, worked, confirmed = self.log
        band, dig = self.n_band.get(), self.n_mode.get() == "Digital"
        state, rows = self.n_state.get(), []
        for e in self.cty.current:
            key = (("dig" if dig else "ent", e) if band == "Any band"
                   else ("digband" if dig else "band", e, band))
            if key in confirmed:
                continue
            kind = "Unconfirmed" if key in worked else "Never worked"
            if state not in ("Unworked + unconfirmed", kind):
                continue
            rows.append((self.cty.main_prefix[e], self.cty.name[e], kind))
        t = self.n_table
        t.delete(*t.get_children())
        for r in sorted(rows, key=lambda r: r[1]):
            t.insert("", "end", values=r, tags=("CONFIRM" if r[2][0] == "U" else "cq",))
        new = sum(r[2][0] == "N" for r in rows)
        self.n_count["text"] = f"{new} never worked, {len(rows) - new} unconfirmed"

    # --------------------------------------------------------------- actions
    def call_at(self, event):
        t = event.widget
        row = t.identify_row(event.y)
        if not row:
            return None
        t.selection_set(row)
        if t is self.need_table:
            return row.split()[0]
        return engine.sender(str(t.set(row, "msg")))[0]

    def copy_call(self, event):
        call = self.call_at(event)
        if call:
            self.copy(call)

    def copy(self, call):
        self.clipboard_clear()
        self.clipboard_append(call)
        self.status["text"] = f"Copied {call}"

    def menu(self, event):
        call = self.call_at(event)
        if not call:
            return
        m = tk.Menu(self, tearoff=False, bg=PANEL, fg=TEXT, activebackground=ACCENT,
                    font=self.f_ui)
        m.add_command(label=f"Copy {call}", command=lambda: self.copy(call))
        m.add_command(label="Open on QRZ.com", command=lambda: webbrowser.open(
            "https://www.qrz.com/db/" + call))
        m.add_separator()
        ignored = call in self.worker.ignored
        m.add_command(label=("Stop ignoring " if ignored else "Ignore until I close: ")
                      + call, command=lambda: self.ignore(call, not ignored))
        m.tk_popup(event.x_root, event.y_root)

    def ignore(self, call, on):
        (self.worker.ignored.add if on else self.worker.ignored.discard)(call)
        self.worker.recheck.set()

    # ---------------------------------------------------------------- status
    def show_status(self):
        parts, name = [], self.cfg["program"]
        if name == CUSTOM:
            name = os.path.basename(self.cfg["folder"])
        if self.problem:
            parts.append(self.problem)
        elif not self.path:
            parts.append(f"No ALL.TXT in the {name} folder. Has it decoded anything, "
                         "and is saving to ALL.TXT turned on?")
        else:
            parts.append(name + (f" on {self.band}" if self.band else ""))
            if self.last_decode:
                age = max(0, int((utcnow() - self.last_decode).total_seconds()))
                parts.append(f"last decode {self.last_decode:%H:%M:%S}z" + (
                    "" if age < 120 else f" ({age // 60} min ago)"))
            else:
                parts.append(f"no decodes in the last {CATCH_UP_MIN} min")
        if self.log:
            parts.append(f"{self.log[0]:,} QSOs from {self.log[1]}")
        if self.cfg["phone_on"]:
            error = self.notifier.last_error
            parts.append("Phone: " + (error or "on"))
        self.status["text"] = "   |   ".join(parts)

    def clock(self):
        self.title(f"LRDigiMon {engine.__version__}   {utcnow():%H:%M:%S}z")
        if int(time.time()) % 5 == 0:
            self.show_status()
        if int(time.time()) % 30 == 0:
            self.show_needed()              # dims the ones that have gone quiet
        self.after(1000, self.clock)

    def close(self):
        self.cfg["geometry"] = self.geometry() if self.state() == "normal" \
            else self.cfg["geometry"]
        self.save()
        if self.worker:
            self.worker.stopping.set()
            self.worker.join(2)
        if self.voice:
            self.voice.stop()
        self.destroy()


if __name__ == "__main__":
    if os.name == "nt":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)      # sharp text
        except (AttributeError, OSError):
            pass
    app = App()
    if "--smoke-test" in sys.argv:      # used by the build: open, save settings, quit
        messagebox.showerror = lambda *a, **k: None
        app.after(4000, app.close)
    app.mainloop()
