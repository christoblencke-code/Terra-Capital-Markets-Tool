"""Data fetchers for Crosscurrent. Standard library only.

Each fetcher returns a dict:
  {"id", "title", "status": "ok"|"error"|"needs_key", "headline", "detail",
   "series": [[label, value], ...], "rows": [...], "source", "as_of", "error"}
"""
import csv
import io
import json
import os
import statistics
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
os.makedirs(CACHE, exist_ok=True)

CFG = {}
VERSION = 7  # bump to make build.py refresh every signal on the next run


def ua():
    email = CFG.get("contact_email") or "anonymous@example.com"
    return f"Crosscurrent research tool {email}"


_last_sec = [0.0]


def get(url, ttl=0, binary=False, headers=None):
    """GET with an on-disk cache. ttl in seconds; 0 means no cache; -1 means keep forever."""
    key = os.path.join(CACHE, urllib.parse.quote(url, safe="")[:200])
    if ttl and os.path.exists(key):
        age = time.time() - os.path.getmtime(key)
        if ttl < 0 or age < ttl:
            with open(key, "rb") as f:
                data = f.read()
            return data if binary else data.decode("utf-8", "replace")
    if "sec.gov" in url:  # SEC allows 10 requests a second
        wait = 0.12 - (time.time() - _last_sec[0])
        if wait > 0:
            time.sleep(wait)
        _last_sec[0] = time.time()
    # the contact email goes only to the SEC, which requires it
    agent = ua() if "sec.gov" in url else "Crosscurrent research dashboard"
    h = {"User-Agent": agent, "Accept-Encoding": "identity", "Accept": "application/json, text/csv, */*"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=40) as r:
        data = r.read()
    if ttl:
        with open(key, "wb") as f:
            f.write(data)
    return data if binary else data.decode("utf-8", "replace")


def getj(url, ttl=0, **kw):
    return json.loads(get(url, ttl, **kw))


def base(id_, title, source):
    return {"id": id_, "title": title, "status": "ok", "headline": "", "detail": "",
            "series": [], "rows": [], "source": source, "as_of": "", "error": ""}


def ordinal(n):
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def pctile(values, v):
    return round(100 * sum(1 for x in values if x <= v) / len(values))


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


REGIONS = [  # crude boxes: (name, lat_min, lat_max, lon_min, lon_max)
    ("North America", 15, 72, -170, -50),
    ("South America", -56, 15, -92, -30),
    ("Europe", 35, 72, -25, 45),
    ("Africa", -36, 35, -20, 52),
    ("Middle East", 12, 42, 35, 63),
    ("Russia and Central Asia", 42, 78, 45, 180),
    ("South Asia", 5, 35, 63, 92),
    ("East Asia", 18, 55, 92, 150),
    ("Southeast Asia", -11, 18, 92, 141),
    ("Oceania", -48, -11, 110, 180),
]


def region(lat, lon):
    for name, a, b, c, d in REGIONS:
        if a <= lat <= b and c <= lon <= d:
            return name
    return "Other / ocean"


