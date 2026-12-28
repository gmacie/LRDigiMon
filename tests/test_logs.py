"""Each logger's format gives the same answers. Run: python -m unittest discover -s tests"""
import json, os, socket, sqlite3, struct, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import lrdigimon_engine as engine


class FakeCountries:
    """Enough of a country file for these QSOs."""
    current = {1, 14, 222, 291}

    def find(self, call):
        return {"OY": 222, "EK": 14, "K1": 291}.get(call[:2])


# call, band, mode, date, dxcc, grid, LoTW, card
QSOS = [("OY1CT", "20m", "FT8", "20240102", "222", "IP62", True, False),
        ("EK1KE", "40m", "FT8", "20240103", "14", "LN20", False, False),
        ("EK1KE", "20m", "CW", "20240104", "14", "LN20", False, True),
        ("K1ABC", "6m", "FT8", "20240105", "", "FN42", False, False)]


class Logs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def path(self, name):
        return os.path.join(self.dir.name, name)

    def check(self, log):
        self.assertEqual(log.count, 4)

        def needs(call, ent, band, grid=None):
            return {k for k in log.needs(call, ent, band, grid) if k != "YEAR"}
        self.assertEqual(needs("OY9JD", 222, "20m"), set())
        self.assertEqual(needs("OY9JD", 222, "160m"), {"BAND"})
        self.assertEqual(needs("EK/RX3DPK", 14, "40m"), {"DIGITAL", "CONFIRM"})
        self.assertEqual(needs("EK1KE", 14, "40m"), {"DIGITAL"})    # already worked
        self.assertEqual(needs("VE1XX", 1, "20m"), {"ENTITY", "BAND"})
        self.assertIn("ENTITY", needs("K9XYZ", 291, "6m"))          # country looked up
        self.assertNotIn("BAND", needs("K9XYZ", 291, "6m"))
        self.assertNotIn("GRID", needs("K9XYZ", 291, "6m", "FN42"))
        self.assertIn("GRID", needs("K9XYZ", 291, "6m", "DL44"))

    def test_adif(self):
        def field(k, v):
            return f"<{k}:{len(v)}>{v} "
        with open(self.path("log.adi"), "w") as f:
            f.write("test <EOH>\n")
            for call, band, mode, date, dxcc, grid, lotw, card in QSOS:
                f.write(field("CALL", call) + field("BAND", band) + field("MODE", mode)
                        + field("QSO_DATE", date) + (field("DXCC", dxcc) if dxcc else "")
                        + field("GRIDSQUARE", grid)
                        + field("LOTW_QSL_RCVD", "NY"[lotw])
                        + field("QSL_RCVD", "NY"[card]) + "<EOR>\n")
        self.check(engine.open_log("ADIF", self.path("log.adi"), FakeCountries()))

    def test_log4om(self):
        db = sqlite3.connect(self.path("log.SQLite"))
        db.execute("CREATE TABLE Log (Callsign, Band, Mode, QsoDate, DXCC, Gridsquare,"
                   " QsoConfirmations)")
        for call, band, mode, date, dxcc, grid, lotw, card in QSOS:
            conf = [{"CT": "EQSL", "S": "No", "R": "Yes"},
                    {"CT": "LOTW", "S": "Yes", "R": "Yes" if lotw else "No"},
                    {"CT": "QSL", "S": "No", "R": "Yes" if card else "Requested"}]
            db.execute("INSERT INTO Log VALUES (?,?,?,?,?,?,?)", (
                call, band, mode, f"{date[:4]}-{date[4:6]}-{date[6:]} 12:00:00Z",
                int(dxcc) if dxcc else None, grid, json.dumps(conf)))
        db.commit()
        db.close()
        self.check(engine.open_log("Log4OM", self.path("log.SQLite"), FakeCountries()))

    @unittest.skipUnless(os.name == "nt", "needs the Windows Access engine")
    def test_n3fjp(self):
        """A real Access file, made and read with the engine built into Windows."""
        lines = ["$ErrorActionPreference='Stop'",
                 "$s='Provider=Microsoft.Jet.OLEDB.4.0;Data Source='+$env:TEST_MDB",
                 "$cat=New-Object -ComObject ADOX.Catalog",
                 "$null=$cat.Create($s)", "$cat.ActiveConnection.Close()",
                 "$c=New-Object System.Data.OleDb.OleDbConnection($s)", "$c.Open()",
                 "$q=$c.CreateCommand()",
                 "$q.CommandText='CREATE TABLE tblContacts (fldPrimaryKey COUNTER, "
                 + ", ".join(f + " TEXT(50)" for f in engine.N3FJP.FIELDS) + ")'",
                 "$null=$q.ExecuteNonQuery()"]
        for call, band, mode, date, dxcc, grid, lotw, card in QSOS:
            row = (call, band.rstrip("m"), mode, f"{date[:4]}/{date[4:6]}/{date[6:]}",
                   dxcc, grid, "NY"[lotw or card], "L" * lotw + "C" * card)
            values = ", ".join("NULL" if v == "" else f"''{v}''" for v in row)
            lines += [f"$q.CommandText='INSERT INTO tblContacts "
                      f"({', '.join(engine.N3FJP.FIELDS)}) VALUES ({values})'",
                      "$null=$q.ExecuteNonQuery()"]
        lines.append("$c.Close()")
        shell = os.path.join(os.environ["SystemRoot"], "SysWOW64", "WindowsPowerShell",
                             "v1.0", "powershell.exe")
        mdb = self.path("LogData.mdb")
        done = subprocess.run([shell, "-NoProfile", "-Command", "\n".join(lines)],
                              env=dict(os.environ, TEST_MDB=mdb),
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.check(engine.open_log("N3FJP", mdb, FakeCountries()))


class Decodes(unittest.TestCase):
    def test_sender(self):
        for msg, want in {"CQ DX EK1KE LN20": "EK1KE", "CQ OY9JD IP62": "OY9JD",
                          "N4LR EK/RX3DPK -10": "EK/RX3DPK", "CQ TN8GD JI75   ^": "TN8GD",
                          "K1ABC RR73; W9XYZ <3Y0J> -08": "3Y0J"}.items():
            self.assertEqual(engine.sender(msg)[0], want, msg)

    def test_files(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "202612_ALL.TXT"), "w") as f:
                f.write("20261226_180000  1.84 MHz  FT8\n"
                        "20261226_181500 -10  0.1  904 ~ CQ TN8GD JI75\n"
                        "261226_181600    14.074 Rx FT8    -12  0.1  904 CQ OY9JD IP62\n")
            tail = engine.Tail(d, back=1 << 20)
            self.assertEqual([(r[1], r[2], r[5]) for r in tail.read()],
                             [("160m", -10, "CQ TN8GD JI75"), ("20m", -12, "CQ OY9JD IP62")])


