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
VERSION = 12  # bump to make build.py refresh every signal on the next run


def ua():
    email = CFG.get("contact_email") or "anonymous@example.com"
    return f"Crosscurrent research tool {email}"


_last_sec = [0.0]


def get(url, ttl=0, binary=False, headers=None, timeout=40):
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
    with urllib.request.urlopen(req, timeout=timeout) as r:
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
    # history of each outcome's probability, kept through the Actions cache
    path = os.path.join(CACHE, "odds_history.json")
    try:
        with open(path) as fh:
            hist = json.load(fh)
    except Exception:
        hist = {}
    if hist.get("event") != e["event_ticker"]:
        hist = {"event": e["event_ticker"], "points": []}
    hist["points"].append([datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), {r[0]: r[1] for r in rows}])
    hist["points"] = hist["points"][-600:]
    with open(path, "w") as fh:
        json.dump(hist, fh)
    out["history"] = hist["points"]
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
        out["rows"].append({"name": label, "ticker": CFG.get("attention_tickers", {}).get(label, ""),
                            "latest": views[-1], "median": round(norm), "ratio": round(ratio, 1),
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
        tlist = []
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
                tlist.append([d, owner, code, round(sh), round(px, 2), round(v)])
        tlist.sort(reverse=True)
        out["rows"].append({"ticker": tk, "buys": round(buy), "sells": round(sell), "net": round(buy - sell),
                            "trades": tlist[:25]})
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


# ---------------------------------------------------------------- ticker drill-down
OUT_DIR = ""  # set by build.py / app.py: where data/*.json files go


def cusip_tickers(cusips):
    """CUSIP -> ticker through OpenFIGI (free, 25 requests a minute, 10 ids each). Cached for good."""
    path = os.path.join(CACHE, "cusip_ticker.json")
    try:
        with open(path) as fh:
            known = json.load(fh)
    except Exception:
        known = {}
    todo = [c for c in cusips if c and c not in known]
    stop = time.time() + 150  # the rest are mapped on later runs
    for i in range(0, len(todo), 10):
        if time.time() > stop:
            break
        batch = todo[i:i + 10]
        body = json.dumps([{"idType": "ID_CUSIP", "idValue": c, "exchCode": "US"} for c in batch]).encode()
        req = urllib.request.Request("https://api.openfigi.com/v3/mapping", data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "Crosscurrent research dashboard"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                res = json.loads(r.read())
        except Exception:
            time.sleep(6)
            continue
        for c, item in zip(batch, res):
            data = item.get("data") or []
            eq = [d for d in data if d.get("securityType2") in ("Common Stock", "Depositary Receipt", "Mutual Fund")] or data
            known[c] = eq[0]["ticker"].replace("/", "-") if eq else ""
        time.sleep(2.6)
        with open(path, "w") as fh:
            json.dump(known, fh)
    return known


PRICE_ERRORS = []


def tiingo_prices(ticker):
    key = CFG.get("tiingo_api_key")
    if not key:
        return []
    d1 = date.today() - timedelta(days=200)
    rows = getj(f"https://api.tiingo.com/tiingo/daily/{ticker.lower()}/prices?startDate={d1}",
                ttl=20 * 3600, timeout=15,
                headers={"Authorization": f"Token {key}", "Content-Type": "application/json"})
    return [[r["date"][:10], round(float(r["close"]), 2)] for r in rows if r.get("close") is not None]


def stooq_prices(ticker):
    sym = ticker.lower().replace(".", "-") + ".us"
    d2 = date.today()
    d1 = d2 - timedelta(days=200)
    text = get(f"https://stooq.com/q/d/l/?s={sym}&d1={d1:%Y%m%d}&d2={d2:%Y%m%d}&i=d", ttl=20 * 3600,
               timeout=15)
    rows = list(csv.DictReader(io.StringIO(text)))
    pts = [[r["Date"], round(float(r["Close"]), 2)] for r in rows if r.get("Close") not in (None, "", "N/D")]
    if not pts:
        raise RuntimeError("no rows; response began: " + text[:80].replace("\n", " "))
    return pts


def prices(ticker):
    for fn in (tiingo_prices,):  # Stooq now serves a web page to automated requests
        try:
            pts = fn(ticker)
            if pts:
                return pts
        except Exception as e:
            if len(PRICE_ERRORS) < 6:
                PRICE_ERRORS.append(f"{fn.__name__}: {type(e).__name__}: {str(e)[:100]}")
    raise RuntimeError("no price source answered")


def tickers():
    """Per-company index: 13F holders and changes, plus a price file per ticker."""
    out = base("tickers", "Ticker index", "SEC 13F, OpenFIGI, Tiingo or Stooq prices")
    if not CFG.get("contact_email"):
        out["status"] = "needs_key"
        out["error"] = "Needs CONTACT_EMAIL for SEC 13F data."
        return out
    funds = []
    for label, cik in CFG["funds_13f"].items():
        try:
            name, fls = latest_two_13f(cik)
            cur = parse_infotable(get(infotable_url(cik, fls[0]["acc"]), ttl=-1))
            prev = parse_infotable(get(infotable_url(cik, fls[1]["acc"]), ttl=-1)) if len(fls) > 1 else {}
            funds.append((label, fls[0]["period"], cur, prev))
        except Exception:
            continue
    # universe: each fund's 25 largest holdings and 10 biggest buys and sells
    universe = set()
    for label, period, cur, prev in funds:
        stocks = {k: h for k, h in cur.items() if not h["putcall"]}
        universe |= {h["cusip"] for h in sorted(stocks.values(), key=lambda h: -h["value"])[:25]}
        buys, sells = compare_13f(cur, prev)
        universe |= {m["cusip"] for m in buys[:10] + sells[:10] if not m["putcall"]}
    tmap = cusip_tickers(sorted(universe))
    index = {}
    for cusip in universe:
        t = tmap.get(cusip)
        if not t:
            continue
        holders = []
        name = ""
        for label, period, cur, prev in funds:
            c, p = cur.get(cusip), prev.get(cusip)
            if not c and not p:
                continue
            ref = c or p
            name = name or ref["name"]
            cs, ps = (c or {}).get("shares", 0), (p or {}).get("shares", 0)
            px = ref["value"] / ref["shares"] if ref["shares"] else 0
            book = sum(h["value"] for h in cur.values()) or 1
            holders.append({"fund": label, "period": period, "shares": cs, "prev_shares": ps,
                            "value": (c or {}).get("value", 0), "weight": round(100 * (c or {}).get("value", 0) / book, 2),
                            "delta_value": (cs - ps) * px,
                            "kind": "New" if not p else "Exit" if not c else "Add" if cs > ps else "Trim" if cs < ps else "Hold"})
        holders.sort(key=lambda h: -h["value"])
        index[t] = {"name": name, "cusip": cusip, "holders": holders}
    for t in CFG["watchlist"]:
        index.setdefault(t, {"name": t, "cusip": "", "holders": []})
    # prices, one file per ticker so the page loads them on demand
    pdir = os.path.join(OUT_DIR or os.path.join(HERE, "site", "data"), "prices")
    os.makedirs(pdir, exist_ok=True)
    got = 0
    budget = time.time() + 120  # cached prices fill in over a few runs; never stall a run
    misses = 0
    order = sorted(index, key=lambda t: (t not in CFG["watchlist"], -len(index[t]["holders"])))
    for t in order:
        pf = os.path.join(pdir, t + ".json")
        pts = []
        if time.time() < budget and misses < 8:
            try:
                pts = prices(t)
                misses = 0
            except Exception:
                misses += 1
                if any("429" in e for e in PRICE_ERRORS):
                    misses = 99  # hourly quota used up (free Tiingo: 50 an hour); the rest come next hour
        if not pts and os.path.exists(pf):  # keep the last good file
            with open(pf) as fh:
                pts = json.load(fh)
            index[t]["last"] = pts[-1] if pts else None
            got += bool(pts)
            continue
        if pts:
            got += 1
            index[t]["last"] = pts[-1]
            with open(os.path.join(pdir, t + ".json"), "w") as fh:
                json.dump(pts, fh, separators=(",", ":"))
    out["rows"] = [dict(v, ticker=k) for k, v in sorted(index.items())]
    out["headline"] = f"{len(index)} companies indexed"
    out["detail"] = f"{got} with prices"
    out["price_errors"] = PRICE_ERRORS[:6]
    out["as_of"] = max((f[1] for f in funds), default="")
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


# ---------------------------------------------------------------- ships (IMF PortWatch)
PORTWATCH = ("https://services9.arcgis.com/weJ1QsnbMYJlCHdG/ArcGIS/rest/services/"
             "Daily_Chokepoints_Data/FeatureServer/0/query")


def pw_date(v):
    if isinstance(v, (int, float)):  # epoch milliseconds
        return datetime.fromtimestamp(v / 1000, timezone.utc).strftime("%Y-%m-%d")
    return str(v)[:10]


def ships():
    out = base("ships", "Ships: transits through shipping chokepoints",
               "IMF PortWatch daily chokepoint transits (satellite AIS)")
    since = (date.today() - timedelta(days=75)).isoformat()
    recs, offset = [], 0
    for _ in range(5):  # the service returns up to 10,000 rows a page; 75 days x 28 is about 2,100
        q = urllib.parse.urlencode({"where": f"date >= DATE '{since}'",
                                    "outFields": "date,portname,n_total,n_tanker,n_container",
                                    "orderByFields": "date DESC", "resultOffset": offset,
                                    "resultRecordCount": 5000, "f": "json"})
        page = getj(f"{PORTWATCH}?{q}", ttl=3 * 3600)
        if "error" in page:
            raise RuntimeError("PortWatch: " + str(page["error"]))
        feats = [f_["attributes"] for f_ in page.get("features", [])]
        recs += feats
        offset += len(feats)
        if not feats or not page.get("exceededTransferLimit"):
            break
    if not recs:
        raise RuntimeError("PortWatch returned no rows since " + since)
    days = sorted({pw_date(r["date"]) for r in recs})[-60:]
    keep = set(days)
    by = {}
    for r in recs:
        d = pw_date(r["date"])
        if d in keep:
            by.setdefault(r["portname"], {})[d] = (r.get("n_total") or 0, r.get("n_tanker") or 0)
    latest = days[-1]
    rows = []
    for name, ser in by.items():
        tot = [ser.get(d, (0, 0))[0] for d in days]
        wk = sum(tot[-7:]) / 7
        base60 = sum(tot) / len(tot)
        rows.append({"name": name, "latest": ser.get(latest, (0, 0))[0], "tankers": ser.get(latest, (0, 0))[1],
                     "avg7": round(wk, 1), "avg60": round(base60, 1),
                     "vs60": round(100 * (wk / base60 - 1)) if base60 else 0,
                     "series": [[d, ser.get(d, (0, 0))[0]] for d in days]})
    rows.sort(key=lambda r: -r["avg60"])
    out["rows"] = rows
    total = [sum(by[n].get(d, (0, 0))[0] for n in by) for d in days]
    out["series"] = [[d, t] for d, t in zip(days, total)]
    out["headline"] = f"{total[-1]:,} transits across {len(by)} chokepoints"
    big = max(rows, key=lambda r: abs(r["vs60"]) if r["avg60"] >= 5 else 0)
    out["detail"] = (f"Day of {latest}. Biggest shift: {big['name']}, 7-day average "
                     f"{big['vs60']:+d}% against 60 days. PortWatch runs about a week behind.")
    out["as_of"] = latest
    return out


ALL = [("odds", fed_odds), ("positioning", positioning), ("insiders", insiders), ("attention", attention),
       ("13f", holdings_13f), ("tickers", tickers), ("power", power), ("heat", heat), ("jets", jets), ("aircraft", aircraft), ("ships", ships)]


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
