# plugin-integrator-massive

Massive (massive.com, formerly Polygon.io) for [Liminal](https://github.com/pcxmac-dev/liminal-charts):
stocks, indices, currencies, crypto and futures on its REST API, one plan per asset class, with
1-second and minute bars, reference data (exchanges, listings, trade conditions, market holidays)
and its headlines (a publisher in this plugin, `massive-news`, read every 30 minutes on the same key
and limits). Its scan finds every asset class's plan from what the key may ask for (0.4.0: stocks,
indices, currencies, crypto and futures; 11 to 13 requests a scan, weekly and on Rescan), and whether indices and
futures come in real time or delayed from the newest data's timestamps while their market is open (0.4.1).

A Liminal provider plugin released on its own: a class each on the class contract (plugin API 2.2),
`MassivePlugin` (its feed, a `FeedPlugin`) and `MassiveHeadlines` (its headlines, a `PublisherPlugin`).
The app finds it through the entry point group `liminal.providers` and lists it on the Plugins view and
in `liminal-charts plugins` as `package: plugin-integrator-massive`, with this package's version.

## Its API

It attaches to Massive's REST API at `https://api.massive.com`, the key sent as a bearer token. The card on its page
in every app (`apis`, plugin API 2.2: `src/plugin_integrator_massive/apis.py`, read from Massive's pages on
2026-11-11) says what the API is, its limits and prices, every part of it and every call made here:

- Documentation: <https://massive.com/docs> (the REST quickstart: <https://massive.com/docs/rest/quickstart>)
- Request limits: <https://massive.com/knowledge-base/article/what-is-the-request-limit-for-massives-restful-apis>
  (a free plan: 5 requests a minute per asset class; a paid one: none)
- Pricing: <https://massive.com/pricing> (each asset class a plan of its own; currencies and crypto are one,
  Currencies)
- Status: <https://massive.com/system>, alerts and incidents at <https://massive-status.com/>
- Changelog: <https://massive.com/changelog>
- API keys: <https://massive.com/dashboard/keys>