@unittest.skipUnless(os.name == "nt", "needs Windows speech")
class Speech(unittest.TestCase):
    def test_voices(self):
        names = engine.Voice.names()
        print("Voices:", names)
        self.assertTrue(names)


class Coloring(unittest.TestCase):
    def setUp(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.sock.close)
        self.sock.bind(("0.0.0.0", 0))
        self.sock.settimeout(2)

    def read(self):
        """Decode one message the way WSJT-X does."""
        d, pos = self.sock.recv(2048), 0

        def take(fmt):
            nonlocal pos
            v = struct.unpack_from(">" + fmt, d, pos)
            pos += struct.calcsize(">" + fmt)
            return v

        def text():
            return take(f"{take('I')[0]}s")[0].decode()
        self.assertEqual(take("III"), (0xadbccbda, 2, 13))
        out = text(), text(), take("b5H"), take("b5H"), take("?")[0]
        self.assertEqual(pos, len(d))
        return out

    def test_messages(self):
        p = engine.Painter({"BAND": "#5fd38a"})
        self.addCleanup(p.sock.close)
        p.ports, p.next_look = {("127.0.0.1", self.sock.getsockname()[1])}, float("inf")
        p.show({"EK/RX3DPK": "BAND"})
        who, call, back, front, last = self.read()
        self.assertEqual((who, call, last), ("LRDigiMon", "EK/RX3DPK", False))
        self.assertEqual(back, (1, 0xffff, 0x5f5f, 0xd3d3, 0x8a8a, 0))
        self.assertEqual(front, (1, 0xffff, 0, 0, 0, 0))
        p.show({"EK/RX3DPK": "BAND"})           # unchanged: nothing sent
        p.show({})                              # no longer needed: color removed
        who, call, back, front, last = self.read()
        self.assertEqual((call, back[0], front[0]), ("EK/RX3DPK", 0, 0))

    @unittest.skipUnless(os.name == "nt", "asks Windows")
    def test_finds_port(self):
        exe = os.path.basename(os.path.realpath(sys.executable)).lower()
        found = engine.udp_ports((exe, "python"))
        self.assertIn(("127.0.0.1", self.sock.getsockname()[1]), found)
        self.assertEqual(engine.udp_ports(("no-such-program",)), set())


if __name__ == "__main__":
    unittest.main()
