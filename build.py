"""Build the static site: run every fetcher and write site/data/<id>.json.

Used by the scheduled GitHub Actions job. Each signal has a minimum refresh
interval; between refreshes the previous JSON (restored from the Actions cache)
is reused, so slow sources such as 13F don't run every 15 minutes.
"""
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone

import socket

import sources

socket.setdefaulttimeout(60)  # no single request may hang a run

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, "site")
DATA = os.path.join(SITE, "data")

# minimum seconds between refreshes, per signal
INTERVAL = {"odds": 0, "positioning": 3 * 3600, "insiders": 3600, "attention": 6 * 3600,
            "13f": 12 * 3600, "tickers": 1800, "power": 0, "heat": 1800, "aircraft": 900, "jets": 900, "ships": 3 * 3600}


def load_config():
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)
    for k in ("contact_email", "eia_api_key", "firms_map_key", "tiingo_api_key"):
        cfg[k] = os.environ.get("CROSSCURRENT_" + k.upper(), cfg.get(k, ""))
    return cfg


def main():
    sources.CFG = load_config()
    sources.OUT_DIR = DATA
    os.makedirs(DATA, exist_ok=True)
    shutil.copy(os.path.join(HERE, "index.html"), os.path.join(SITE, "index.html"))
    open(os.path.join(SITE, ".nojekyll"), "w").close()
    force = "--force" in sys.argv
    manifest = {"built": datetime.now(timezone.utc).isoformat(timespec="seconds"), "signals": []}
    for name, fn in sources.ALL:
        path = os.path.join(DATA, name + ".json")
        old = None
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
        fresh_enough = old and old.get("status") == "ok" and old.get("v") == sources.VERSION and \
            time.time() - old.get("fetched", 0) < INTERVAL.get(name, 0)
        if fresh_enough and not force:
            r = old
            print(f"  {name:12} reused ({int(time.time() - old['fetched'])}s old)")
        else:
            r = sources.run(name, fn)
            r["fetched"] = time.time()
            r["v"] = sources.VERSION
            if r["status"] == "error" and old and old.get("status") == "ok":
                # keep the last good data, flagged as stale
                err = r["error"]
                r = old
                r["stale_error"] = err
                print(f"  {name:12} ERROR, kept last good data: {err}")
            else:
                r.pop("stale_error", None)
                print(f"  {name:12} {r['status']:9} {r['seconds']}s  {r.get('headline') or r.get('error')}")
                for e in r.get("price_errors", []):
                    print(f"  {'':12} price error: {e}")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(r, fh, separators=(",", ":"))
        manifest["signals"].append(name)
    with open(os.path.join(DATA, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh)


if __name__ == "__main__":
    main()