Used here: the aggregates of stocks, indices (`I:`), currencies (`C:`) and crypto (`X:`), the whole market's day,
trades, one quote and the class probes (the plan scan: I:SPX's index snapshot, X:BTCUSD's newest trade, ES's
futures snapshot, a contract's trade and its session bars 6 years back), tickers, exchanges, trade conditions, market holidays, news (the headlines), and
futures' bars, schedules and products. Not used: options, snapshots beyond the plan scan's, technical indicators, corporate actions,
fundamentals, filings, the economy, alternative and partners' data, the WebSockets and the Flat Files.

## Settings

User environment variables, saved with the app's `tools/set-key.ps1` or on the Plugins view; the key
is only ever read from the environment and never written to a file. They are the plugin's own
settings (the plugin's `settings` hook), read when the app's settings load:

| Variable | Meaning |
| --- | --- |
| `MASSIVE_API_KEY` | required for any request (your dashboard's API key) |
| `MASSIVE_TIER` | `free` (default), `starter`, `developer` or `advanced`: your Stocks plan; sets how far back the collector reaches; the scan finds it where you set none |
| `MASSIVE_TIER_INDICES`, `MASSIVE_TIER_CURRENCIES`, `MASSIVE_TIER_CRYPTO`, `MASSIVE_TIER_FUTURES` | the plan of each other asset class (default `free`), each Massive's own: indices `free`, `starter` (15 minutes delayed) or `advanced` (real time); currencies and crypto `free` or `starter` (real time, all history); futures `free`, `starter` (2 years, 10 minutes delayed), `developer` (5 years, trades) or `advanced` (since 2017, real time). The scan finds each where you set none; a free class is held to 5 requests a minute, a paid one to none |
| `MASSIVE_RPM` | override the plan's requests a minute (0 = unlimited); it caps every other class's window too, never raising one (a free class stays at 5) |
| `MASSIVE_BASE_URL` | the API's base URL (default: Massive's own) |
| `MASSIVE_MAX_REQUESTS_PER_RUN`, `MASSIVE_MAX_REQUESTS_PER_DAY` | hard caps (default 250 / 2000) |

## Install

Into the app's environment, from the app's folder:

```powershell
.venv\Scripts\python.exe -m pip install "plugin-integrator-massive @ git+https://github.com/pcxmac-dev/plugin-integrator-massive@v0.3.0"
```

or with the app's plugins (`pip install -e ".[plugins]"` in liminal-charts). The app loads it on its next
start.

## Compatibility

It is written for plugin API 2.2 (`PLUGIN.api`: the class contract of liminal-libs 1.3.0, a plugin an
instance of a `FeedPlugin` or `PublisherPlugin` subclass, with the API cards of liminal-libs 1.49.0). An app
offering 2.2 or a later 2.x loads it; an app offering an older 2.x, or another major, leaves it out and says why on
the Plugins view.

## Develop

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install "liminal-libs @ git+https://github.com/pcxmac-dev/liminal-libs@release/0.2.0"
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m pytest -q
```

Tests never send requests (a fake session answers) and never read your key. One test asks every address on the
API's card, only with `LIMINAL_VENDOR_PAGES=1` set.

## The plan scan

`liminal-charts capabilities massive`, the Rescan button on the Plugins view, each start of the app and the weekly sync
ask Massive what the key gets, one small request each (the first page, one result) and nothing more once a refusal
settles a class:

| Class | Requests | Asked | Plan it tells |
| --- | --- | --- | --- |
| stocks | 7 | AAPL's daily bars 3, 6, 11 and 21 years back; its 1-second bars, trades and quotes of the last week | `free` to `advanced` |
| indices | 1 | I:SPX's snapshot (`/v3/snapshot/indices`) | refused or `NOT_ENTITLED`: `free`; else its value's `last_updated` while the index session is open: seconds old `advanced`, about 15 minutes `starter` (or `advanced` without the exchange agreements); else its `timeframe`: `DELAYED` `starter`, `REAL-TIME` `advanced`; neither: undecided |
| currencies | 1 | C:EURUSD's daily bars 3 years back | served: `starter`; refused or none: `free` |
| crypto | 1 | X:BTCUSD's newest trade | served: `starter`; refused: `free` |
| futures | 1 to 3 | the snapshot of ES's front and next contracts; the newest trade of the most recently traded one; session bars of the contract front 6 years back | snapshot refused: `free`; trades refused: `starter`; old bars refused (or none: undecided): `developer`; served: `advanced`. Its last trade and quote stamps, while CME trades: real time or 10 minutes delayed |

11 to 13 requests a scan; each goes through its class's window (5 a minute on a free class). A class whose probe fails
otherwise than by a refusal, or whose answers name no plan, keeps the last scan's finding (free if there is none; the
app carries it over); a 429 or a refused key ends the scan. What it finds is used wherever you have not set the class's
variable (the Plan rows: "automatic: ... (its scan)"), from the next run of the feed on: its window (a paid class has
none; `MASSIVE_RPM` caps every class's), how far back it reaches and how fresh its data is.

Real time needs Massive's exchange agreements signed in its dashboard. Without them an index plan answers `DELAYED`
and the scan finds that; a futures Advanced key without the CME agreements is still found `advanced` (its history),
and its data row says its data came 10 minutes late.

### Real time or delayed, from the timestamps (0.4.1)

The same answers carry when their newest data was made: I:SPX's `last_updated`, ES's `last_trade`, `last_quote` and
`last_minute` stamps (nanoseconds or milliseconds, read by their size). The scan compares the newest with its own
clock when the answer came (`timing.py`), and only while that market's regular session is open by the app's own
calendar (`liminal_libs.freshness.CALENDAR`, the one the Fetcher and the globe use: NYSE holidays and early closes, CME's
sessions and holiday halts, and the official schedules it was given), long enough after the open for a delayed plan to
show this session (the delay and 5 minutes): the US index session (09:30-16:00 ET) for I:SPX, CME Globex for ES.

| Newest stamp's age | Means |
| --- | --- |
| within 2 minutes (a stamp up to a minute ahead of the clock counts as now) | real time |
| the plan's delay, 3 minutes under to 5 over (indices 12-20 minutes, futures 7-15) | delayed |
| anything else, the market closed or open too briefly, this PC's clock a minute or more off Massive's (its Date header) | undecided |

Each measured class has a data row on the Plugins view: "indices data: real time" (or "15 min delayed", "futures
data: 10 min delayed"), which signal decided (the timestamps, or Massive's `timeframe` for indices when the stamps
could not; a disagreement is named: stamps 15 minutes late beside REAL-TIME win, while a fresh stamp beside DELAYED
is "kept as delayed", since DELAYED is Massive's own word and `last_updated` may be the record's refresh) and when it was measured ("measured 2026-12-03 15:42 UTC
(10:42 ET)"). An index plan nothing decided keeps the last scan's finding, and its row says "waiting for the session"
with when it opens: the weekly scan can fall on a weekend again, so the app's hourly sync asks the plugin's `recheck`
between weekly scans (liminal-charts' `_scan`), which asks that class alone (the index or futures snapshot, one
request) once its session can tell, and never again once it has; the weekly scan stays due when it was.
