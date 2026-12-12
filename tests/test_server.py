"""Offline tests: python3 -m unittest discover -s tests -v   (no network needed)"""
import json, os, sys, threading, time, unittest, urllib.request
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["GEOCACHE_PATH"] = os.path.join(os.environ.get("TMPDIR", "/tmp"), "pc_test_geocache.json")
import server

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
def fx(n):
    with open(os.path.join(FIX, n), encoding="utf-8") as f: return f.read()


class Parsers(unittest.TestCase):
    def test_pcso(self):
        rows = server.parse_pcso(fx("pcso.html"))
        self.assertGreater(len(rows), 0)
        r = rows[0]
        self.assertRegex(r["id"], r"^[A-Z]{2}\d{2}-\d+$")
        self.assertTrue(r["type"] and r["address"] and r["ts"])
    def test_911(self):
        rows = server.parse_911(fx("county911.json"))
        self.assertGreater(len(rows), 0)
        self.assertTrue(all(r["lat"] is not None for r in rows))
        self.assertTrue(any(r["precision"] == "grid" for r in rows))
        self.assertLessEqual(max(r["ts"] for r in rows), time.time() + 180)   # never in the future
    def test_cpd(self):
        rows = server.parse_cpd(fx("cpd.json"))
        self.assertGreater(len(rows), 0)
        self.assertTrue(all(r["ts"] for r in rows))
        self.assertFalse(any(r["address"].startswith("-") for r in rows))
    def test_fhp_only_pinellas(self):
        rows = server.parse_fhp(fx("fhp.html"))
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["lat"] and r["id"].startswith("RCC") for r in rows))
        self.assertIn("(", rows[0]["address"])
    def test_layout_changes_are_errors_not_silent_zero(self):
        with self.assertRaises(ValueError): server.parse_pcso("<html>Access Denied</html>")
        with self.assertRaises(ValueError): server.parse_fhp("<html>maintenance</html>")
        with self.assertRaises(ValueError): server.parse_911('{"foo": 1}')
        with self.assertRaises(ValueError): server.parse_cpd('{"draw": null}')
        with self.assertRaises(ValueError): server.parse_911("not json at all")
    def test_empty_but_valid(self):
        self.assertEqual(server.parse_911('{"CallInfo": []}'), [])
        self.assertEqual(server.parse_cpd('{"data": []}'), [])


class TimeAndAddress(unittest.TestCase):
    def test_fhp_12h_clock_picks_most_recent_past(self):
        now = server.now_et()
        s = (now - timedelta(minutes=30)).strftime("%m/%d/%Y %I:%M:%S")
        ts = server.parse_time(s, "fhp")
        self.assertAlmostEqual(ts, now.timestamp() - 1800, delta=5)
    def test_clock_rolls_back_over_midnight(self):
        future = (server.now_et() + timedelta(minutes=30)).strftime("%H:%M:%S")
        self.assertLess(server.parse_time(future, "clock"), time.time())
    def test_bad_time(self): self.assertIsNone(server.parse_time("garbage", "us12"))
    def test_block_addresses(self):
        self.assertEqual(server.clean_addr("600 BLOCK S GULFVIEW BLVD"), "600 S GULFVIEW BLVD")
        self.assertEqual(server.clean_addr("800 BLOCK 4 ST N"), "800 4 ST N")            # street name keeps its number
        self.assertEqual(server.clean_addr("-600 BLOCK 699 PIERCE ST"), "600 PIERCE ST")  # range end dropped
        self.assertEqual(server.clean_addr("0 BLOCK CAUSEWAY BLVD"), "CAUSEWAY BLVD")
    def test_fhp_address(self):
        self.assertEqual(server._fhp_address("ROOSEVELT BLVD N x[28TH ST N]    [SAINT PETERSBURG]"), "ROOSEVELT BLVD N @ 28TH ST N (Saint Petersburg)")
        self.assertEqual(server._fhp_address("I-275 NB [MM38]  x[MM38]    [TAMPA]"), "I-275 NB [MM38] (Tampa)")


class Status(unittest.TestCase):
    def setUp(self):
        with server.lock:
            for k in server.state: server.state[k].update(ok=True, error=None, count=1, updated_ts=time.time(), updated="x")
            server.calls["cpd"] = [{"source": "cpd", "agency": "Clearwater PD", "category": "Law enforcement", "id": "1", "type": "T",
                                    "address": "X", "ts": 1, "status": "s", "lat": 27.9, "lon": -82.8, "precision": None}]
    def payload(self): return json.loads(server.build_payload())
    def test_fresh(self):
        p = self.payload(); self.assertFalse(p["sources"]["cpd"]["stale"]); self.assertEqual(len(p["calls"]), 1)
    def test_stale_then_hidden(self):
        server.state["cpd"]["updated_ts"] = time.time() - server.STALE_AFTER - 5
        p = self.payload(); self.assertTrue(p["sources"]["cpd"]["stale"]); self.assertEqual(len(p["calls"]), 1)   # last good data still shown
        server.state["cpd"]["updated_ts"] = time.time() - server.STALE_HIDE - 5
        p = self.payload(); self.assertTrue(p["sources"]["cpd"]["hidden"]); self.assertEqual(len(p["calls"]), 0)
    def test_never_fetched(self):
        server.state["cpd"]["updated_ts"] = None
        self.assertEqual(len(self.payload()["calls"]), 0)


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = server.Server(("127.0.0.1", 0), server.H)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown()
    def url(self, p): return "http://127.0.0.1:%d%s" % (self.port, p)
    def status(self, p):
        try: return urllib.request.urlopen(self.url(p)).status
        except urllib.error.HTTPError as e: return e.code
    def test_pages(self):
        self.assertEqual(self.status("/"), 200); self.assertEqual(self.status("/healthz"), 200); self.assertEqual(self.status("/api/calls"), 200)
    def test_not_exposed(self):
        for p in ("/server.py", "/../server.py", "/%2e%2e/server.py", "/geocache.json", "/static/", "/vendor/"): self.assertEqual(self.status(p), 404, p)
    def test_not_a_proxy(self):
        self.assertEqual(self.status("/api/calls?url=http://example.com"), 200)       # query is ignored
        with self.assertRaises(ValueError): server.get("http://example.com/")        # only the fixed feed hosts are reachable
    def test_headers(self):
        r = urllib.request.urlopen(self.url("/"))
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff"); self.assertIn("script-src 'self'", r.headers["Content-Security-Policy"])
    def test_rate_limit(self):
        old = server.RATE_LIMIT; server.RATE_LIMIT = 5; server._hits.clear()
        try: codes = [self.status("/healthz") for _ in range(8)]
        finally: server.RATE_LIMIT = old; server._hits.clear()
        self.assertIn(429, codes)


if __name__ == "__main__":
    unittest.main()
