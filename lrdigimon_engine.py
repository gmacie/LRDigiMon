#!/usr/bin/env python3
r"""
lrdigimon_engine.py - FT8/FT4 "needed" alerts from your log + JTDX / WSJT-X

Watches the ALL.TXT decode log and speaks up when a station you still need is
decoded. Read-only: it never writes to your logger's, JTDX's or WSJT-X's files.
The window version can also color needed calls in WSJT-X, on this PC, and send
alerts to your phone if you set that up.

Logs: Logger32, Log4OM 2 (SQLite), N3FJP (ACLog), or any ADIF file.

    python lrdigimon_engine.py                watch live in this console
    python lrdigimon_engine.py --summary      show what you still need, then exit
    python lrdigimon_engine.py --replay 20    run the last 20 MB of decodes, silently
    python lrdigimon_engine.py --test         play a sample alert, then exit
    python lrdigimon_engine.py --logger Log4OM --log "C:\path\mylog.SQLite"
    python lrdigimon_engine.py --mute         no voice or beep

For the window version run lrdigimon.pyw, which uses this file.
Needs Python 3.9+ on Windows. No extra packages.
"""
import argparse, ctypes, datetime as dt, glob, json, os, pathlib, re
import shutil, socket, sqlite3, struct, subprocess, sys, tempfile, time
import xml.etree.ElementTree as ET

__version__ = "0.3.0"

# The app's own folder, where its settings and log copy live. In the packaged
# .exe, __file__ is a temporary folder, so use the .exe's location instead.
HOME = os.path.dirname(os.path.abspath(
    sys.executable if getattr(sys, "frozen", False) else __file__))

# ------------------------------------------------------------------ settings
LOGGER     = "Logger32"              # Logger32, Log4OM, N3FJP or ADIF
LOG_PATH   = r"C:\Logger32"          # folder for Logger32, file for the others
LOGGER32   = r"C:\Logger32"
LOGBOOK    = "Logbook32"             # logbook name
COPY       = os.path.join(HOME, "lrdigimon_log.json")    # this script's copy of the log
EXPORTS    = r"reports\*_all_*.adi"     # used only until the database is read once
LOCAL      = os.environ.get("LOCALAPPDATA", "")

ALERT_ON = {
    "ENTITY":  True,    # all-time new one, or never confirmed
    "DIGITAL": True,    # entity not yet confirmed on a digital mode
    "BAND":    True,    # entity never worked on this band
    "CONFIRM": True,    # worked on this band, not confirmed
    "DIGBAND": False,   # band is confirmed, but not on digital
    "YEAR":    True,    # entity not worked this year (DX Marathon)
    "GRID":    True,    # new 6m grid
}
MIN_DECODES   = 2       # must be decoded this many times (weeds out false decodes)
WITHIN_MIN    = 10      # ...inside this many minutes
REPEAT_MIN    = 30      # don't repeat the same station/band for this long
SKIP_IF_WORKED = True   # CONFIRM/DIGBAND: skip a station already worked on that band
IGNORE_BANDS  = set()   # e.g. {"60m", "10m"}
# ---------------------------------------------------------------------------

DIGITAL = {"FT8", "FT4", "MFSK", "RTTY", "PSK", "PSK31", "JT65", "JT9", "DATA",
           "JS8", "Q65", "MSK144", "FST4", "PSK63", "OLIVIA", "CONTESTI", "DOMINO",
           "THOR", "HELL", "PACKET", "DIGITAL", "DIG"}
LOGGERS = ["Logger32", "Log4OM", "N3FJP", "ADIF"]
ORDER = list(ALERT_ON)
PLAN = [(1.8, 2, "160m"), (3.5, 4, "80m"), (5, 5.5, "60m"), (7, 7.3, "40m"),
        (10.1, 10.15, "30m"), (14, 14.35, "20m"), (18, 18.2, "17m"),
        (21, 21.45, "15m"), (24.8, 25, "12m"), (28, 29.7, "10m"), (50, 54, "6m")]
FIELD = re.compile(r"<([A-Za-z0-9_]+):\d+[^>]*>([^<]*)")
US_STATE = re.compile(r"^[AKNW][A-Z]?\d[A-Z]{1,3}/\d[A-Z]{2}$")     # W1AW/7OR
CALL = re.compile(r"^(?=[A-Z0-9/]*\d)(?=[A-Z0-9/]*[A-Z])"
                  r"(?:[A-Z0-9]{1,4}\d[A-Z]{1,5}|[A-Z0-9]+(?:/[A-Z0-9]+)+)$")
GRID = re.compile(r"^(?!RR73)[A-R]{2}\d\d$")


def decoders():
    """{name: data folder}. WSJT-X Improved shares WSJT-X's folder, but WS, its new
    name, has its own. So does a copy started with --rig-name: "WSJT-X - FT991"."""
    found = {"JTDX": os.path.join(LOCAL, "JTDX"),
             "WSJT-X": os.path.join(LOCAL, "WSJT-X"),
             "WSJT-X Improved": os.path.join(LOCAL, "WSJT-X"),
             "WS": os.path.join(LOCAL, "WS")}
    for kind in ("JTDX", "WSJT-X", "WS"):
        for path in sorted(glob.glob(os.path.join(glob.escape(LOCAL), kind + " - *"))):
            if os.path.isdir(path):
                found[os.path.basename(path)] = path
    return found


def band_of(mhz):
    return next((b for lo, hi, b in PLAN if lo <= mhz <= hi), None)


class LogError(Exception):
    """A problem with the log or country file, worded for the person."""


