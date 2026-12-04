# Changelog

## 0.4.0 (2026-12-03)

The scan checks every asset class's plan (the user, 2026-12-03, after changing their Massive subscriptions: "the
scan check them all"). Until now it probed only the stocks plan (`MASSIVE_TIER`); the indices, currencies, crypto and
futures plans stayed what the user set, free by default, so a paid class was still held to 5 requests a minute ("future
limit: 5 requests per 62 s"). Each class now has its probes (`MassiveSource.index_reach`, `fx_reach`, `crypto_reach`,
`future_reach`, one request each, the first page alone): I:SPX's index snapshot (its `timeframe`, DELAYED or REAL-TIME,
or a refusal), C:EURUSD's daily bars 3 years back, X:BTCUSD's newest trade, and ES's futures snapshot, a contract's
trade and session bars 6 years back (each asked only while the plan is still open). 11 to 13 requests a scan with the
7 stock probes. The scan returns `MASSIVE_TIER_INDICES`, `_CURRENCIES`, `_CRYPTO` and `_FUTURES` beside `MASSIVE_TIER`,
used wherever the user has not set them (the app's `Scans.apply`, as the stocks plan always was): the next feed run
builds each class's window from it (none for a paid class), its history and its delays. An index finding of Starter
names Advanced as alike (Advanced without Massive's exchange agreements answers DELAYED); a futures Developer whose
old contract answered nothing names Advanced alike too. A class whose probe fails otherwise than by a refusal is left
undecided (its row says why); a 429 or a refused key ends the scan.

Each class on Massive's own plans (`CLASS_TIERS`, from Massive's pricing and docs, 2026-12-03): indices free, starter,
advanced; currencies and crypto free, starter (real time, all history: forex since 2009-09-25, crypto since
2013-11-01); futures free, starter (2 years), developer (5 years), advanced (all since 2017-04-03). Until now every
class took the stocks tables (futures Starter 5 years, Developer 10, Advanced from 2003). The plan rows offer each
class's own names; an old name a class has not (indices `developer`, currencies `developer` or `advanced`) still
loads as its alias (`CLASS_ALIASES`). Delays: futures Starter and Developer 10 minutes (were 8 hours), Advanced real
time; currencies and crypto Starter real time (were 15 minutes). No index second bars on any plan. A class on the
stocks plan's name but another plan keeps its own (it was folded into the stocks plan by its name: futures on Advanced
reached back to 2003 with no window of its own); one on the stocks plan to the letter is still folded, so every class
free is one window, as before. `PLAN_NOTE` says what the scan asks.

The card (`apis.py`, verified 2026-12-03): the index snapshot, the futures snapshot and futures trades are calls made
here (the plan scan's), the class plans' prices. Tests: every class's probes on stand-in answers for each plan (a 403
per class, a delayed class, undecided answers, a failing probe, a 429), the requests a scan costs, that a class found
paid lifts its 5-a-minute window and reaches back as its plan does (fails when the class probes are undone), and that
a class plan the user set wins over the scan. Nothing is sent: a stand-in session answers by the request's path.

