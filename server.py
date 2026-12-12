#!/usr/bin/env python3
"""Pinellas County active calls dashboard (unofficial, personal project).

Polls four public feeds in the background, caches the results in memory and
serves them to the web page. Visitors never trigger upstream requests, and the
server can only ever contact the four fixed feed URLs below (it is not a proxy).

Run:  python3 server.py      (then open http://localhost:8080)
Env:  PORT (default 8080), HOST, REFRESH_SECONDS (default 90, minimum 60),
      CONTACT (optional email/URL added to the User-Agent), GEOCACHE_PATH,
      STALE_HIDE_SECONDS (default 600), RATE_LIMIT_PER_MIN (default 90, 0 = off)
"""
import gzip, html, ipaddress, json, logging, os, re, threading, time, urllib.error, urllib.parse, urllib.request, zlib
from datetime import datetime, timedelta, timezone, tzinfo
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer

VERSION = "2.0"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")


def _int_env(name, default, lo=None, hi=None):
    try:
        v = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        v = default
    if lo is not None: v = max(lo, v)
    if hi is not None: v = min(hi, v)
    return v


INTERVAL = _int_env("REFRESH_SECONDS", 90, lo=60, hi=3600)          # be polite to the agencies: never faster than 60 s
STALE_AFTER = INTERVAL * 3                                           # feed flagged "stale" after 3 missed refreshes
STALE_HIDE = _int_env("STALE_HIDE_SECONDS", 600, lo=STALE_AFTER)     # ...and its calls are hidden after this many seconds
RATE_LIMIT = _int_env("RATE_LIMIT_PER_MIN", 90, lo=0)
HTTP_TIMEOUT = 15
MAX_BYTES = 6 * 1024 * 1024
CONTACT = os.environ.get("CONTACT", "").strip()
UA = "PinellasCallsDashboard/%s (unofficial personal dashboard; polls every %ss%s)" % (
    VERSION, INTERVAL, "; contact: " + CONTACT if CONTACT else "")

log = logging.getLogger("pinellas")

# ---------------------------------------------------------------- time (Eastern) helpers
class _EasternFallback(tzinfo):
    """US Eastern time without needing the tz database (used only if zoneinfo/tzdata is missing)."""
    def _dst(self, dt):
        y = dt.year
        d = datetime(y, 3, 8)
        start = d + timedelta(days=(6 - d.weekday()) % 7, hours=2)
        d = datetime(y, 11, 1)
        end = d + timedelta(days=(6 - d.weekday()) % 7, hours=2)
        return start <= dt.replace(tzinfo=None) < end
    def utcoffset(self, dt): return timedelta(hours=-4 if self._dst(dt) else -5)
    def dst(self, dt): return timedelta(hours=1 if self._dst(dt) else 0)
    def tzname(self, dt): return "EDT" if self._dst(dt) else "EST"


try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - only when tzdata isn't installed
    TZ = _EasternFallback()


def now_et(): return datetime.now(TZ)


def _loc(naive): return naive.replace(tzinfo=TZ)


def parse_time(s, kind):
    """Return epoch seconds (float) for a feed timestamp, or None. All feeds publish Eastern local time."""
    s = (s or "").strip()
    if not s: return None
    now = now_et()
    try:
        if kind == "iso":                                  # 2026-12-11T22:09:57.893
            return _loc(datetime.fromisoformat(s.split(".")[0])).timestamp()
        if kind == "us12":                                 # 12/11/2026 10:41:45 PM
            return _loc(datetime.strptime(s, "%m/%d/%Y %I:%M:%S %p")).timestamp()
        if kind == "clock":                                # 23:11:54 (time of day only)
            t = datetime.strptime(s, "%H:%M:%S").time()
            dt = datetime.combine(now.date(), t, tzinfo=TZ)
            if dt > now + timedelta(minutes=2): dt -= timedelta(days=1)   # just after midnight
            return dt.timestamp()
        if kind == "fhp":                                  # 12/11/2026 10:47:24  (12-hour clock but no AM/PM shown)
            dt = _loc(datetime.strptime(s, "%m/%d/%Y %H:%M:%S"))
            if 1 <= dt.hour <= 12:
                options = [dt, dt + timedelta(hours=12)] if dt.hour != 12 else [dt, dt - timedelta(hours=12)]
                past = [o for o in options if o <= now + timedelta(minutes=5)]
                dt = max(past) if past else min(options)
            return dt.timestamp()
    except Exception:
        return None
    return None