class Countries:
    """Callsign -> DXCC, using the Club Log cty.xml that Logger32 maintains."""
    source = "cty.xml"

    def __init__(self, path):
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        sec = {}
        for part in ET.parse(path).getroot():
            sec[part.tag.split("}")[-1]] = [
                {c.tag.split("}")[-1]: c.text for c in e} for e in part]

        def live(name):
            return {e["call"]: int(e.get("adif") or 0) for e in sec.get(name, [])
                    if (e.get("start") or "0")[:19] <= now <= (e.get("end") or "9")[:19]}

        self.name = {int(e["adif"]): e["name"].title() for e in sec["entities"]}
        self.main_prefix = {int(e["adif"]): e.get("prefix") or "" for e in sec["entities"]}
        self.current = {int(e["adif"]) for e in sec["entities"]
                        if e.get("deleted") == "false"}
        self.exact, self.prefix = live("exceptions"), live("prefixes")
        self.invalid = set(live("invalid_operations"))

    def find(self, call):
        if call in self.invalid:
            return None
        if call.endswith(("/MM", "/AM")):       # at sea or in the air: no country
            return None
        if call in self.exact:
            return self.exact[call]
        if US_STATE.match(call):
            return 291
        parts = call.split("/")
        if len(parts) > 1:
            parts = [p for p in parts
                     if p not in ("P", "M", "QRP", "A", "R", "B", "LH")] or parts[:1]
            if len(parts) > 1 and re.fullmatch(r"\d", parts[1]):
                parts = [re.sub(r"\d", parts[1], parts[0], count=1)]
            call = min(parts, key=len)
        if call.startswith("KG4") and len(call) > 3 and not re.fullmatch(r"KG4[A-Z]{2}", call):
            return 291
        for n in range(len(call), 0, -1):
            if call[:n] in self.prefix:
                return self.prefix[call[:n]]
        return None


# cty.dat identifies countries by prefix; this gives each its DXCC number.
# European-only extras (Sicily, Shetland...) map to the country they count as.
DXCC = dict(p.split(":") for p in (
    "1A:246 1S:247 3A:260 3B6:4 3B8:165 3B9:207 3C:49 3C0:195 3D2:176 3D2/C:489 "
    "3D2/R:460 3DA:468 3V:474 3W:293 3X:107 3Y/B:24 3Y/P:199 4J:18 4L:75 4O:514 "
    "4S:315 4U1I:117 4U1U:289 4U1V:206 4W:511 4X:336 5A:436 5B:215 5H:470 5N:450 "
    "5R:438 5T:444 5U:187 5V:483 5W:190 5X:286 5Z:430 6W:456 6Y:82 7O:492 7P:432 "
    "7Q:440 7X:400 8P:62 8Q:159 8R:129 9A:497 9G:424 9H:257 9J:482 9K:348 9L:458 "
    "9M2:299 9M6:46 9N:369 9Q:414 9U:404 9V:381 9X:454 9Y:90 A2:402 A3:160 A4:370 "
    "A5:306 A6:391 A7:376 A9:304 AP:372 BS7:506 BV:386 BV9P:505 BY:318 C2:157 "
    "C3:203 C5:422 C6:60 C9:181 CE:112 CE0X:217 CE0Y:47 CE0Z:125 CE9:13 CM:70 "
    "CN:446 CP:104 CT:272 CT3:256 CU:149 CX:144 CY0:211 CY9:252 D2:401 D4:409 "
    "D6:411 DL:230 DU:375 E3:51 E4:510 E5/N:191 E5/S:234 E6:188 E7:501 EA:281 "
    "EA6:21 EA8:29 EA9:32 EI:245 EK:14 EL:434 EP:330 ER:179 ES:52 ET:53 EU:27 "
    "EX:135 EY:262 EZ:280 F:227 FG:79 FH:169 FJ:516 FK:162 FK/C:512 FM:84 FO:175 "
    "FO/A:508 FO/C:36 FO/M:509 FP:277 FR:453 FS:213 FT/G:99 FT/J:124 FT/T:276 "
    "FT/W:41 FT/X:131 FT/Z:10 FW:298 FY:63 G:223 GD:114 GI:265 GJ:122 GM:279 "
    "GM/S:279 GU:106 GW:294 H4:185 H40:507 HA:239 HB:287 HB0:251 HC:120 HC8:71 "
    "HH:78 HI:72 HK:116 HK0/A:216 HK0/M:161 HL:137 HP:88 HR:80 HS:387 HV:295 HZ:378 "
    "I:248 IG9:248 IS:225 IT9:248 J2:382 J3:77 J5:109 J6:97 J7:95 J8:98 JA:339 "
    "JD/M:177 JD/O:192 JT:363 JW:259 JW/B:259 JX:118 JY:342 K:291 KG4:105 KH0:166 "
    "KH1:20 KH2:103 KH3:123 KH4:174 KH5:197 KH6:110 KH7K:138 KH8:9 KH8/S:515 "
    "KH9:297 KL:6 KP1:182 KP2:285 KP4:202 KP5:43 LA:266 LU:100 LX:254 LY:146 LZ:212 "
    "OA:136 OD:354 OE:206 OH:224 OH0:5 OJ0:167 OK:503 OM:504 ON:209 OX:237 OY:222 "
    "OZ:221 P2:163 P4:91 P5:344 PA:263 PJ2:517 PJ4:520 PJ5:519 PJ7:518 PY:108 "
    "PY0F:56 PY0S:253 PY0T:273 PZ:140 R1FJ:61 S0:302 S2:305 S5:499 S7:379 S9:219 "
    "SM:284 SP:269 ST:466 SU:478 SV:236 SV/A:180 SV5:45 SV9:40 T2:282 T30:301 "
    "T31:31 T32:48 T33:490 T5:232 T7:278 T8:22 TA:390 TA1:390 TF:242 TG:76 TI:308 "
    "TI9:37 TJ:406 TK:214 TL:408 TN:412 TR:420 TT:410 TU:428 TY:416 TZ:442 UA:54 "
    "UA2:126 UA9:15 UK:292 UN:130 UR:288 V2:94 V3:66 V4:249 V5:464 V6:173 V7:168 "
    "V8:345 VE:1 VK:150 VK0H:111 VK0M:153 VK9C:38 VK9L:147 VK9M:171 VK9N:189 "
    "VK9W:303 VK9X:35 VP2E:12 VP2M:96 VP2V:65 VP5:89 VP6:172 VP6/D:513 VP8:141 "
    "VP8/G:235 VP8/H:241 VP8/O:238 VP8/S:240 VP9:64 VQ9:33 VR:321 VU:324 VU4:11 "
    "VU7:142 XE:50 XF4:204 XT:480 XU:312 XW:143 XX9:152 XZ:309 YA:3 YB:327 YI:333 "
    "YJ:158 YK:384 YL:145 YN:86 YO:275 YS:74 YU:296 YV:148 YV0:17 Z2:452 Z3:502 "
    "Z6:522 Z8:521 ZA:7 ZB:233 ZC4:283 ZD7:250 ZD8:205 ZD9:274 ZF:69 ZK3:270 ZL:170 "
    "ZL7:34 ZL8:133 ZL9:16 ZP:132 ZS:462 ZS8:201 "
    ).split())