# ---------------------------------------------------------------- prediction odds
def fed_odds():
    out = base("odds", "Prediction odds: next Fed decision", "Kalshi public API")
    api = "https://api.elections.kalshi.com/trade-api/v2"
    ev = getj(f"{api}/events?series_ticker=KXFEDDECISION&status=open&limit=50", ttl=300)
    events = ev.get("events", [])
    if not events:
        raise RuntimeError("Kalshi returned no open Fed decision events")
    mk_all = []
    for e in events:
        m = getj(f"{api}/markets?event_ticker={e['event_ticker']}", ttl=300).get("markets", [])
        if m:
            mk_all.append((min(x.get("close_time", "") for x in m), e, m))
    mk_all.sort(key=lambda t: t[0])
    close, e, markets = mk_all[0]

    def price(m):
        for k in ("last_price_dollars", "yes_bid_dollars"):
            if f(m.get(k)) is not None:
                return f(m[k]) * 100
        return f(m.get("last_price")) or 0  # older API: cents

    rows = sorted(((m.get("yes_sub_title") or m.get("subtitle") or m["ticker"], round(price(m))) for m in markets),
                  key=lambda r: -r[1])
    out["series"] = [list(r) for r in rows]
    top = rows[0]
    out["headline"] = f"{top[1]}% {top[0].lower()}"
    out["detail"] = f"{e.get('title', 'FOMC decision')} · market closes {close[:10]}"
    out["as_of"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return out


# ---------------------------------------------------------------- CFTC positioning
def positioning():
    out = base("positioning", "Positioning: managed money net futures",
               "CFTC Commitments of Traders, disaggregated futures-only")
    for name, code in CFG["cftc_contracts"].items():
        q = urllib.parse.urlencode({
            "cftc_contract_market_code": code,
            "$order": "report_date_as_yyyy_mm_dd DESC",
            "$limit": "60",
            "$select": "report_date_as_yyyy_mm_dd,m_money_positions_long_all,m_money_positions_short_all",
        })
        data = getj(f"https://publicreporting.cftc.gov/resource/72hh-3qpy.json?{q}", ttl=3600)
        pts = sorted((d["report_date_as_yyyy_mm_dd"][:10],
                      int(float(d["m_money_positions_long_all"])) - int(float(d["m_money_positions_short_all"])))
                     for d in data)
        if not pts:
            continue
        nets = [p[1] for p in pts][-52:]
        last = pts[-1]
        chg = last[1] - pts[-2][1] if len(pts) > 1 else 0
        out["rows"].append({"market": name, "date": last[0], "net": last[1], "change": chg,
                            "pctile": pctile(nets, last[1]), "series": pts})
    if not out["rows"]:
        raise RuntimeError("CFTC returned no rows")
    lead = out["rows"][0]
    out["series"] = lead["series"]
    out["headline"] = f"{lead['market']}: {ordinal(lead['pctile'])} percentile"
    out["detail"] = f"Net {lead['net']:+,} contracts, week of {lead['date']} (52-week range)"
    out["as_of"] = lead["date"]
    return out


# ---------------------------------------------------------------- attention
def attention():
    out = base("attention", "Attention: Wikipedia page views vs 60-day norm", "Wikimedia pageviews API")
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=60)
    for label, page in CFG["attention_pages"].items():
        url = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia.org/"
               f"all-access/user/{urllib.parse.quote(page, safe='')}/daily/{start:%Y%m%d}00/{end:%Y%m%d}00")
        try:
            items = getj(url, ttl=6 * 3600).get("items", [])
        except Exception:
            continue
        if len(items) < 10:
            continue
        views = [i["views"] for i in items]
        norm = statistics.median(views[:-1])
        ratio = views[-1] / norm if norm else 0
        out["rows"].append({"name": label, "latest": views[-1], "median": round(norm), "ratio": round(ratio, 1),
                            "date": items[-1]["timestamp"][:8],
                            "series": [[i["timestamp"][:8], i["views"]] for i in items]})
    if not out["rows"]:
        raise RuntimeError("No page-view data returned")
    out["rows"].sort(key=lambda r: -r["ratio"])
    top = out["rows"][0]
    out["series"] = top["series"]
    out["headline"] = f"{top['name']} at {top['ratio']}x normal"
    out["detail"] = f"{top['latest']:,} views on {top['date']} vs a 60-day median of {top['median']:,}"
    out["as_of"] = top["date"]
    return out


# ---------------------------------------------------------------- SEC helpers
def cik_map():
    data = getj("https://www.sec.gov/files/company_tickers.json", ttl=7 * 86400)
    return {v["ticker"].upper(): str(v["cik_str"]).zfill(10) for v in data.values()}


def submissions(cik):
    return getj(f"https://data.sec.gov/submissions/CIK{str(cik).zfill(10)}.json", ttl=6 * 3600)