# ---------------------------------------------------------------- feed definitions
PCSO_PREFIX = {"SO": "Pinellas County Sheriff", "PP": "Pinellas Park PD", "TI": "Treasure Island PD"}
SOURCES = {
    "pcso": {"name": "Pinellas Sheriff Active Calls (law enforcement)", "link": "https://www.pinellassheriff.gov/activecalls",
             "url": "https://pinellassheriff.gov/ExternalSitePages/activecalls"},
    "county911": {"name": "Pinellas County 9-1-1 Fire/EMS", "link": "https://911.pinellas.gov/",
                  "url": "https://911.pinellas.gov/files/Activity.json"},
    "cpd": {"name": "Clearwater PD Active Calls (~20 min delay)", "link": "https://apps.myclearwater.com/activecalls/",
            "url": "https://apps.myclearwater.com/activecalls/api/ActiveCalls"},
    "fhp": {"name": "Florida Highway Patrol (Pinellas only)", "link": "https://trafficincidents.flhsmv.gov/SmartWebClient/CadView.aspx",
            "url": "https://trafficincidents.flhsmv.gov/SmartWebClient/CadView.aspx"},
}
ALLOWED_HOSTS = {urllib.parse.urlparse(s["url"]).hostname for s in SOURCES.values()} | {
    "geocoding.geo.census.gov", "nominatim.openstreetmap.org"}

state = {k: {"name": v["name"], "link": v["link"], "ok": False, "error": "starting up", "updated": None, "updated_ts": None,
             "last_attempt_ts": None, "count": 0, "failures": 0} for k, v in SOURCES.items()}
calls = {k: [] for k in SOURCES}
lock = threading.Lock()
STARTED = time.time()

# ---------------------------------------------------------------- HTTP client (timeouts, retries, size cap, gzip)
def get(url, tries=2):
    host = urllib.parse.urlparse(url).hostname
    if host not in ALLOWED_HOSTS: raise ValueError("host not allowed: %s" % host)
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip, deflate"})
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
                raw = r.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES: raise ValueError("response too large")
                enc = (r.headers.get("Content-Encoding") or "").lower()
                if enc == "gzip": raw = gzip.decompress(raw)
                elif enc == "deflate": raw = zlib.decompress(raw)
                return raw.decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504): break      # 403/404 etc: retrying won't help
        except Exception as e:
            last = e
        if attempt + 1 < tries: time.sleep(2 + attempt * 2)
    raise last