class CtyDat(Countries):
    """The same, using AD1C's cty.dat, which comes with JTDX and WSJT-X."""
    source = "cty.dat"

    def __init__(self, path):
        self.name, self.main_prefix = {}, {}
        self.exact, self.prefix, self.invalid = {}, {}, set()
        with open(path, encoding="latin-1") as f:
            records = f.read().split(";")
        for rec in records:
            head = rec.strip().split(":")
            if len(head) < 9:
                continue
            main = head[7].strip().upper()
            ent = int(DXCC.get(main.lstrip("*"), 0))
            if not ent:
                continue
            if not main.startswith("*"):
                self.name[ent], self.main_prefix[ent] = head[0].strip(), main
            for alias in head[8].split(","):
                alias = re.sub(r"\(.*?\)|\[.*?\]|<.*?>|\{.*?\}|~.*?~", "", alias).strip()
                if alias.startswith("="):
                    self.exact[alias[1:]] = ent
                elif alias:
                    self.prefix[alias] = ent
        self.current = set(self.name)
        if len(self.current) < 300:
            raise LogError(f"{path} doesn't look like a complete cty.dat.")


def load_countries(logger32=LOGGER32):
    """Logger32's cty.xml if there is one, otherwise the newest cty.dat around."""
    here = HOME
    for folder in (logger32, here):
        try:
            return Countries(os.path.join(folder, "cty.xml"))
        except (OSError, ET.ParseError, KeyError):
            pass
    found = [p for p in (os.path.join(d, "cty.dat") for d in [here, *decoders().values()])
             if os.path.isfile(p)]
    if not found:
        raise LogError("No country file found.\nPut cty.dat from country-files.com in "
                       f"{here} and try again.")
    return CtyDat(max(found, key=os.path.getmtime))


class Log:
    """What has been worked and confirmed. Each logger has its own reader below."""

    @staticmethod
    def _parse(text):
        r = {k.upper(): v.strip() for k, v in FIELD.findall(text)}
        return r if {"CALL", "BAND", "QSO_DATE", "TIME_ON"} <= r.keys() else None

    @staticmethod
    def _key(r):
        return r["CALL"], r["BAND"].lower(), r["QSO_DATE"], r["TIME_ON"][:4]

    def _index(self, qsos):
        self.count = len(qsos)
        self.year = dt.datetime.now(dt.timezone.utc).strftime("%Y")
        worked, confirmed, calls = set(), set(), set()
        for r in qsos:
            band, ent = r["BAND"].lower(), int(r.get("DXCC") or 0)
            ok = r.get("LOTW_QSL_RCVD") == "Y" or r.get("QSL_RCVD") == "Y"
            calls.add((r["CALL"], band))
            keys = []
            if ent:
                if r["QSO_DATE"].startswith(self.year):
                    keys.append(("year", ent))
                if band != "60m":               # 60m doesn't count for DXCC
                    keys += [("ent", ent), ("band", ent, band)]
                    if r.get("MODE", "").upper() in DIGITAL:
                        keys += [("dig", ent), ("digband", ent, band)]
            if band == "6m" and r.get("GRIDSQUARE"):
                keys.append(("grid", r["GRIDSQUARE"][:4].upper()))
            worked.update(keys)
            if ok:
                confirmed.update(keys)
        self.worked, self.confirmed, self.calls = worked, confirmed, calls

    def needs(self, call, ent, band, grid):
        """{category: wording} for one decoded station."""
        W, C, out = self.worked, self.confirmed, {}
        repeat = SKIP_IF_WORKED and (call, band) in self.calls
        if ent and band != "60m":
            if ("ent", ent) not in C:
                out["ENTITY"] = ("never confirmed" if ("ent", ent) in W
                                 else "all-time new one")
            elif ("dig", ent) not in C:
                out["DIGITAL"] = "needed on digital"
            if ("band", ent, band) not in W:
                out["BAND"] = f"new on {band}"
            elif ("band", ent, band) not in C:
                if not repeat:
                    out["CONFIRM"] = f"unconfirmed on {band}"
            elif ("digband", ent, band) not in C and not repeat:
                out["DIGBAND"] = f"{band} needed on digital"
        if ent and ("year", ent) not in W:
            out["YEAR"] = f"new for {self.year}"
        if band == "6m" and grid and ("grid", grid) not in W:
            out["GRID"] = f"new 6m grid {grid}"
        return {k: v for k, v in out.items() if ALERT_ON.get(k)}