def recent_filings(sub, forms, since=None):
    r = sub["filings"]["recent"]
    for i, form in enumerate(r["form"]):
        if form in forms and (since is None or r["filingDate"][i] >= since):
            yield {"form": form, "acc": r["accessionNumber"][i], "date": r["filingDate"][i],
                   "doc": r["primaryDocument"][i], "period": r.get("reportDate", [""] * len(r["form"]))[i]}


def strip_ns(root):
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def txt(el, path):
    x = el.find(path)
    return x.text.strip() if x is not None and x.text else None


# ---------------------------------------------------------------- insiders (Form 4)
def parse_form4(xml_text):
    """Return open-market trades: list of (date, code, shares, price, owner)."""
    root = strip_ns(ET.fromstring(xml_text))
    owner = txt(root, "reportingOwner/reportingOwnerId/rptOwnerName") or ""
    trades = []
    for t in root.iter("nonDerivativeTransaction"):
        code = txt(t, "transactionCoding/transactionCode")
        if code not in ("P", "S"):
            continue
        sh = f(txt(t, "transactionAmounts/transactionShares/value")) or 0
        px = f(txt(t, "transactionAmounts/transactionPricePerShare/value")) or 0
        trades.append((txt(t, "transactionDate/value") or "", code, sh, px, owner))
    return trades


def insiders():
    out = base("insiders", "Insiders: open-market net flow, 45 days", "SEC EDGAR Form 4 filings (watchlist)")
    if not CFG.get("contact_email"):
        out["status"] = "needs_key"
        out["error"] = "The SEC asks for a contact email in each request. Add it as the CONTACT_EMAIL repository secret."
        return out
    since = (date.today() - timedelta(days=45)).isoformat()
    ciks = cik_map()
    daily = {}
    for tk in CFG["watchlist"]:
        cik = ciks.get(tk.upper())
        if not cik:
            continue
        buy = sell = 0.0
        for fl in recent_filings(submissions(cik), {"4"}, since):
            acc = fl["acc"].replace("-", "")
            doc = fl["doc"].split("/")[-1]
            url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/{doc}"
            try:
                trades = parse_form4(get(url, ttl=-1))
            except Exception:
                continue
            for d, code, sh, px, owner in trades:
                v = sh * px
                if code == "P":
                    buy += v
                else:
                    sell += v
                daily[d] = daily.get(d, 0) + (v if code == "P" else -v)
        out["rows"].append({"ticker": tk, "buys": round(buy), "sells": round(sell), "net": round(buy - sell)})
    out["rows"].sort(key=lambda r: r["net"])
    net = sum(r["net"] for r in out["rows"])
    out["series"] = sorted([k, round(v)] for k, v in daily.items() if k >= since)
    word = "selling" if net < 0 else "buying"
    out["headline"] = f"${abs(net) / 1e6:,.0f}M net insider {word}"
    out["detail"] = f"Open-market purchases (P) minus sales (S) across {len(out['rows'])} watchlist names since {since}"
    out["as_of"] = date.today().isoformat()
    return out


# ---------------------------------------------------------------- 13F holdings
def parse_infotable(xml_text):
    """Return {key: {"name", "cusip", "value", "shares", "putcall"}} aggregated by CUSIP + put/call."""
    root = strip_ns(ET.fromstring(xml_text))
    out = {}
    for it in root.iter("infoTable"):
        cusip = txt(it, "cusip") or ""
        pc = txt(it, "putCall") or ""
        key = cusip + ("|" + pc if pc else "")
        val = f(txt(it, "value")) or 0
        sh = f(txt(it, "shrsOrPrnAmt/sshPrnamt")) or 0
        h = out.setdefault(key, {"name": txt(it, "nameOfIssuer") or cusip, "cusip": cusip,
                                 "value": 0.0, "shares": 0.0, "putcall": pc})
        h["value"] += val
        h["shares"] += sh
    # Since 2023 values are in dollars, but some filers still report thousands.
    # If the median implied price per share is under $1, treat values as thousands.
    px = sorted(h["value"] / h["shares"] for h in out.values() if h["shares"] and not h["putcall"])
    if px and px[len(px) // 2] < 1:
        for h in out.values():
            h["value"] *= 1000
    return out


def infotable_url(cik, acc):
    acc_nd = acc.replace("-", "")
    idx = getj(f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc_nd}/index.json", ttl=-1)
    xmls = [i["name"] for i in idx["directory"]["item"]
            if i["name"].lower().endswith(".xml") and i["name"].lower() != "primary_doc.xml"]
    if not xmls:
        raise RuntimeError("no information table in filing " + acc)
    xmls.sort(key=lambda n: ("info" not in n.lower(), n))
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc_nd}/{xmls[0]}"


