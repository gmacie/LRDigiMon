"""Phone alerts by Telegram, through your own bot. Adapted from LRspots.

In Telegram, message @BotFather, send /newbot and pick a name; it gives you the
bot's token. Then open your bot and press Start (or send it anything):
find_chat_id() reads your chat ID from that. The same bot can serve LRspots too;
each message says which program it came from.
"""
import json, queue, threading, time, urllib.error, urllib.request

API = "https://api.telegram.org"
BOTFATHER = "https://t.me/BotFather"
APP = "LRDigiMon"
TIMEOUT_SEC = 20


class TelegramError(RuntimeError):
    """What went wrong, worded for the person. Never includes the token."""


def _post(url, data):
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "User-Agent": APP, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as r:
        return r.read().decode("utf-8", "replace")


def _telegram(token, method, params, post=_post):
    """One Bot API call; returns its "result"."""
    token = token.strip()
    if ":" not in token or any(c.isspace() or c == "/" for c in token):
        raise TelegramError("that doesn't look like a bot token "
                            "(it has a colon: 123456789:AAE...)")
    try:
        text = post(f"{API}/bot{token}/{method}", json.dumps(params).encode("utf-8"))
    except urllib.error.HTTPError as e:         # Telegram explains errors in JSON too
        text = e.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        raise TelegramError("couldn't reach Telegram (is the internet up?)") from None
    try:
        reply = json.loads(text)
        ok = reply.get("ok")
    except (ValueError, AttributeError):
        raise TelegramError("Telegram sent something unexpected") from None
    if ok:
        return reply.get("result")
    why = reply.get("description") or "refused"
    if reply.get("error_code") in (401, 404):
        why = "Telegram doesn't know that bot token (check you copied all of it)"
    elif "chat not found" in why.lower():
        why = "chat not found: open your bot in Telegram, press Start, then Find my chat ID"
    elif "blocked by the user" in why.lower():
        why = "you've blocked the bot in Telegram: open it and press Restart"
    raise TelegramError(why)


def send(token, chat, title, body, post=_post):
    _telegram(token, "sendMessage", {"chat_id": chat.strip(), "text": f"{title}\n{body}",
                                     "disable_web_page_preview": True}, post)


def find_chat_id(token, post=_post):
    """(chat ID, who) from the newest message to the bot."""
    for u in reversed(_telegram(token, "getUpdates", {"limit": 100}, post) or []):
        msg = u.get("message") or u.get("edited_message") or u.get("my_chat_member") or {}
        chat = msg.get("chat") or {}
        if "id" in chat:
            who = chat.get("username") or chat.get("first_name") or chat.get("title") or ""
            return str(chat["id"]), who
    raise TelegramError("no message to the bot yet: open your bot in Telegram, press "
                        "Start or send it anything, then try again")


def message(r):
    """(title, body) for a decode from lrdigimon_engine.Watcher."""
    title = f"{APP}: {r['country'] or 'Unknown'}, {', '.join(r['needs'].values())}"
    parts = [r["call"], r["band"], f"{r['snr']:+d} dB", f"{r['offset']} Hz",
             f"{r['when']:%H:%M}z"]
    return title, "  ".join(parts + (["calling CQ"] if r["cq"] else []))


class Notifier:
    """Sends in the background, one message at a time. A failure is kept in
    last_error, never raised."""

    def __init__(self, settings, clock=time.monotonic, start=True, post=_post):
        self.settings, self.clock, self.post = settings, clock, post
        self.last, self.sent, self.last_error = {}, 0, ""
        self.waiting = queue.Queue(maxsize=200)
        if start:
            threading.Thread(target=self._run, daemon=True).start()

    def on_alert(self, r):
        """Queue this alert if it's one the phone should get. True if queued."""
        cfg = self.settings()
        if not (cfg["phone_on"] and cfg["phone_token"].strip() and cfg["phone_chat"].strip()
                and set(r["needs"]) & set(cfg["phone_kinds"])):
            return False
        key, now = (r["call"], r["band"]), self.clock()
        if key in self.last and now - self.last[key] < cfg["phone_repeat"] * 60:
            return False
        try:
            self.waiting.put_nowait(message(r))
        except queue.Full:
            return False
        self.last[key] = now
        return True

    def send_next(self):
        title, body = self.waiting.get()
        cfg = self.settings()
        if not cfg["phone_on"]:                 # turned off while it was waiting
            return
        try:
            send(cfg["phone_token"], cfg["phone_chat"], title, body, self.post)
            self.sent, self.last_error = self.sent + 1, ""
        except Exception as e:
            self.last_error = str(e) if isinstance(e, TelegramError) else type(e).__name__

    def _run(self):
        while True:
            self.send_next()
            time.sleep(1)                       # Telegram's limit for one chat
