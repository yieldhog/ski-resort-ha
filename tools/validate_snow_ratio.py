#!/usr/bin/env python3
"""Validate snow-ratio options across multiple winters and many stations.

Truth : NOAA NCEI daily-summaries (keyless) station snowfall (SNOW, metric mm).
Model : Open-Meteo historical-forecast hourly (best_match; same fields the live
        integration uses: snowfall, precipitation, temperature_2m).  --source era5
        uses the ERA5 archive instead (coarser reanalysis, but decades of history).
Scores: baseline(7:1)/fixed/B1(Kuchera on snowfall)/B2(Kuchera on precip),
        broken down BY REGION and BY SEASON so one odd winter can't drive the call.

Stations auto-resolve from each resort's lat/lon (nearest COOP reporting SNOW).
One call per station per season per source; all cached to ./.snowcache.

    python3 validate_snow_ratio.py                       # 4 winters, ~18 stations
    python3 validate_snow_ratio.py --winters 2022 2023   # pick winters (Dec of year)
    python3 validate_snow_ratio.py --source era5         # deeper history, coarser
    python3 validate_snow_ratio.py --resolve-only        # just show chosen stations
    python3 validate_snow_ratio.py --selftest            # no network; proves scoring
"""
from __future__ import annotations
import argparse, datetime as dt, json, statistics, sys, time, urllib.parse, urllib.request
from pathlib import Path

CACHE = Path(__file__).parent / ".snowcache"
NCEI = "https://www.ncei.noaa.gov/access/services"
HISTFC = "https://historical-forecast-api.open-meteo.com/v1/forecast"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"

# Winters to run, named by the December they start in (Dec 1 - Mar 31).
DEFAULT_WINTERS = ["2021", "2022", "2023", "2024"]

# resort, region, lat, lon, tz, obs_hour.  Western-US heavy on purpose.
STATIONS = [
    ("Vail CO",          "Colorado",     39.640, -106.370, "America/Denver", 7),
    ("Breckenridge CO",  "Colorado",     39.480, -106.070, "America/Denver", 7),
    ("Steamboat CO",     "Colorado",     40.485, -106.830, "America/Denver", 7),
    ("Winter Park CO",   "Colorado",     39.887, -105.762, "America/Denver", 7),
    ("Aspen CO",         "Colorado",     39.190, -106.820, "America/Denver", 7),
    ("Alta UT",          "Wasatch",      40.590, -111.638, "America/Denver", 7),
    ("Brighton UT",      "Wasatch",      40.599, -111.583, "America/Denver", 7),
    ("Park City UT",     "Wasatch",      40.651, -111.508, "America/Denver", 7),
    ("Jackson WY",       "N-Rockies",    43.588, -110.827, "America/Denver", 7),
    ("Big Sky MT",       "N-Rockies",    45.284, -111.401, "America/Denver", 7),
    ("Tahoe City CA",    "Sierra",       39.170, -120.140, "America/Los_Angeles", 8),
    ("Mammoth CA",       "Sierra",       37.651, -118.972, "America/Los_Angeles", 8),
    ("Soda Springs CA",  "Sierra",       39.325, -120.380, "America/Los_Angeles", 8),
    ("Government Camp OR","Cascades",     45.300, -121.750, "America/Los_Angeles", 8),
    ("Stevens Pass WA",  "Cascades",     47.745, -121.089, "America/Los_Angeles", 8),
    ("Taos NM",          "Southwest",    36.596, -105.447, "America/Denver", 7),
    ("Pinkham Notch NH", "Northeast",    44.257, -71.253,  "America/New_York", 7),
    ("Stowe VT",         "Northeast",    44.530, -72.780,  "America/New_York", 7),
]

# ---- options under test ----
def kuchera_ratio(t_c):
    tk = t_c + 273.15
    slr = 12 + 2*(271.16 - tk) if tk > 271.16 else 12 + (271.16 - tk)
    return max(slr, 5.0)
def baseline(snow, p, t):     return sum(s for s in snow if s)
def fixed(snow, p, t, k=1.8): return sum(s for s in snow if s) * k
def kuchera_snowfall(snow, p, t):
    return sum((s/0.7)*kuchera_ratio(x)/10 for s,_,x in zip(snow,p,t) if s and s>0 and x is not None)
def kuchera_precip(snow, p, t):
    return sum(q*kuchera_ratio(x)/10 for s,q,x in zip(snow,p,t) if s and s>0 and q and x is not None)
OPTIONS = [("baseline",baseline),("fixed x1.8",fixed),
           ("B1 Kuch/snow",kuchera_snowfall),("B2 Kuch/precip",kuchera_precip)]

# ---- cached HTTP with retry ----
def _get(url, key):
    CACHE.mkdir(exist_ok=True)
    f = CACHE / (key + ".json")
    if f.exists(): return json.loads(f.read_text())
    last = None
    for _ in range(4):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310
                d = json.loads(r.read().decode())
            f.write_text(json.dumps(d)); return d
        except Exception as e:  # noqa: BLE001
            last = e; time.sleep(3)
    raise last

def resolve_station(lat, lon):
    bbox = f"{lat+0.2},{lon-0.25},{lat-0.2},{lon+0.25}"
    q = urllib.parse.urlencode({"dataset":"daily-summaries","bbox":bbox,"dataTypes":"SNOW","limit":40})
    d = _get(f"{NCEI}/search/v1/data?"+q, f"search_{lat}_{lon}")
    best = None
    for r in d.get("results", []):
        for st in r.get("stations", []):
            snow = [x for x in st.get("dataTypes",[]) if x.get("id")=="SNOW"]
            if not snow: continue
            coop = any(p.get("id")=="COOP" for p in st.get("platforms",[]))
            key = (1 if coop else 0, snow[0].get("coverage",0))
            if best is None or key > best[0]:
                best = (key, st["id"], st.get("name"))
    return (best[1], best[2]) if best else (None, None)