def latest_two_13f(cik):
    sub = submissions(cik)
    by_period = {}
    for fl in recent_filings(sub, {"13F-HR", "13F-HR/A"}):
        p = fl["period"]
        # keep the original 13F-HR for each period; amendments are often partial
        if p not in by_period or (by_period[p]["form"] == "13F-HR/A" and fl["form"] == "13F-HR"):
            by_period[p] = fl
    periods = sorted(by_period, reverse=True)[:2]
    return sub.get("name", ""), [by_period[p] for p in periods]


def compare_13f(cur, prev):
    """Rank changes. Value of a change = share delta x current implied price."""
    moves = []
    for k in set(cur) | set(prev):
        c, p = cur.get(k), prev.get(k)
        cs, ps = (c or {}).get("shares", 0), (p or {}).get("shares", 0)
        if cs == ps:
            continue
        ref = c or p
        px = (ref["value"] / ref["shares"]) if ref["shares"] else 0
        kind = "New" if not p else "Exit" if not c else "Add" if cs > ps else "Trim"
        moves.append({"name": ref["name"], "cusip": ref["cusip"], "putcall": ref["putcall"], "kind": kind,
                      "shares_prev": ps, "shares_now": cs, "value_now": (c or {}).get("value", 0),
                      "delta_value": (cs - ps) * px})
    buys = sorted((m for m in moves if m["delta_value"] > 0), key=lambda m: -m["delta_value"])
    sells = sorted((m for m in moves if m["delta_value"] < 0), key=lambda m: m["delta_value"])
    return buys, sells


def holdings_13f():
    out = base("13f", "13F holdings: top buys and sells by fund", "SEC EDGAR 13F-HR information tables")
    if not CFG.get("contact_email"):
        out["status"] = "needs_key"
        out["error"] = "The SEC asks for a contact email in each request. Add it as the CONTACT_EMAIL repository secret."
        return out
    for label, cik in CFG["funds_13f"].items():
        fund = {"fund": label, "cik": cik}
        try:
            name, fls = latest_two_13f(cik)
            fund["filer"] = name
            if len(fls) < 2:
                raise RuntimeError("fewer than two 13F-HR filings found")
            cur = parse_infotable(get(infotable_url(cik, fls[0]["acc"]), ttl=-1))
            prev = parse_infotable(get(infotable_url(cik, fls[1]["acc"]), ttl=-1))
            buys, sells = compare_13f(cur, prev)
            total = sum(h["value"] for h in cur.values())
            top = sorted(cur.values(), key=lambda h: -h["value"])[:10]
            fund.update({"period": fls[0]["period"], "prev_period": fls[1]["period"], "filed": fls[0]["date"],
                         "total": total, "positions": len(cur), "buys": buys[:10], "sells": sells[:10],
                         "top": top})
        except Exception as e:  # one bad fund should not sink the rest
            fund["error"] = f"{type(e).__name__}: {e}"
        out["rows"].append(fund)
    ok = [r for r in out["rows"] if "error" not in r]
    if not ok:
        raise RuntimeError("no 13F filings could be read: " + "; ".join(r.get("error", "") for r in out["rows"][:3]))
    latest = max(r["period"] for r in ok)
    out["headline"] = f"{len(ok)} funds, latest quarter {latest}"
    out["detail"] = "Quarter-on-quarter share changes, valued at the filing's own reported prices"
    out["as_of"] = latest
    return out