class Logger32Log(Log):
    """The Logger32 logbook, kept current.

    Logger32 locks its database while it is open. So: read the database when it
    is free and keep a copy beside this script; while Logger32 is running, use
    that copy plus the audit trail, where Logger32 records each change at once.
    With no copy yet, the newest full ADIF export stands in for it.
    """
    # Database field number -> ADIF name
    DB_FIELDS = {4: "BAND", 5: "CALL", 12: "DXCC", 14: "GRIDSQUARE", 19: "MODE",
                 28: "QSL_RCVD", 61: "LOTW_QSL_RCVD"}
    KEEP = list(DB_FIELDS.values()) + ["QSO_DATE", "TIME_ON"]
    DB_RETRY_SEC = 30

    def __init__(self, folder):
        if not os.path.isdir(folder):
            raise LogError(f"Logger32 folder not found: {folder}\n"
                           "Choose the logger you use, and where its log is.")
        self.folder = folder
        self.db = os.path.join(folder, LOGBOOK + ".isd")
        self.audit = os.path.join(folder, "ADIF audit trail.txt")
        self.base = self.stamp = self.db_stamp = None
        self.next_try = 0
        self._load_copy()
        self._read_db()
        if self.base is None:
            self._load_export()
        self.refresh()

    # -- the database
    def _read_db(self):
        """Read the database if it changed and isn't locked. True if it was read."""
        if time.monotonic() < self.next_try:
            return False
        self.next_try = time.monotonic() + self.DB_RETRY_SEC
        try:
            st = os.stat(self.db)
            stamp = [st.st_mtime_ns, st.st_size]
            if stamp == self.db_stamp:
                return False
            mark = self._audit_mark()       # before the read, so nothing is missed
            with open(self.db, "rb") as f:
                data = f.read()
            st = os.stat(self.db)
            if [st.st_mtime_ns, st.st_size] != stamp:
                return False                # changed while being read
        except OSError:
            return False                    # Logger32 has it open
        try:
            base = self._decode(data)
        except (ValueError, KeyError, struct.error) as e:
            print(f"Note: couldn't decode {os.path.basename(self.db)} ({e}).")
            self.db_stamp = stamp           # don't retry until it changes
            return False
        self.base, self.db_stamp, self.mark = base, stamp, mark
        self.source = "Logger32 database"
        self._save_copy()
        return True

    @classmethod
    def _decode(cls, data):
        """Records are a date serial, then numbered fields: id, '$', length, text."""
        qsos = {}
        for m in re.finditer(rb"\xfe(\d+(?:\.\d+)?)\x01\x00\$", data):
            pos, last, f = m.end() - 3, 0, {}
            while pos + 5 <= len(data):
                num, mark, size = struct.unpack_from("<HBH", data, pos)
                if num != last + 1 or mark != 0x24:
                    break
                if num in cls.DB_FIELDS:
                    f[cls.DB_FIELDS[num]] = \
                        data[pos + 5:pos + 5 + size].decode("latin-1").strip()
                pos, last = pos + 5 + size, num
            if len(f) != len(cls.DB_FIELDS):
                raise ValueError("incomplete record")
            when = dt.datetime(1899, 12, 30) + \
                dt.timedelta(seconds=round(float(m[1]) * 86400))
            f["QSO_DATE"], f["TIME_ON"] = when.strftime("%Y%m%d"), when.strftime("%H%M%S")
            if not f["CALL"] or not f["BAND"] or not (f["DXCC"] or "0").isdigit():
                raise ValueError("unexpected layout")
            qsos[cls._key(f)] = f
        if not qsos:
            raise ValueError("no QSOs found")
        return qsos

    # -- the saved copy
    def _load_copy(self):
        try:
            with open(COPY, encoding="utf-8") as f:
                c = json.load(f)
            if c["db"] != os.path.normcase(os.path.abspath(self.db)):
                return                      # belongs to another logbook
            rows = [dict(zip(self.KEEP, q)) for q in c["qsos"]]
            self.base = {self._key(r): r for r in rows}
            self.db_stamp, self.mark = c["stamp"], c["audit"]
            self.source = "saved copy of the Logger32 database"
        except (OSError, ValueError, KeyError, TypeError):
            self.base = None

    def _save_copy(self):
        c = {"db": os.path.normcase(os.path.abspath(self.db)), "stamp": self.db_stamp,
             "audit": self.mark,
             "qsos": [[r[k] for k in self.KEEP] for r in self.base.values()]}
        try:
            with open(COPY + ".tmp", "w", encoding="utf-8") as f:
                json.dump(c, f, separators=(",", ":"))
            os.replace(COPY + ".tmp", COPY)
        except OSError as e:
            print("Note: couldn't save a copy of the log:", e)

    # -- the ADIF export, only until the database has been read once
    def _load_export(self):
        head, tail = os.path.split(os.path.join(self.folder, *EXPORTS.split("\\")))
        rx = re.compile(re.escape(tail).replace(r"\*", ".*"), re.I)
        files = [os.path.join(head, f) for f in os.listdir(head) if rx.fullmatch(f)] \
            if os.path.isdir(head) else []
        if not files:
            raise LogError(f"Can't read {self.db}.\nIf Logger32 is open, close it, run this "
                     "script once, then reopen Logger32.")
        export = max(files, key=os.path.getmtime)
        with open(export, encoding="latin-1") as f:
            text = f.read()
        self.base, top = {}, 0
        for rec in re.split(r"<EOR>", re.split(r"<EOH>", text, maxsplit=1, flags=re.I)[-1],
                            flags=re.I):
            r = self._parse(rec)
            if r:
                self.base[self._key(r)] = r
                top = max(top, int(r.get("APP_LOGGER32_QSO_NUMBER") or 0))
        # The audit trail counts from just after the export's last logged QSO.
        pos = start = 0
        try:
            with open(self.audit, "rb") as f:
                for line in f:
                    pos += len(line)
                    if b"APP_QSO_LOGGED" in line:
                        m = re.search(rb"APP_LOGGER32_QSO_NUMBER:\d+>(\d+)", line)
                        if m and int(m[1]) <= top:
                            start = pos
        except OSError:
            pass
        self.mark = self._audit_mark(start)
        self.source = os.path.basename(export)

    # -- the audit trail
    def _audit_mark(self, pos=None):
        """[position, preceding text], so a cleared audit trail is noticed."""
        try:
            with open(self.audit, "rb") as f:
                pos = f.seek(0, 2) if pos is None else pos
                f.seek(max(0, pos - 200))
                return [pos, f.read(min(pos, 200)).decode("latin-1")]
        except OSError:
            return [0, ""]

    def refresh(self):
        """Pick up changes to the log. True when needs were rebuilt."""
        fresh = self._read_db()
        if fresh and self.stamp:
            print(f"Log re-read from the database: {len(self.base):,} QSOs", flush=True)
        year = dt.datetime.now(dt.timezone.utc).year    # rebuild at New Year
        try:
            s = os.stat(self.audit)
            stamp = (s.st_mtime_ns, s.st_size, year)
            if stamp == self.stamp and not fresh:
                return False
            pos = self.mark[0]
            if self._audit_mark(pos) != self.mark:
                pos = 0                                 # audit trail was cleared
            with open(self.audit, "rb") as f:
                f.seek(pos)
                lines = f.read().decode("latin-1").splitlines()
        except OSError:
            if self.stamp and not fresh:
                return False                            # busy; try again next time
            stamp, lines = (0, 0, year), []
        qsos = dict(self.base)
        for r in filter(None, map(self._parse, lines)):
            k = self._key(r)
            if "APP_QSO_DELETED" in r:
                qsos.pop(k, None)
            else:
                qsos[k] = {**qsos.get(k, {}), **r}
        self.stamp = stamp
        self._index(qsos.values())
        return True