def text_of(fragment): return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def row_cells(row): return [text_of(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]


def _colmap(header_cells, wanted, fallback):
    """Map our field names to column positions using the page's own header names; fall back to fixed positions."""
    low = [h.lower() for h in header_cells]
    out = {}
    for field, keys in wanted.items():
        for i, h in enumerate(low):
            if any(k in h for k in keys): out[field] = i; break
        else:
            out[field] = fallback[field]
    return out


def tidy_addr(a): return re.sub(r"\s+", " ", re.sub(r"^[-\s]+", "", a or "")).strip()


def _cell(c, idx): return c[idx] if idx is not None and idx < len(c) else ""


# ---------------------------------------------------------------- parsers (each raises ValueError if the layout changed)
def parse_pcso(t):
    ths = [text_of(h) for h in re.findall(r"<th[^>]*>(.*?)</th>", t, re.S)]
    cm = _colmap(ths, {"id": ["report"], "time": ["time"], "type": ["problem"], "address": ["address"], "units": ["unit"]},
                 {"id": 0, "time": 1, "type": 2, "address": 3, "units": 4})
    out, saw_table = [], bool(ths) and any("problem" in h.lower() for h in ths)
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        c = row_cells(row)
        rid = _cell(c, cm["id"])
        if not re.match(r"[A-Z]{2}\d{2}-\d+", rid): continue
        saw_table = True
        agency = PCSO_PREFIX.get(rid[:2], "Other Pinellas agency (code %s, unconfirmed)" % rid[:2])
        out.append({"agency": agency, "category": "Law enforcement", "id": rid, "type": _cell(c, cm["type"]),
                    "address": tidy_addr(_cell(c, cm["address"])), "ts": parse_time(_cell(c, cm["time"]), "us12"),
                    "status": "Units: " + _cell(c, cm["units"]), "lat": None, "lon": None, "precision": None, "source": "pcso"})
    if not saw_table: raise ValueError("Sheriff page layout not recognised (no call table found)")
    return out


def parse_911(t):
    data = json.loads(t)
    if not isinstance(data, dict) or not isinstance(data.get("CallInfo"), list):
        raise ValueError("Fire/EMS feed layout not recognised (no CallInfo list)")
    out = []
    for c in data["CallInfo"]:
        units = c.get("Units") or []
        st = ", ".join("%s %s" % (u.get("ID"), u.get("Status")) for u in units if isinstance(u, dict))
        try: lat, lon = float(c.get("Lat")), float(c.get("Lon"))
        except (TypeError, ValueError): lat = lon = None
        loc = (c.get("Location") or "").strip()
        out.append({"agency": "Pinellas Fire/EMS (Sunstar)", "category": "Fire/EMS", "id": c.get("IncidentNo"),
                    "type": c.get("Type"), "address": loc, "ts": parse_time(c.get("Received"), "clock"), "status": st,
                    "lat": lat, "lon": lon, "precision": "grid" if loc.upper().startswith("GRID") else ("exact" if lat is not None else None),
                    "source": "county911"})
    return out


def _fhp_address(raw):
    raw = re.sub(r"\s+", " ", raw or "").strip()
    m = re.match(r"^(.*?)\s*x\[(.*?)\]\s*(?:\[(.*?)\])?$", raw)
    if not m:
        m2 = re.match(r"^(.*?)\s*\[([A-Z .'-]+)\]$", raw)
        return "%s (%s)" % (m2.group(1).strip(), m2.group(2).title()) if m2 else raw
    road, cross, city = m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()
    s = road if re.fullmatch(r"MM\d+", cross) or cross in road else "%s @ %s" % (road, cross)
    return s + (" (%s)" % city.title() if city else "")


def parse_fhp(t):
    hdr = re.search(r'id="gvCAD_DXHeaderTable".*?</table>', t, re.S)
    rows = re.findall(r'<tr[^>]*id="gvCAD_DXDataRow\d+"[^>]*>(.*?)</tr>', t, re.S)
    if not hdr and not rows:
        if "No Incidents to View" in t: return []
        raise ValueError("FHP page layout not recognised (incident grid not found)")
    ths = [text_of(h) for h in re.findall(r"<th[^>]*>(.*?)</th>", hdr.group(0), re.S)] if hdr else []
    cm = _colmap(ths, {"type": ["incident type"], "recv": ["received"], "disp": ["dispatched"], "arr": ["arrived"], "county": ["county"],
                       "loc": ["location"], "rem": ["remarks"], "lat": ["latitude"], "lon": ["longitude"]},
                 {"type": 0, "recv": 1, "disp": 2, "arr": 3, "county": 4, "loc": 5, "rem": 6, "lat": 7, "lon": 8})
    out = []
    for row in rows:
        c = row_cells(row)
        if _cell(c, cm["county"]).upper() != "PINELLAS": continue
        m = re.search(r"popUP_MapInfo\('([^']+)'", row)
        try: lat, lon = float(_cell(c, cm["lat"])), float(_cell(c, cm["lon"]))
        except ValueError: lat = lon = None
        rem = _cell(c, cm["rem"])
        out.append({"agency": "Florida Highway Patrol", "category": "Traffic", "id": m.group(1) if m else "",
                    "type": _cell(c, cm["type"]).title() if _cell(c, cm["type"]).isupper() else _cell(c, cm["type"]),
                    "address": _fhp_address(_cell(c, cm["loc"])), "ts": parse_time(_cell(c, cm["recv"]), "fhp"),
                    "status": rem or ("Arrived" if _cell(c, cm["arr"]) else "Dispatched" if _cell(c, cm["disp"]) else "Reported"),
                    "lat": lat, "lon": lon, "precision": "exact" if lat is not None else None, "source": "fhp"})
    return out


def parse_cpd(t):
    data = json.loads(t)
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ValueError("Clearwater PD feed layout not recognised (no data list)")
    out = []
    for c in data["data"]:
        out.append({"agency": "Clearwater PD", "category": "Law enforcement", "id": c.get("Master_Incident_Number"),
                    "type": c.get("Online_Description"), "address": tidy_addr(c.get("Address")), "ts": parse_time(c.get("Response_Date"), "iso"),
                    "status": "Active (feed delayed ~20 min)", "lat": None, "lon": None, "precision": None, "source": "cpd"})
    return out


PARSERS = {"cpd": parse_cpd, "pcso": parse_pcso, "county911": parse_911, "fhp": parse_fhp}

# ---------------------------------------------------------------- geocoding (Census first, Nominatim fallback), cached on disk
GEO_FILE = os.environ.get("GEOCACHE_PATH") or os.path.join(BASE_DIR, "geocache.json")
GEO_MAX = 5000                    # keep the cache file small; oldest entries are dropped beyond this
GEO_RETRY_FAIL = 6 * 3600         # re-try addresses that previously could not be located after 6 h
BBOX = (27.60, 28.18, -82.90, -82.54)  # lat_min, lat_max, lon_min, lon_max (Pinellas County)
geo_lock = threading.Lock()
try:
    with open(GEO_FILE) as f: geocache = json.load(f)
    if not isinstance(geocache, dict): geocache = {}
except Exception:
    geocache = {}
_geo_backoff = {}                 # key -> time before which we won't retry after a network error (memory only)
_rate_lock = threading.Lock()
_last_call = {"census": 0.0, "nominatim": 0.0}
_MIN_GAP = {"census": 0.3, "nominatim": 1.1}   # Nominatim usage policy: max 1 request/second, identify the app via User-Agent


def _throttle(service):
    with _rate_lock:
        wait = _last_call[service] + _MIN_GAP[service] - time.monotonic()
        if wait > 0: time.sleep(wait)
        _last_call[service] = time.monotonic()


def in_bbox(lat, lon): return BBOX[0] <= lat <= BBOX[1] and BBOX[2] <= lon <= BBOX[3]


def clean_addr(a):
    a = re.sub(r"\s+", " ", (a or "").upper()).strip()
    a = re.sub(r"^-+", "", a)
    m = re.match(r"^(\d+) BLOCK (?:OF )?(.*)$", a) or re.match(r"^(\d+) BLK (?:OF )?(.*)$", a)
    if m:
        n, rest = int(m.group(1)), m.group(2)
        r2 = re.match(r"^(\d+) (.*)$", rest)                      # "600 BLOCK 699 PIERCE ST": drop the range-end number...
        if r2 and n <= int(r2.group(1)) < n + 100: rest = r2.group(2)   # ...but keep street names like "4 ST N"
        a = ("%d %s" % (n, rest)) if n > 1 else rest
    return re.sub(r"\bUS HIGHWAY 19( N)?\b", "US HIGHWAY 19 N", a)


def census(q):
    _throttle("census")
    u = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress?" + urllib.parse.urlencode(
        {"address": q, "benchmark": "Public_AR_Current", "format": "json"})
    for m in json.loads(get(u, tries=1))["result"]["addressMatches"]:
        lat, lon = m["coordinates"]["y"], m["coordinates"]["x"]
        if in_bbox(lat, lon): return lat, lon
    return None