# ---------------------------------------------------------------- power (EIA)
def power():
    out = base("power", "Power: Lower 48 electricity demand", "EIA Open Data, hourly and daily grid data")
    key = CFG.get("eia_api_key")
    if not key:
        out["status"] = "needs_key"
        out["error"] = "Add a free EIA key (eia.gov/opendata) as the EIA_API_KEY repository secret."
        return out
    common = {"api_key": key, "data[0]": "value", "facets[respondent][]": "US48", "facets[type][]": "D",
              "sort[0][column]": "period", "sort[0][direction]": "desc"}
    q = dict(common, frequency="hourly", length="1")
    h = getj("https://api.eia.gov/v2/electricity/rto/region-data/data/?" + urllib.parse.urlencode(q), ttl=900)
    hr = h["response"]["data"][0]
    q = dict(common, frequency="daily", length="60", **{"facets[timezone][]": "Eastern"})
    d = getj("https://api.eia.gov/v2/electricity/rto/daily-region-data/data/?" + urllib.parse.urlencode(q), ttl=3600)
    pts = sorted([r["period"], round(float(r["value"]) / 24 / 1000, 1)] for r in d["response"]["data"])
    out["series"] = pts
    out["headline"] = f"{float(hr['value']) / 1000:,.1f} GW now"
    out["detail"] = f"Hour ending {hr['period']} UTC. Chart: daily average GW, 60 days"
    out["as_of"] = hr["period"]
    return out