class FileLog(Log):
    """A logger that keeps its log in one file, re-read whenever that changes."""
    RETRY_SEC = 5

    def __init__(self, path, cty):
        self.path, self.cty = path, cty
        self.stamp, self.next_try, self.trouble = None, 0, ""
        if not os.path.isfile(path):
            raise LogError(f"Log file not found: {path}")
        self.source = f"{self.label} ({os.path.basename(path)})"
        self.refresh()
        if self.stamp is None:
            raise LogError(f"Couldn't read {path}.\n{self.trouble}")

    def _stamp(self):
        stamp = [dt.datetime.now(dt.timezone.utc).year]
        for p in (self.path, self.path + "-wal"):       # -wal: SQLite's pending changes
            try:
                st = os.stat(p)
                stamp += [st.st_mtime_ns, st.st_size]
            except FileNotFoundError:
                pass
        return stamp

    def refresh(self):
        try:
            stamp = self._stamp()
            if stamp == self.stamp or time.monotonic() < self.next_try:
                return False
            self.next_try = time.monotonic() + self.RETRY_SEC
            qsos = self.read()
            if not qsos and self.stamp:
                return False                # emptied, or caught mid-save
        except (OSError, sqlite3.Error, subprocess.SubprocessError) as e:
            self.trouble = str(e)           # busy; try again shortly
            return False
        for r in qsos:
            r["CALL"] = r["CALL"].strip().upper()
            r["BAND"] = re.sub(r"\s", "", r["BAND"]).lower()
            if re.fullmatch(r"\d+", r["BAND"]):
                r["BAND"] += "m"            # N3FJP writes 20, not 20m
            # Fill in a blank country, but leave a recorded 0 (no valid entity) alone.
            dxcc = str("" if r.get("DXCC") is None else r["DXCC"]).strip()
            r["DXCC"] = dxcc if dxcc.isdigit() else self.cty.find(r["CALL"]) or 0
        self.stamp = stamp
        self._index([r for r in qsos if r["CALL"] and r["BAND"]])
        return True


class Log4OM(FileLog):
    """Log4OM 2's SQLite logbook. Safe to read while Log4OM is running."""
    label = "Log4OM"

    def read(self):
        uri = pathlib.Path(self.path).resolve().as_uri() + "?mode=ro"
        try:
            return self._query(uri)
        except sqlite3.OperationalError:
            if os.path.exists(self.path + "-wal"):
                raise
            return self._query(uri + "&immutable=1")
        except sqlite3.DatabaseError as e:
            raise LogError(f"{self.path} isn't a Log4OM 2 SQLite logbook ({e}).")

    @staticmethod
    def _query(uri):
        db = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            have = {r[1].lower() for r in db.execute("PRAGMA table_info(log)")}
            want = ["callsign", "band", "mode", "qsodate", "dxcc", "gridsquare",
                    "qsoconfirmations"]
            missing = [w for w in want if w not in have]
            if missing:
                raise LogError("This isn't a Log4OM 2 logbook I recognize (missing: "
                               + ", ".join(missing) + ").")
            rows = db.execute(f"SELECT {', '.join(want)} FROM log").fetchall()
        finally:
            db.close()
        out = []
        for call, band, mode, date, dxcc, grid, conf in rows:
            r = {"CALL": call or "", "BAND": band or "", "MODE": mode or "",
                 "DXCC": dxcc, "GRIDSQUARE": grid or "",
                 "QSO_DATE": re.sub(r"\D", "", str(date))[:8]}
            r.update(Log4OM._confirmed(conf))
            out.append(r)
        return out

    @staticmethod
    def _confirmed(text):
        """[{"CT": "LOTW", "R": "Yes", ...}, ...]; only cards and LoTW count for DXCC."""
        out = {}
        try:
            for c in json.loads(text or "[]"):
                c = {k.upper(): str(v) for k, v in c.items()}
                field = {"LOTW": "LOTW_QSL_RCVD", "QSL": "QSL_RCVD"}.get(
                    c.get("CT", "").upper())
                if field and c.get("R", "")[:1].upper() in ("Y", "V"):  # Yes, Validated
                    out[field] = "Y"
        except (ValueError, AttributeError, TypeError):
            pass
        return out


class N3FJP(FileLog):
    """N3FJP's Access database (LogData.mdb), read with the Access engine that is
    part of Windows. That engine is 32-bit, hence the 32-bit PowerShell. It works
    on a temporary copy so that the live log is never opened by it."""
    label = "N3FJP"
    FIELDS = ["fldCall", "fldBand", "fldMode", "fldDateStr", "fldCountryDXCC",
              "fldGridR", "fldQSLR", "fldQSLConfByR"]
    SCRIPT = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