def nominatim(q):
    _throttle("nominatim")
    u = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode({"q": q, "format": "json", "limit": 3,
        "countrycodes": "us", "viewbox": "%s,%s,%s,%s" % (BBOX[2], BBOX[1], BBOX[3], BBOX[0]), "bounded": 1})
    for m in json.loads(get(u, tries=1)):
        lat, lon = float(m["lat"]), float(m["lon"])
        if in_bbox(lat, lon): return lat, lon
    return None


def geocode(addr, city):
    """Returns a cache entry, or None if a network problem stopped us from getting a real answer (don't cache that)."""
    a = clean_addr(addr)
    if not a: return {"lat": None, "lon": None, "q": "", "by": None, "t": time.time()}
    sfx = ", %s, FL" % city if city else ", Pinellas County, FL"
    if "/" in a or " & " in a:
        p = [x.strip() for x in re.split(r"/|&", a) if x.strip()]
        tries = [("n", "%s and %s%s" % (p[0], p[1], sfx) if len(p) > 1 else p[0] + sfx), ("n", p[0] + sfx)]
    else:
        tries = [("c", a + sfx), ("c", a + ", FL"), ("n", a + sfx), ("n", a + ", FL")]
    errors = 0
    for kind, q in tries:
        try:
            r = (census if kind == "c" else nominatim)(q)
            if r: return {"lat": r[0], "lon": r[1], "q": q, "by": "census" if kind == "c" else "nominatim", "t": time.time()}
        except Exception as e:
            errors += 1
            log.warning("geocode error (%s): %s", kind, e)
    if errors == len(tries): return None
    return {"lat": None, "lon": None, "q": a, "by": None, "t": time.time()}


