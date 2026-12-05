# Crosscurrent

An alternative-data and 13F monitor. A GitHub Actions job runs every 5 minutes (GitHub's minimum; runs often start a few minutes late), pulls free public feeds, and publishes a static dashboard to GitHub Pages. The page re-reads the data every minute and fetches Kalshi odds straight from the browser every 30 seconds when Kalshi allows it.

| Signal | Source | Refreshed | Needs |
|---|---|---|---|
| Prediction odds (next Fed decision) | Kalshi public API | every run, plus live in the browser | nothing |
| Positioning (managed money net futures) | CFTC Commitments of Traders | 3 hours (CFTC publishes Fridays) | nothing |
| Insiders (Form 4 open-market trades, 45 days) | SEC EDGAR | hourly | `CONTACT_EMAIL` |
| Attention (Wikipedia views vs 60-day median) | Wikimedia | 6 hours (daily data) | nothing |
| 13F top buys and sells by fund | SEC EDGAR | 12 hours (quarterly data) | `CONTACT_EMAIL` |
| Power (Lower 48 demand) | EIA Open Data | every run | `EIA_API_KEY` |
| Heat from orbit (satellite detections) | NASA FIRMS | 30 minutes | `FIRMS_MAP_KEY` |
| Business jets by region (48 jet types) | OpenSky positions + tar1090 aircraft database | 15 minutes | nothing |
| All aircraft aloft by region | OpenSky Network | 15 minutes (anonymous rate limits) | nothing |
| Ships through 28 chokepoints (daily transits, 60 days) | IMF PortWatch | 3 hours (data runs about a week behind) | nothing |

## Set-up

1. Settings > Pages: set Source to "GitHub Actions".
2. Settings > Secrets and variables > Actions, add repository secrets:
   - `CONTACT_EMAIL`: the SEC requires a contact email in the User-Agent of every request.
   - `EIA_API_KEY`: free from https://www.eia.gov/opendata/register.php
   - `FIRMS_MAP_KEY`: free from https://firms.modaps.eosdis.nasa.gov/api/map_key/
   - `TIINGO_API_KEY`: free from https://www.tiingo.com (prices in the company lookup; the free plan allows 50 tickers an hour, so the first fill takes about four hours)
3. Actions > "Refresh data and publish" > Run workflow. The first run reads every 13F and Form 4 filing and takes a few minutes; later runs reuse a cache.

Watchlist, attention pages, CFTC contracts and 13F funds are all in `config.json` (funds by SEC CIK).

## Local preview

`python3 app.py` serves the same page at http://localhost:8765 and fetches each signal live. Keys can go in `config.json` or in `CROSSCURRENT_CONTACT_EMAIL`, `CROSSCURRENT_EIA_API_KEY` and `CROSSCURRENT_FIRMS_MAP_KEY`. No packages to install; Python 3.9 or later.

`python3 build.py` writes the static site to `site/` (add `--force` to ignore refresh intervals).

## Notes

- 13F changes are share deltas valued at the price implied by the filing itself. 13Fs show long US equity and listed options only, filed up to 45 days after quarter end.
- Business jets are counted by ICAO type code (list in `sources.py`). Jets without ADS-B coverage, mostly over oceans, are missed.
- This repo is public. Keys live only in Actions secrets.