$c=$null;$why=''
foreach($p in 'Microsoft.Jet.OLEDB.4.0','Microsoft.ACE.OLEDB.16.0','Microsoft.ACE.OLEDB.12.0'){
  try{
    $b=New-Object System.Data.OleDb.OleDbConnectionStringBuilder
    $b['Provider']=$p;$b['Data Source']=$env:LRDIGIMON_MDB
    $c=New-Object System.Data.OleDb.OleDbConnection($b.ConnectionString)
    $c.Open();break
  }catch{$why+=$p+': '+$_.Exception.Message+' ';$c=$null}
}
if($c -eq $null){[Console]::Error.WriteLine($why);exit 2}
$q=$c.CreateCommand();$q.CommandText='SELECT * FROM tblContacts'
$r=$q.ExecuteReader()
$n=@{};for($i=0;$i -lt $r.FieldCount;$i++){$n[$r.GetName($i).ToLower()]=$i}
$w=@($env:LRDIGIMON_FIELDS.Split(','))
$m=@($w|Where-Object{-not $n.ContainsKey($_.ToLower())})
if($m.Count){[Console]::Error.WriteLine('missing fields: '+($m -join ', '));exit 3}
$o=@($w|ForEach-Object{$n[$_.ToLower()]})
$t=[string][char]9
while($r.Read()){
  $v=foreach($i in $o){([string]$r.GetValue($i)) -replace '\s+',' '}
  [Console]::Out.WriteLine($v -join $t)
}
$c.Close()
"""

    def read(self):
        root = os.environ.get("SystemRoot", r"C:\Windows")
        shell = os.path.join(root, "SysWOW64", "WindowsPowerShell", "v1.0",
                             "powershell.exe")
        if not os.path.isfile(shell):
            shell = "powershell"
        with tempfile.TemporaryDirectory(prefix="lrdigimon_") as tmp:
            copy = os.path.join(tmp, "log.mdb")
            shutil.copyfile(self.path, copy)
            env = dict(os.environ, LRDIGIMON_MDB=copy,
                       LRDIGIMON_FIELDS=",".join(self.FIELDS))
            done = subprocess.run(
                [shell, "-NoProfile", "-NonInteractive", "-Command", self.SCRIPT],
                env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if done.returncode:
            raise subprocess.SubprocessError(
                done.stderr.decode("utf-8", "replace").strip()[:500]
                or f"PowerShell stopped with code {done.returncode}")
        out = []
        for line in done.stdout.decode("utf-8", "replace").splitlines():
            v = line.split("\t")
            if len(v) != len(self.FIELDS):
                continue
            call, band, mode, date, dxcc, grid, rcvd, by = v
            r = {"CALL": call, "BAND": band, "MODE": mode, "DXCC": dxcc,
                 "GRIDSQUARE": grid, "QSO_DATE": re.sub(r"\D", "", date)[:8]}
            # Confirmed by: C card, L LoTW. E, Q and B don't count for DXCC. N3FJP often
            # leaves "QSL received" at N for a LoTW confirmation, so go by the letters.
            by = by.strip().upper()
            if "L" in by:
                r["LOTW_QSL_RCVD"] = "Y"
            if "C" in by or (not by and rcvd.strip().upper() == "Y"):
                r["QSL_RCVD"] = "Y"
            out.append(r)
        return out


class AdifLog(FileLog):
    """Any ADIF file: an export, or one that a program keeps up to date."""
    label = "ADIF"

    def read(self):
        with open(self.path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        if re.search(r"<EOH>", text, re.I):
            text = re.split(r"<EOH>", text, maxsplit=1, flags=re.I)[1]
        out = []
        for rec in re.split(r"<EOR>", text, flags=re.I):
            r = {k.upper(): v.strip() for k, v in FIELD.findall(rec)}
            if "BAND" not in r and r.get("FREQ"):
                try:
                    r["BAND"] = band_of(float(r["FREQ"])) or ""
                except ValueError:
                    pass
            if r.get("CALL") and r.get("BAND"):
                r.setdefault("QSO_DATE", "")
                out.append(r)
        if text.strip() and not out:
            raise LogError(f"No QSOs found in {self.path}. Is it an ADIF file?")
        return out


def find_n3fjp():
    """The usual LogData.mdb locations; the most recently used one, or ''."""
    home, found = os.path.expanduser("~"), []
    for docs in {os.path.join(home, "Documents"),
                 os.path.join(os.environ.get("OneDrive") or home, "Documents")}:
        found += glob.glob(os.path.join(glob.escape(docs), "Affirmatech", "N3FJP Software",
                                        "*", "LogData.mdb"))
    return max(found, key=os.path.getmtime, default="")


def open_log(kind, path, cty):
    if kind == "Logger32":
        return Logger32Log(path)
    if kind == "N3FJP" and not path:
        path = find_n3fjp()
    if not path:
        raise LogError(f"Choose your {kind} log file first.")
    return {"Log4OM": Log4OM, "N3FJP": N3FJP, "ADIF": AdifLog}[kind](path, cty)


# ------------------------------------------------------------------- decodes
JTDX_LINE = re.compile(r"^(\d{8}_\d{6})\s+(-?\d+)\s+(-?[\d.]+)\s+(\d+)\s+[~:]\s+(.+)$")
JTDX_FREQ = re.compile(r"^\d{8}_\d{6}(?:\.\d+\(\d+\))?\s+(?:(?:Ret|T)ransmitting\s+)?"
                       r"([\d.]+) MHz")
WSJT_LINE = re.compile(r"^(\d{6}_\d{6})\s+([\d.]+)\s+Rx\s+\S+\s+(-?\d+)\s+(-?[\d.]+)"
                       r"\s+(\d+)\s+(.+)$")


def sender(msg):
    """(callsign, is_cq, grid) of the station transmitting this message."""
    words = re.split(r"\s{2,}", msg.strip())[0].rstrip("*^?").split()
    if len(words) < 2:
        return None, False, None
    cq = words[0] == "CQ"
    if len(words) >= 4 and words[1] == "RR73;":         # Fox: A RR73; B <FOX> -08
        call = words[3]
    elif cq and len(words) > 2 and not CALL.match(words[1].strip("<>")):
        call = words[2]                                 # CQ DX K1ABC FN42
    else:
        call = words[1]
    call = call.strip("<>")
    grid = words[-1] if GRID.match(words[-1]) else None
    return (call if CALL.match(call) else None), cq, grid


class Tail:
    """Follows the newest *ALL.TXT in one decoder's folder, across month changes."""

    def __init__(self, folder, back=0):
        self.folder, self.path, self.band = folder, None, None
        self.pos, self.rest = 0, b""
        path = self._newest()
        if path:
            self.path = path
            self.pos = max(0, os.path.getsize(path) - back)
            self.band = self._band_before(path, self.pos)

    def _newest(self):
        files = glob.glob(os.path.join(glob.escape(self.folder), "*ALL.TXT"))
        return max(files, key=lambda p: os.stat(p).st_mtime, default=None)

    @staticmethod
    def _band_before(path, end):
        """JTDX writes the frequency only when it changes, so look back for it."""
        step, carry = 4 << 20, b""
        with open(path, "rb") as f:
            while end > 0:
                start = max(0, end - step)
                f.seek(start)
                chunk = f.read(end - start) + carry
                for line in reversed(chunk.splitlines()):
                    m = JTDX_FREQ.match(line.decode("latin-1"))
                    if m:
                        return band_of(float(m[1]))
                carry, end = chunk[:200], start
        return None

    def read(self):
        """Yield (time, band, snr, dt, offset, message) for each new decode."""
        path = self._newest()
        if not path:
            return
        if path != self.path:
            self.path, self.pos, self.rest = path, 0, b""
        with open(path, "rb") as f:
            if f.seek(0, 2) < self.pos:                 # file was erased
                self.pos, self.rest = 0, b""
            f.seek(self.pos)
            data = f.read()
            self.pos = f.tell()
        lines = (self.rest + data).split(b"\n")
        self.rest = lines.pop()
        for raw in lines:
            line = raw.decode("latin-1").rstrip()
            m = JTDX_LINE.match(line)
            if m:
                when = dt.datetime.strptime(m[1], "%Y%m%d_%H%M%S")
                yield when, self.band, int(m[2]), m[3], int(m[4]), m[5]
                continue
            m = WSJT_LINE.match(line)
            if m:
                when = dt.datetime.strptime(m[1], "%y%m%d_%H%M%S")
                self.band = band_of(float(m[2]))
                yield when, self.band, int(m[3]), m[4], int(m[5]), m[6]
                continue
            m = JTDX_FREQ.match(line)
            if m:
                self.band = band_of(float(m[1]))