Its review's fixes, before landing: `MASSIVE_RPM` caps every class again. The folding compared a class with the stocks
plan after `MASSIVE_RPM` had changed its rate, so with `MASSIVE_RPM` set no class was folded: each free class had its own
window of 5 (`MASSIVE_RPM=3` sent up to 23 a minute) and a paid class none. A class is folded when it is the stocks plan
as Massive sells it, and every other class's window is capped by `MASSIVE_RPM`, never raised (a free class stays at 5).
A class the scan cannot decide (its probe failed, or its answers named no plan) keeps the last scan's finding: the
plugin names its classes in `scan_keeps` and the app carries the finding over (liminal-charts' `_scan`), where it fell
back to free until the next scan though its row said the plan stayed. `PLAN_NOTE`, the README and a paid futures
plan's row say the futures probes do not see the delay: a futures Advanced key without the CME agreements is found
`advanced` and shown as real time (only an index plan answers `DELAYED`).

## 0.3.1 (2026-11-24)

Headlines no longer skipped after 100 new ones (the review of 2026-11-21, item 26). A read asked for one page of 100
and followed no `next_url`, and the newest kept then jumped past whatever was left of a busy half hour. A read now
follows the pages (`MassiveSource.news_pages`, on the API host alone, as the bar pages do) down to the newest kept,
at most `NEWS_PAGES` (10) a read, its budget; what it stops short of, at that cap or on an error, is kept as a gap
(`news:massive:gap`, from and to) and read, newest first, once a later read has caught up with what is new. Still
one request a read when 100 or fewer are new. Tests: three pages followed to the end; a cap of two keeps the rest as
a gap, read and cleared by the next read.

## 0.3.0 (2026-11-11)

Its API on its page (plugin API 2.2, liminal-libs 1.49.0; the user: "each plugin should reflect the the API its
attached to, and present links that provide documentation, the plugin interface should more or less contain what it
already has, BUT, it should also expose more of what the API is about"). The feed and its headlines declare one card
(`apis`, from `apis.py`: `MASSIVE_REST`), Massive's REST API as Massive's pages said on 2026-11-11: what it is and
for, its address, the key's form (a bearer token), its limits (5 requests a minute per asset class on a free plan, none
on a paid one), its plans' prices, and Massive's pages (the documentation, the REST quickstart, the knowledge base, the
request limits, pricing, the status pages, the changelog, the API keys page, the Python client, the terms). Its 20
parts, each asset class's sections with the WebSockets and the Flat Files, say what is used here (9) and what is not;
its 32 calls the 14 made here, each with what for, beside the notable others. `signup` is the API keys page's address
(a link on the Plugins view). `api_facts` says nothing (the contract's): the plugin holds no run's state. Tests: the
card names every call its client makes and none it does not; every address on it answers (with
`LIMINAL_VENDOR_PAGES=1`). Nothing it fetches changed. Requires liminal-libs 1.49.0.

## 0.2.0 (2026-11-03)

Renamed `plugin-integrator-massive` (the package `plugin_integrator_massive`; it was `liminal-plugin-massive`) on 2026-11-03: the naming by system (plugins are `plugin-<app>-<name>`), on liminal-libs 1.4.0 (`liminal_libs`, the library renamed with it).

A class on plugin API 2.0 (liminal-libs 1.3.0; the user: "all the plugins under liminal should basically
follow inheritance/oop paradigm"), versioned 0.2.0 with Liminal's release (every distribution at 0.2.0 on
a `release/0.2.0` branch). The feed is `MassivePlugin`, a `FeedPlugin` subclass (`PLUGIN`, its
instance), its headlines `MassiveHeadlines`, a `PublisherPlugin` subclass (`PUBLISHER`): what each
declares is a class attribute of the record field's name, what it does a method of the callback's
(`settings`, `view`, `build`, `scan`, `has_keys`, `serves`, `markets`, `plan_resolutions`; the
headlines' `read`, once `read_headlines`). The feed declares its plans' publication delays itself
(`MassivePlugin.delays`: the free, Starter, Developer and Advanced rows the library's `freshness.py`
held for it). Nothing it does changed: the same settings, requests, scan, strings and limits.

## 1.4.1 (2026-11-02)

The plugin imports the library as `liminal_libs` and depends on liminal-libs (the app, renamed liminal-charts, is no longer needed to run the tests; the user, 2026-11-02: "lets rename the app to liminal-charts").

## 1.4.0 (2026-11-01)

- Released as its own package, `plugin-integrator-massive`, registered under the entry point group
  `liminal.providers` (its feed and its headlines publisher); its version is the distribution's.
- Its settings are its own (plugin API 1.11, `Provider.settings`): the key, the plans (`TIERS`, the
  stocks plan and each other class's), `MASSIVE_RPM`, `MASSIVE_BASE_URL` and the request caps, once
  the app's base settings (`Settings.api_key`, `tier`, `base_url`, the caps' defaults), are read from
  the variables the app loads and reached with `settings.plugin("massive")`; the plan probe's
  reading of a plan (`tier_for`) is in the package.

## 1.3.0 (2026-10-31)

- Built into the app (then massive-collate): its headlines publisher declares where it writes (the
  main file's news; plugin API 1.8).

## 1.2.0 and before

- Built into the app (then massive-collate): its client on the app's HTTP client (API 1.6), its
  headlines a part of it (API 1.2); see the app's history.
