# Pinellas County Active Calls (unofficial)

A small live dashboard that combines public "active call" feeds for Pinellas County, Florida into one page with a map, filters and search.

**Not for emergencies - call 911.** Data is unofficial, can be delayed, incomplete or wrong.

## Feeds (checked working on 2026-12-11)
| Feed | What | Notes |
|---|---|---|
| Pinellas Sheriff active calls (HTML) | Sheriff, Pinellas Park PD, Treasure Island PD and a few other agencies | Addresses are geocoded to map pins (approximate) |
| Pinellas County 9-1-1 `Activity.json` | Fire/EMS calls | Gives coordinates; medical calls only at "grid" level |
| Clearwater PD active calls (JSON) | Clearwater PD | About 20 minutes behind; geocoded |
| Florida Highway Patrol CAD view (HTML) | Traffic incidents, Pinellas County only | Gives coordinates |

St. Petersburg PD and most other city police departments have no public live feed, so they are not included.

## Run it on your own computer
1. Install Python 3.9 or newer from python.org (3.13 recommended).
2. In a terminal inside this folder: `pip install -r requirements.txt` (installs one tiny package), then `python3 server.py` (on Windows: `python server.py`).
3. Open http://localhost:8080

## Settings (environment variables, all optional)
| Variable | Default | Meaning |
|---|---|---|
| `PORT` | 8080 | Port to listen on (hosting services set this for you) |
| `HOST` | 127.0.0.1 locally, 0.0.0.0 when PORT is set | Which network address to listen on |
| `REFRESH_SECONDS` | 90 | How often each feed is fetched (minimum 60 - please be gentle with the agencies) |
| `CONTACT` | empty | Your email or website; added to the User-Agent so the agencies / Nominatim can reach you |
| `STALE_HIDE_SECONDS` | 600 | If a feed has been down this long, its calls are hidden rather than shown as live |
| `RATE_LIMIT_PER_MIN` | 90 | Per-visitor request limit on the data endpoints (0 = off) |
| `GEOCACHE_PATH` | geocache.json next to server.py | Where looked-up map coordinates are saved |

## How it works / safety notes
* A background thread per feed fetches the agency page every ~90 s (15 s timeout, one retry, then backs off while a feed is down). Visitors only ever read the server's cached copy, so more visitors never means more requests to the agencies.
* The server can only contact the four fixed feed addresses plus the Census and OpenStreetMap geocoders. It has no "fetch this URL for me" feature, so it can't be used as an open proxy. There are no API keys or secrets anywhere.
* If a feed fails, the page says so per feed and keeps the last good data (marked "Delayed"). After 10 minutes without a good update that feed's calls are hidden. If the page layout of an agency changes, that feed shows an error instead of silently showing zero calls.
* Addresses are looked up with the free US Census geocoder first, then OpenStreetMap Nominatim (max 1 request/second, with a User-Agent, per Nominatim's usage policy). Results are cached in `geocache.json` so each address is only looked up once.
* `/healthz` returns 200 with feed status (for hosting health checks and uptime monitors). `/api/calls` is the JSON the page uses.
* Leaflet (the map library, BSD license) is included in `static/vendor`, so no third-party scripts load. Only the map tiles come from openstreetmap.org.

## Tests
`python3 -m unittest discover -s tests` (offline; uses saved copies of the feeds in `tests/fixtures`).

## Putting it online
See DEPLOY.md.