# -------------------------------------------------------------------- alerts
class Voice:
    """Windows' built-in speech, kept running so alerts don't lag."""
    SCRIPT = ("Add-Type -AssemblyName System.Speech;"
              "$ErrorActionPreference='Stop';$v=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
              # an unknown or removed voice falls back to the Windows default
              "if($env:LRDIGIMON_VOICE){try{$v.SelectVoice($env:LRDIGIMON_VOICE)}catch{}};"
              "while($null -ne ($t=[Console]::In.ReadLine())){$v.Speak($t)}")

    LIST = ("$ErrorActionPreference='Stop';Add-Type -AssemblyName System.Speech;"
            "[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false);"
            "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices()"
            "|Where-Object{$_.Enabled}|ForEach-Object{$_.VoiceInfo.Name}")

    @classmethod
    def names(cls):
        """The voices installed in Windows. Takes a second or so."""
        try:
            done = subprocess.run(
                ["powershell", "-NoProfile", "-Command", cls.LIST],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            return []
        text = done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""
        return [n.strip() for n in text.splitlines() if n.strip()]

    def __init__(self, name=""):
        self.p = None
        if os.name == "nt":
            try:
                self.p = subprocess.Popen(
                    ["powershell", "-NoProfile", "-Command", self.SCRIPT],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                    env=dict(os.environ, LRDIGIMON_VOICE=name),
                    creationflags=subprocess.CREATE_NO_WINDOW)
            except OSError:
                pass

    def say(self, text):
        """Speak without waiting. False if speech isn't running."""
        try:
            self.p.stdin.write(text + "\n")
            self.p.stdin.flush()
            return True
        except (AttributeError, OSError, ValueError):
            return False

    def stop(self):
        """Go quiet at once."""
        if self.p:
            self.p.kill()
            self.p = None


def beep():
    if os.name == "nt":
        import winsound
        try:
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except RuntimeError:
            pass


COLOR = {"ENTITY": "\033[97;41m", "DIGITAL": "\033[97;41m", "BAND": "\033[92m",
         "YEAR": "\033[96m", "GRID": "\033[95m", "CONFIRM": "\033[93m",
         "DIGBAND": "\033[37m"}


class Watcher:
    """Turns decodes into results. Knows nothing about how they are shown."""

    def __init__(self, log, countries):
        self.log, self.cty = log, countries
        self.heard, self.alerted, self.grids, self.entity = {}, {}, {}, {}
        self.alerts = self.decodes = 0

    def needs(self, call, band):
        if not call or not band or band in IGNORE_BANDS:
            return {}
        if call not in self.entity:
            self.entity[call] = self.cty.find(call)
        ent = self.entity[call]
        found = self.log.needs(call, ent if ent in self.cty.current else None,
                               band, self.grids.get(call))
        return {k: found[k] for k in ORDER if k in found}   # most important first

    def decode(self, when, band, snr, dt_, offset, msg):
        """A dict describing the decode. "sure" means heard often enough to trust;
        "alert" means announce it now."""
        self.decodes += 1
        call, cq, grid = sender(msg)
        if call and grid:
            self.grids[call] = grid
        needs = self.needs(call, band)
        ent = self.entity.get(call)
        out = dict(when=when, band=band, snr=snr, dt=dt_, offset=offset, msg=msg,
                   call=call, cq=cq, grid=self.grids.get(call), ent=ent, needs=needs,
                   country=self.cty.name.get(ent, ""), sure=False, alert=False,
                   worked=(call, band) in self.log.calls)
        if not call or not band:
            return out
        key = call, band
        times = self.heard.setdefault(key, [])
        if not times or times[-1] != when:
            times.append(when)
        del times[:-MIN_DECODES]
        out["sure"] = (len(times) >= MIN_DECODES and
                       when - times[0] <= dt.timedelta(minutes=WITHIN_MIN))
        last = self.alerted.get(key)
        if needs and out["sure"] and not (last and when - last < dt.timedelta(minutes=REPEAT_MIN)):
            self.alerted[key] = when
            self.alerts += 1
            out["alert"] = True
        return out


# ------------------------------------------- coloring calls in WSJT-X and friends
class Painter:
    """Colors callsigns in WSJT-X's Band Activity with its HighlightCallsign message.

    The message goes straight to the port the program itself opened, which Windows
    can tell us. So nothing has to be shared or changed on the usual port 2237, where
    a logger may already be listening. The program must have "Accept UDP requests"
    on. Versions of JTDX without this feature ignore the message.
    """
    PROGRAMS = ("wsjtx", "jtdx", "ws.")         # how the .exe names begin
    MAGIC, SCHEMA, HIGHLIGHT = 0xadbccbda, 2, 13
    LOOK_SEC = 5

    def __init__(self, colors):
        self.colors = colors                    # {category: "#rrggbb"}
        self.sent, self.ports, self.next_look = {}, set(), 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    @staticmethod
    def _text(s):
        data = s.encode("utf-8")
        return struct.pack(">I", len(data)) + data

    @staticmethod
    def _color(rgb):
        """A Qt QColor; None is the invalid color, which removes highlighting."""
        if not rgb:
            return struct.pack(">b5H", 0, 0xffff, 0, 0, 0, 0)
        r, g, b = (int(rgb[i:i + 2], 16) * 0x101 for i in (1, 3, 5))
        return struct.pack(">b5H", 1, 0xffff, r, g, b, 0)

    @classmethod
    def message(cls, call, back):
        return (struct.pack(">III", cls.MAGIC, cls.SCHEMA, cls.HIGHLIGHT)
                + cls._text("LRDigiMon") + cls._text(call) + cls._color(back)
                + cls._color("#000000" if back else None) + b"\0")

    def _send(self, call, back):
        for address in self.ports:
            try:
                self.sock.sendto(self.message(call, back), address)
            except OSError:
                pass                            # it has just closed

    def show(self, needed):
        """Make exactly these calls colored: {call: category}."""
        if time.monotonic() >= self.next_look:
            self.next_look = time.monotonic() + self.LOOK_SEC
            ports = udp_ports(self.PROGRAMS)
            if ports - self.ports:
                self.sent = {}                  # it was (re)started: send them all
            self.ports = ports
        if not self.ports:
            return
        for call in [c for c in self.sent if c not in needed]:
            self._send(call, None)
            del self.sent[call]
        for call, kind in needed.items():
            if self.sent.get(call) != kind:
                self._send(call, self.colors[kind])
                self.sent[call] = kind


def udp_ports(programs):
    """{(address, port)} of the UDP sockets held by programs whose .exe name begins
    with one of these."""
    if os.name != "nt":
        return set()
    from ctypes import wintypes
    table = ctypes.windll.iphlpapi.GetExtendedUdpTable
    table.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                      wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    size, buf = wintypes.DWORD(0), None
    for _ in range(5):                          # the table can grow between calls
        code = table(buf, ctypes.byref(size), False, socket.AF_INET, 1, 0)
        if code != 122:                         # 122: buffer too small
            break
        buf = ctypes.create_string_buffer(size.value)
    if code or buf is None:
        return set()
    names, found = {}, set()
    for i in range(struct.unpack_from("<I", buf.raw)[0]):
        ip, port, pid = struct.unpack_from("<4sII", buf.raw, 4 + 12 * i)
        if pid not in names:
            names[pid] = _exe_name(pid)
        if names[pid].startswith(tuple(programs)):
            address = socket.inet_ntoa(ip)
            found.add(("127.0.0.1" if address == "0.0.0.0" else address,
                       socket.ntohs(port & 0xffff)))
    return found


def _exe_name(pid):
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    handle = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(size.value)
        if not k.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return ""
        return os.path.basename(path.value).lower()
    finally:
        k.CloseHandle(handle)


def spoken(r, say_call=False):
    call = " ".join(r["call"].replace("/", "~")).replace("~", "stroke")
    return ", ".join([r["country"] or "Unknown"] + ([call] if say_call else [])
                     + list(r["needs"].values()))


def show(r):
    print(f"{COLOR[next(iter(r['needs']))]}{r['when']:%m-%d %H:%M}z  {r['band']:>4}  "
          f"{r['call']:<11} {r['snr']:+03d} dB  {r['offset']:>4} Hz  "
          f"{'CQ' if r['cq'] else '  '}  {r['country'] or 'Unknown'}: "
          f"{', '.join(r['needs'].values())}\033[0m", flush=True)


def summary(log, cty):
    cur = cty.current
    for tag, label in (("ent", "Mixed"), ("dig", "Digital")):
        w = {e for e in cur if (tag, e) in log.worked}
        c = {e for e in cur if (tag, e) in log.confirmed}
        print(f"\n{label}: {len(w)} worked, {len(c)} confirmed of {len(cur)}")
        print("  Not worked: " + ", ".join(sorted(cty.name[e] for e in cur - w)))
        print("  Unconfirmed: " + (", ".join(sorted(cty.name[e] for e in w - c)) or "none"))
    print("\nBand   worked  confirmed")
    for *_, b in PLAN:
        if b != "60m":
            print(f"{b:>5}  {sum(('band', e, b) in log.worked for e in cur):>6}"
                  f"  {sum(('band', e, b) in log.confirmed for e in cur):>9}")


def main():
    ap = argparse.ArgumentParser(description="Alerts for needed FT8/FT4 stations")
    ap.add_argument("--summary", action="store_true", help="show needs and exit")
    ap.add_argument("--replay", type=float, metavar="MB", help="test on recent decodes")
    ap.add_argument("--mute", action="store_true", help="no voice or beep")
    ap.add_argument("--test", action="store_true", help="play a sample alert and exit")
    ap.add_argument("--logger", choices=LOGGERS, default=LOGGER)
    ap.add_argument("--log", help="log file, or the folder for Logger32")
    ap.add_argument("--decoder", action="append", help="JTDX or WSJT-X data folder")
    a = ap.parse_args()
    if os.name == "nt":
        os.system("")                                   # turn on console colors

    if a.test:
        print(f"{COLOR['BAND']}TEST  40m  EK/RX3DPK  Armenia: new on 40m\033[0m")
        voice = Voice()
        beep()
        if not voice.say("Test alert. Armenia, new on 40m"):
            sys.exit("Speech didn't start. PowerShell may be missing or blocked.")
        voice.p.stdin.close()               # lets it finish speaking, then quit
        code = voice.p.wait()
        print("Speech finished." if code == 0 else f"Speech failed (code {code}).")
        return

    print("Reading log...")
    path = a.log or (LOG_PATH if a.logger == LOGGER else "")
    cty = load_countries(path if a.logger == "Logger32" else LOGGER32)
    log = open_log(a.logger, path, cty)
    print(f"{log.count:,} QSOs from {log.source}")
    if a.summary:
        return summary(log, cty)

    back = int((a.replay or 0) * (1 << 20))
    tails = [Tail(d, back) for d in dict.fromkeys(a.decoder or decoders().values()) if os.path.isdir(d)]
    if not tails:
        sys.exit("No JTDX or WSJT-X data folder found. Use --decoder to point to it.")
    watch = Watcher(log, cty)
    if a.replay:
        for t in tails:
            for d in t.read():
                r = watch.decode(*d)
                if r["alert"]:
                    show(r)
        print(f"{watch.decodes:,} decodes, {watch.alerts} alerts")
        return
    for t in tails:
        print("Watching", t.path or t.folder, f"({t.band})" if t.band else "")
    print("Ctrl+C to stop\n")
    voice = None if a.mute else Voice()
    while True:
        try:
            log.refresh()
            for t in tails:
                for d in t.read():
                    r = watch.decode(*d)
                    if r["alert"]:
                        show(r)
                        if voice:
                            beep()
                            voice.say(spoken(r))
        except OSError as e:
            print("Will retry:", e)
        time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except LogError as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        print("\nStopped")
