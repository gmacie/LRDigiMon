"""Phone alerts, against a stand-in Telegram server."""
import datetime as dt, http.server, json, os, sys, threading, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import lrdigimon_notify as notify

TOKEN = "123456789:AAEtest"


class FakeTelegram(http.server.BaseHTTPRequestHandler):
    got, updates = [], []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        bot, method = self.path.split("/")[1:]
        code, reply = 200, {"ok": True, "result": {}}
        if bot != "bot" + TOKEN:
            code, reply = 401, {"ok": False, "error_code": 401, "description": "Unauthorized"}
        elif method == "getUpdates":
            reply["result"] = self.updates
        elif body["chat_id"] != "42":
            code, reply = 400, {"ok": False, "error_code": 400,
                                "description": "Bad Request: chat not found"}
        else:
            self.got.append(body["text"])
        data = json.dumps(reply).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def alert(call="EK/RX3DPK", band="40m", **needs):
    return dict(call=call, band=band, snr=-12, offset=1200, cq=True, country="Armenia",
                when=dt.datetime(2026, 12, 26, 6, 41), needs=needs or {"BAND": "new on 40m"})


class Phone(unittest.TestCase):
    def setUp(self):
        FakeTelegram.got, FakeTelegram.updates = [], []
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeTelegram)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(setattr, notify, "API", notify.API)
        notify.API = f"http://127.0.0.1:{server.server_port}"
        self.cfg = {"phone_on": True, "phone_token": TOKEN, "phone_chat": "42",
                    "phone_repeat": 30, "phone_kinds": ["ENTITY", "BAND"]}
        self.now = 0.0
        self.n = notify.Notifier(lambda: self.cfg, clock=lambda: self.now, start=False)

    def test_sends(self):
        self.assertTrue(self.n.on_alert(alert()))
        self.n.send_next()
        self.assertEqual(FakeTelegram.got, [
            "LRDigiMon: Armenia, new on 40m\n"
            "EK/RX3DPK  40m  -12 dB  1200 Hz  06:41z  calling CQ"])

    def test_choices_and_repeat(self):
        self.assertFalse(self.n.on_alert(alert(YEAR="new for 2026")))
        self.assertTrue(self.n.on_alert(alert()))
        self.assertFalse(self.n.on_alert(alert()))
        self.assertTrue(self.n.on_alert(alert(band="20m")))
        self.now = 31 * 60
        self.assertTrue(self.n.on_alert(alert()))
        self.cfg["phone_on"] = False
        self.assertFalse(self.n.on_alert(alert(call="OY9JD")))
        self.n.send_next()                      # queued before it was turned off
        self.assertEqual(FakeTelegram.got, [])

    def test_find_chat(self):
        with self.assertRaisesRegex(notify.TelegramError, "press Start"):
            notify.find_chat_id(TOKEN)
        FakeTelegram.updates = [{"message": {"chat": {"id": 7, "first_name": "Old"}}},
                                {"message": {"chat": {"id": 42, "username": "n0call"}}}]
        self.assertEqual(notify.find_chat_id(TOKEN), ("42", "n0call"))

    def test_errors(self):
        for token, chat, why in ((TOKEN, "1", "press Start"), ("1:bad", "42", "doesn't know"),
                                 ("nonsense", "42", "colon")):
            with self.assertRaisesRegex(notify.TelegramError, why):
                notify.send(token, chat, "t", "b")
        notify.API = "http://127.0.0.1:1"
        with self.assertRaisesRegex(notify.TelegramError, "reach Telegram") as caught:
            notify.send(TOKEN, "42", "t", "b")
        self.assertNotIn(TOKEN, str(caught.exception))
        self.n.on_alert(alert())
        self.n.send_next()
        self.assertIn("reach Telegram", self.n.last_error)


if __name__ == "__main__":
    unittest.main()