def save_geocache():
    with geo_lock:
        if len(geocache) > GEO_MAX:
            for k, _ in sorted(geocache.items(), key=lambda kv: kv[1].get("t", 0))[:len(geocache) - GEO_MAX]: del geocache[k]
        tmp = GEO_FILE + ".tmp"
        try:
            with open(tmp, "w") as f: json.dump(geocache, f)
            os.replace(tmp, GEO_FILE)
        except OSError as e:
            log.warning("could not save geocache: %s", e)


def geo_key(c): return ("Clearwater" if c["source"] == "cpd" else "") + "|" + (c["address"] or "")


def geocode_loop():
    while True:
        with lock: todo = [c for k in ("pcso", "cpd") for c in calls[k] if c["address"]]
        changed = False
        for c in todo:
            key = geo_key(c)
            with geo_lock: hit = geocache.get(key)
            if hit and (hit.get("lat") is not None or time.time() - hit.get("t", 0) < GEO_RETRY_FAIL): continue
            if _geo_backoff.get(key, 0) > time.time(): continue
            res = geocode(c["address"], "Clearwater" if c["source"] == "cpd" else "")
            if res is None: _geo_backoff[key] = time.time() + 300; continue
            with geo_lock: geocache[key] = res
            changed = True
        if changed: save_geocache()
        time.sleep(10)


def with_geo(c):
    if c["source"] in ("pcso", "cpd") and c["lat"] is None:
        with geo_lock: g = geocache.get(geo_key(c))
        if g and g.get("lat") is not None: return dict(c, lat=g["lat"], lon=g["lon"], precision="geocoded")
    return c


# ---------------------------------------------------------------- polling (one thread per feed so a slow feed can't delay the rest)
def poll_one(k):
    s = SOURCES[k]
    time.sleep(list(SOURCES).index(k) * 2)            # stagger start-up
    while True:
        fails = 0
        try:
            rows = PARSERS[k](get(s["url"]))
            with lock:
                calls[k] = rows
                now = time.time()
                state[k].update(ok=True, error=None, count=len(rows), failures=0, last_attempt_ts=now, updated_ts=now,
                                updated=datetime.fromtimestamp(now, TZ).isoformat(timespec="seconds"))
            delay = INTERVAL
        except Exception as e:
            with lock:
                state[k]["failures"] += 1
                fails = state[k]["failures"]
                state[k].update(ok=False, error=(str(e) or e.__class__.__name__)[:200], last_attempt_ts=time.time())
            if fails in (1, 5) or fails % 20 == 0: log.warning("feed %s failing (%s times): %s", k, fails, e)
            delay = min(INTERVAL * (1 + fails), 300)     # back off a little while an agency is down
        time.sleep(delay + (os.getpid() % 5))


# ---------------------------------------------------------------- API payload (cached for 2 s; gzip once)
_payload = {"t": 0, "raw": b"", "gz": b""}
_payload_lock = threading.Lock()


def build_payload():
    now = time.time()
    with lock:
        srcs, out = {}, []
        for k, s in state.items():
            age = (now - s["updated_ts"]) if s["updated_ts"] else None
            stale = age is None or age > STALE_AFTER
            hidden = age is None or age > STALE_HIDE
            srcs[k] = {"name": s["name"], "link": s["link"], "ok": s["ok"] and not stale, "error": s["error"], "updated": s["updated"],
                       "age": int(age) if age is not None else None, "stale": stale, "hidden": hidden and bool(s["updated_ts"]),
                       "count": 0 if hidden else s["count"]}
            if not hidden: out.extend(calls[k])
    out = [with_geo(c) for c in out]
    return json.dumps({"generated": now_et().isoformat(timespec="seconds"), "generated_ts": int(now), "refresh": INTERVAL,
                       "version": VERSION, "sources": srcs, "calls": out}, separators=(",", ":")).encode()