def fetch_truth(sid, start, end):
    q = urllib.parse.urlencode({"dataset":"daily-summaries","stations":sid,"startDate":start,
        "endDate":end,"dataTypes":"SNOW,PRCP","units":"metric","format":"json"})
    rows = _get(f"{NCEI}/data/v1?"+q, f"truth_{sid}_{start}_{end}")
    return {r["DATE"]: float(r["SNOW"])/10 for r in rows if r.get("SNOW") not in (None,"")}

def fetch_model(lat, lon, tz, start, end, source):
    s = (dt.date.fromisoformat(start) - dt.timedelta(days=1)).isoformat()
    base = ARCHIVE if source == "era5" else HISTFC
    q = urllib.parse.urlencode({"latitude":lat,"longitude":lon,"start_date":s,"end_date":end,
        "hourly":"snowfall,precipitation,temperature_2m","timezone":tz})
    return _get(f"{base}?"+q, f"model_{source}_{lat}_{lon}_{start}_{end}")["hourly"]

def windows(hourly, obs_hour):
    times = hourly["time"]; idx = {t:i for i,t in enumerate(times)}; out = {}
    for i,t in enumerate(times):
        if int(t[11:13]) != obs_hour: continue
        start_t = f"{(dt.date.fromisoformat(t[:10])-dt.timedelta(days=1)).isoformat()}T{obs_hour:02d}:00"
        if start_t in idx:
            a = idx[start_t]
            out[t[:10]] = (hourly["snowfall"][a:i], hourly["precipitation"][a:i], hourly["temperature_2m"][a:i])
    return out

def score(rows, by, title):
    groups = sorted({r[by] for r in rows}) + ["ALL"]
    hdr = "season" if by == 0 else "region"
    print(f"== by {hdr}: {title} ==")
    print(f"{hdr:<11}{'days':>5}{'obs cm':>8}  | " + " | ".join(f"{n:>19}" for n,_ in OPTIONS))
    print("-"*(24+22*len(OPTIONS)))
    for g in groups:
        rs = rows if g=="ALL" else [r for r in rows if r[by]==g]
        if not rs: continue
        obs=[r[2] for r in rs]; cells=[]
        for n,_ in OPTIONS:
            mod=[r[3][n] for r in rs]
            cap=100*sum(mod)/sum(obs) if sum(obs) else 0
            big=[i for i,o in enumerate(obs) if o>=10]
            hit=100*sum(1 for i in big if mod[i]>=10)/len(big) if big else float("nan")
            cells.append(f"{cap:>4.0f}% hit{hit:>3.0f}")
        print(f"{str(g):<11}{len(rs):>5}{sum(obs):>8.0f}  | " + " | ".join(f"{c:>19}" for c in cells))
    print()

def run(winters, source, resolve_only=False):
    resolved = {}
    print(f"Resolving {len(STATIONS)} stations...\n")
    for name, region, lat, lon, tz, obs_hour in STATIONS:
        try:
            sid, sname = resolve_station(lat, lon)
        except Exception as e:  # noqa: BLE001
            print(f"  {name:<20} resolve FAILED ({e}); re-run to retry", file=sys.stderr); continue
        if not sid:
            print(f"  {name:<20} no SNOW station nearby", file=sys.stderr); continue
        resolved[name] = (region, lat, lon, tz, obs_hour, sid, sname)
        print(f"  {name:<20} -> {sid}  {sname}")
    if resolve_only: return
    rows = []
    for name,(region,lat,lon,tz,obs_hour,sid,sname) in resolved.items():
        for y in winters:
            start, end = f"{y}-12-01", f"{int(y)+1}-03-31"
            season = f"{y}-{str(int(y)+1)[2:]}"
            try:
                truth = fetch_truth(sid, start, end)
                win = windows(fetch_model(lat, lon, tz, start, end, source), obs_hour)
            except Exception as e:  # noqa: BLE001
                print(f"  {name} {season}: fetch failed ({e}); re-run to retry", file=sys.stderr); continue
            for day, obs_cm in truth.items():
                if day in win:
                    s,p,t = win[day]
                    rows.append((season, region, obs_cm, {n: round(fn(s,p,t),2) for n,fn in OPTIONS}))
    print()
    if not rows:
        print("No rows — check winters / network.", file=sys.stderr); return
    score(rows, 1, f"{source}, winters {','.join(winters)}")
    score(rows, 0, f"{source}, all regions pooled")
    print("capture% = sum(model)/sum(obs), 100 ideal · hit = % of >=10cm days flagged >=10cm")

def selftest():
    def storm(t,h,mmph=1.0,trunc=1.0): return [mmph*0.7*trunc]*h,[mmph]*h,[t]*h
    rows=[]
    for season,region,t,h,obs in [("21-22","Colorado",-10,12,16),("22-23","Colorado",-8,8,9),
                                   ("21-22","Sierra",0.5,10,11),("22-23","Cascades",-2,9,9)]:
        s,p,tt=storm(t,h); rows.append((season,region,obs,{n:round(fn(s,p,tt),2) for n,fn in OPTIONS}))
    score(rows,1,"selftest"); score(rows,0,"selftest")

if __name__ == "__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--winters", nargs="+", default=DEFAULT_WINTERS, help="start years, e.g. 2022 2023")
    ap.add_argument("--source", choices=["histforecast","era5"], default="histforecast")
    ap.add_argument("--resolve-only", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a=ap.parse_args()
    selftest() if a.selftest else run(a.winters, a.source, a.resolve_only)