# ---------------------------------------------------------------- heat from orbit (NASA FIRMS)
def heat():
    out = base("heat", "Heat from orbit: satellite thermal detections, 24h", "NASA FIRMS, VIIRS NOAA-20")
    key = CFG.get("firms_map_key")
    if not key:
        out["status"] = "needs_key"
        out["error"] = "Add a free FIRMS map key (firms.modaps.eosdis.nasa.gov/api/map_key) as the FIRMS_MAP_KEY repository secret."
        return out
    text = get(f"https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/VIIRS_NOAA20_NRT/world/1", ttl=1800)
    counts = {}
    n = 0
    for r in csv.DictReader(io.StringIO(text)):
        lat, lon = f(r.get("latitude")), f(r.get("longitude"))
        if lat is None or lon is None:
            continue
        n += 1
        g = region(lat, lon)
        counts[g] = counts.get(g, 0) + 1
    if not n:
        raise RuntimeError("FIRMS returned no detections: " + text[:120])
    out["series"] = sorted(([k, v] for k, v in counts.items()), key=lambda x: -x[1])
    out["headline"] = f"{n:,} detections"
    out["detail"] = "Last 24 hours, grouped into rough regions"
    out["as_of"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return out


# ---------------------------------------------------------------- aircraft (OpenSky)
def aircraft():
    out = base("aircraft", "Aircraft aloft by region", "OpenSky Network, anonymous state vectors")
    data = getj("https://opensky-network.org/api/states/all", ttl=600)
    counts = {}
    n = 0
    for s in data.get("states") or []:
        lon, lat, on_ground = s[5], s[6], s[8]
        if lat is None or lon is None or on_ground:
            continue
        n += 1
        g = region(lat, lon)
        counts[g] = counts.get(g, 0) + 1
    out["series"] = sorted(([k, v] for k, v in counts.items()), key=lambda x: -x[1])
    out["headline"] = f"{n:,} aircraft airborne"
    out["detail"] = ("All transponder-tracked aircraft. Filtering to business jets needs OpenSky's "
                     "aircraft type database, which is the next step.")
    out["as_of"] = datetime.fromtimestamp(data.get("time", time.time()), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return out


# ---------------------------------------------------------------- business jets (airplanes.live)
BIZJET_TYPES = [  # ICAO type designators for common business jets
    "GLF4", "GLF5", "GLF6", "G280", "GA5C", "GA6C", "GA7C", "GA8C", "GLEX", "GL5T", "GL7T", "GL8T",
    "CL30", "CL35", "CL60", "FA7X", "FA8X", "F900", "F2TH", "FA6X", "FA50", "C680", "C68A", "C700",
    "C750", "C560", "C56X", "C650", "C25A", "C25B", "C25C", "C25M", "C510", "C525", "E50P", "E55P",
    "E545", "E550", "LJ35", "LJ45", "LJ60", "LJ75", "H25B", "HA4T", "PC24", "HDJT", "PRM1", "SF50"]


def type_db():
    """ICAO hex -> type designator, from the tar1090 aircraft database (refreshed weekly)."""
    import gzip
    raw = get("https://raw.githubusercontent.com/wiedehopf/tar1090-db/csv/aircraft.csv.gz", ttl=7 * 86400, binary=True)
    wanted = set(BIZJET_TYPES)
    db = {}
    for line in gzip.decompress(raw).decode("utf-8", "replace").splitlines():
        parts = line.split(";")
        if len(parts) > 2 and parts[2] in wanted:
            db[parts[0].lower()] = parts[2]
    if not db:
        raise RuntimeError("aircraft type database was empty or unreadable")
    return db


def jets():
    out = base("jets", "Business jets in the air, by region",
               "OpenSky Network positions, typed with the tar1090 aircraft database")
    db = type_db()
    data = getj("https://opensky-network.org/api/states/all", ttl=600)  # shared with the aircraft panel
    seen = {}
    for st in data.get("states") or []:
        hx, lon, lat, on_ground = (st[0] or "").lower(), st[5], st[6], st[8]
        t = db.get(hx)
        if t and lat is not None and lon is not None and not on_ground:
            seen[hx] = (lat, lon, t)
    counts, types = {}, {}
    for lat, lon, t in seen.values():
        g = region(lat, lon)
        counts[g] = counts.get(g, 0) + 1
        types[t] = types.get(t, 0) + 1
    n = len(seen)
    # keep a rolling history of counts (persisted through the Actions cache)
    hist_path = os.path.join(CACHE, "jets_history.json")
    try:
        with open(hist_path) as fh:
            hist = json.load(fh)
    except Exception:
        hist = []
    now = datetime.now(timezone.utc)
    hist.append([now.strftime("%Y-%m-%dT%H:%MZ"), n])
    hist = hist[-2016:]  # about 7 days at one sample every 5 minutes
    with open(hist_path, "w") as fh:
        json.dump(hist, fh)
    out["series"] = sorted(([k, v] for k, v in counts.items()), key=lambda x: -x[1])
    out["history"] = hist[-288:]
    out["rows"] = sorted(([k, v] for k, v in types.items()), key=lambda x: -x[1])[:10]
    out["headline"] = f"{n:,} business jets airborne"
    out["detail"] = f"{len(BIZJET_TYPES)} jet types, matched against {len(db):,} registered airframes"
    out["as_of"] = now.strftime("%Y-%m-%d %H:%M UTC")
    return out


# ---------------------------------------------------------------- ships (aisstream.io)
CHOKEPOINTS = {  # name: (lat_min, lon_min, lat_max, lon_max)
    "Strait of Hormuz": (25.8, 55.8, 27.0, 57.2),
    "Bab el-Mandeb": (12.3, 43.0, 13.0, 43.7),
    "Suez Canal": (29.8, 32.2, 31.4, 32.7),
    "Singapore Strait": (1.0, 103.4, 1.5, 104.4),
    "Panama Canal": (8.8, -80.0, 9.5, -79.4),
    "Bosphorus": (40.95, 28.95, 41.25, 29.15),
    "Strait of Gibraltar": (35.8, -5.8, 36.1, -5.3),
    "Dover Strait": (50.8, 1.2, 51.2, 1.8),
    "Cape of Good Hope": (-35.0, 17.5, -33.8, 19.0),
}
SAMPLE_SECONDS = 120


def ais_sample(key, seconds):
    """Listen to aisstream.io for `seconds`; return {chokepoint: {mmsi: (sog, name)}}."""
    import asyncio
    import websockets  # installed by the workflow (pip install websockets)

    boxes = [[[a, b], [c, d]] for a, b, c, d in CHOKEPOINTS.values()]
    found = {k: {} for k in CHOKEPOINTS}

    def which(lat, lon):
        for name, (a, b, c, d) in CHOKEPOINTS.items():
            if a <= lat <= c and b <= lon <= d:
                return name
        return None

    async def listen():
        async with websockets.connect("wss://stream.aisstream.io/v0/stream", open_timeout=20) as ws:
            await ws.send(json.dumps({"APIKey": key, "BoundingBoxes": boxes,
                                      "FilterMessageTypes": ["PositionReport"]}))
            end = time.time() + seconds
            while time.time() < end:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=max(1, end - time.time()))
                except asyncio.TimeoutError:
                    break
                m = json.loads(raw)
                if "error" in m:
                    raise RuntimeError("aisstream: " + str(m["error"]))
                md = m.get("MetaData", {})
                lat, lon = md.get("latitude"), md.get("longitude")
                if lat is None or lon is None:
                    continue
                cp = which(lat, lon)
                if cp:
                    sog = (m.get("Message", {}).get("PositionReport", {}) or {}).get("Sog", 0) or 0
                    found[cp][str(md.get("MMSI"))] = (sog, (md.get("ShipName") or "").strip())

    asyncio.run(listen())
    return found


def ships():
    out = base("ships", "Ships: vessels through shipping chokepoints",
               "aisstream.io live AIS, sampled each run")
    key = CFG.get("aisstream_api_key")
    if not key:
        out["status"] = "needs_key"
        out["error"] = "Add a free aisstream.io key as the AISSTREAM_API_KEY repository secret."
        return out
    found = ais_sample(key, SAMPLE_SECONDS)
    # daily unique moving vessels per chokepoint, kept through the Actions cache
    path = os.path.join(CACHE, "ships_history.json")
    try:
        with open(path) as fh:
            hist = json.load(fh)
    except Exception:
        hist = {"days": {}, "today": "", "seen": {}}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if hist["today"] != today:
        hist["today"], hist["seen"] = today, {}
    for cp, vessels in found.items():
        moving = [mm for mm, (sog, _) in vessels.items() if sog >= 1]
        seen = set(hist["seen"].get(cp, [])) | set(moving)
        hist["seen"][cp] = sorted(seen)
        hist["days"].setdefault(today, {})[cp] = len(seen)
    for d in sorted(hist["days"])[:-60]:  # keep 60 days
        del hist["days"][d]
    with open(path, "w") as fh:
        json.dump(hist, fh)
    now_counts = {cp: sum(1 for sog, _ in v.values() if sog >= 1) for cp, v in found.items()}
    days = sorted(hist["days"])
    out["rows"] = [{"name": cp, "now": now_counts[cp], "today": hist["days"][today].get(cp, 0),
                    "series": [[d, hist["days"][d].get(cp, 0)] for d in days]} for cp in CHOKEPOINTS]
    out["rows"].sort(key=lambda r: -r["today"])
    out["series"] = [[r["name"], r["today"]] for r in out["rows"]]
    total_now = sum(now_counts.values())
    out["headline"] = f"{total_now:,} vessels under way at {len(CHOKEPOINTS)} chokepoints"
    out["detail"] = (f"Moving ships seen in a {SAMPLE_SECONDS}-second sample. Bars: unique vessels so far "
                     f"today (UTC). Coverage is shore-based AIS, thin in parts of the Gulf and Red Sea.")
    out["history_days"] = len(days)
    out["as_of"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return out


ALL = [("odds", fed_odds), ("positioning", positioning), ("insiders", insiders), ("attention", attention),
       ("13f", holdings_13f), ("power", power), ("heat", heat), ("jets", jets), ("aircraft", aircraft), ("ships", ships)]


def run(name, fn):
    t = time.time()
    try:
        r = fn()
    except Exception as e:
        r = base(name, name, "")
        r["status"] = "error"
        r["error"] = f"{type(e).__name__}: {e}"
    r["seconds"] = round(time.time() - t, 1)
    return r