def get_payload():
    with _payload_lock:
        if time.time() - _payload["t"] > 2:
            raw = build_payload()
            _payload.update(t=time.time(), raw=raw, gz=gzip.compress(raw, 6))
        return _payload["raw"], _payload["gz"]


def health():
    now = time.time()
    with lock:
        feeds = {k: {"ok": s["ok"], "age": int(now - s["updated_ts"]) if s["updated_ts"] else None, "count": s["count"]} for k, s in state.items()}
    return {"status": "ok", "version": VERSION, "uptime": int(now - STARTED), "feeds": feeds}


# ---------------------------------------------------------------- tiny per-IP rate limit (only guards /api and /healthz)
_hits, _hits_lock = {}, threading.Lock()


def client_ip(handler):
    peer = handler.client_address[0]
    try: private = ipaddress.ip_address(peer).is_private
    except ValueError: private = False
    if not private: return peer                                        # direct connection: don't believe any headers
    cf = handler.headers.get("CF-Connecting-IP")                       # behind a proxy/tunnel on this machine or private network
    if cf: return cf.strip()
    xff = [x.strip() for x in (handler.headers.get("X-Forwarded-For") or "").split(",") if x.strip()]
    for ip in reversed(xff):                                           # rightmost public address = what our proxy actually saw
        try:
            if not ipaddress.ip_address(ip).is_private: return ip
        except ValueError: pass
    return peer


def rate_ok(ip):
    if not RATE_LIMIT: return True
    now, window = time.time(), 60
    with _hits_lock:
        if len(_hits) > 5000: _hits.clear()
        q = [t for t in _hits.get(ip, []) if now - t < window]
        q.append(now); _hits[ip] = q
        return len(q) <= RATE_LIMIT


# ---------------------------------------------------------------- web server
CSP = ("default-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; style-src 'self' 'unsafe-inline'; "
       "script-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class H(SimpleHTTPRequestHandler):
    server_version = "PinellasCalls/" + VERSION
    sys_version = ""
    timeout = 20                                           # drop slow/idle connections

    def __init__(self, *a, **kw): super().__init__(*a, directory=STATIC_DIR, **kw)
    def log_message(self, *a): pass
    def list_directory(self, path): self.send_error(404, "Not found"); return None

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Permissions-Policy", "geolocation=(), camera=(), microphone=()")
        super().end_headers()

    def _json(self, body, status=200, gz=None, extra=None):
        if gz is not None and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body_out = gz
            self.send_response(status); self.send_header("Content-Encoding", "gzip")
        else:
            body_out = body; self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body_out)))
        self.send_header("Cache-Control", "no-store"); self.send_header("Vary", "Accept-Encoding")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD": self.wfile.write(body_out)

    def _route(self):
        path = urllib.parse.urlparse(self.path).path
        if path in ("/api/calls", "/healthz", "/health"):
            if not rate_ok(client_ip(self)):
                self._json(b'{"error":"too many requests"}', 429, extra={"Retry-After": "30"})
            elif path == "/api/calls":
                raw, gz = get_payload(); self._json(raw, gz=gz)
            else:
                self._json(json.dumps(health()).encode())
            return True
        return False

    def do_GET(self):
        if not self._route(): super().do_GET()

    def do_HEAD(self):
        if not self._route(): super().do_HEAD()

    def guess_type(self, path):
        t = super().guess_type(path)
        return t + "; charset=utf-8" if t in ("text/html", "text/css", "application/javascript", "text/javascript") else t


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request, client_address):          # visitors closing the tab mid-response is normal: stay quiet
        import sys
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, TimeoutError)): return
        log.exception("request error from %s", client_address[0])


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for k in SOURCES: threading.Thread(target=poll_one, args=(k,), daemon=True, name="poll-" + k).start()
    threading.Thread(target=geocode_loop, daemon=True, name="geocode").start()
    port = _int_env("PORT", 8080, lo=1, hi=65535)
    host = os.environ.get("HOST") or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")   # hosting services set PORT
    log.info("Pinellas calls dashboard v%s on http://%s:%s (refresh %ss)", VERSION, host, port, INTERVAL)
    try:
        Server((host, port), H).serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
