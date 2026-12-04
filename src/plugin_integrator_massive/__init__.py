"""Massive (massive.com, formerly Polygon.io) for Liminal: stocks, indices, currencies, crypto and
futures, one plan per asset class; and its headlines, a publisher in this plugin.

A Liminal plugin released on its own, registered under the entry point group `liminal.providers` as
`massive`: a class each on the class contract (plugin API 2.2, liminal_libs.sources.plugin): its feed
`MassivePlugin` (a FeedPlugin: what it declares class attributes, what it does methods; the instance
PLUGIN) and its headlines `MassiveHeadlines` (a PublisherPlugin; PUBLISHER). Its key, plans and caps
are its own settings (MassiveSettings, from the variables the app read: the `settings` hook), reached
with `settings.plugin("massive")`; its view of the app's settings (Settings.for_source("massive"))
carries its plan and caps. It relies on plugin API 2.2 and nothing of the app outside the contract
(docs/ARCHITECTURE.md in liminal: "Providers are plugins"); its version is this distribution's
(pyproject.toml), so the classes' versions are left empty.

Its scan finds every asset class's plan from what the key may ask for (0.4.0): the stocks plan
(MassiveSource.plan_reach, seven requests) and each other class's (index_reach, fx_reach, crypto_reach,
future_reach: one to three requests each), and sets MASSIVE_TIER and each MASSIVE_TIER_<CLASS> where you
have not. Each class has its own plans (CLASS_TIERS: Massive's names, history and delays for that class).
Whether indices and futures come in real time or delayed it reads from the newest data's timestamps in the same
answers, compared with its own clock while the market is open by the app's calendar (0.4.1: timing.py; Massive's own
`timeframe` beside them for indices); a class it could not measure because its market was closed is measured again by
`recheck`, one request, once the hourly sync finds that market open.

Its headlines are a publisher in this plugin (PUBLISHER, part_of="massive": a section of Massive's
page in the Plugins view, never a plugin of their own; read by the app's publications.py every 30
minutes), on this feed's key and limits, released with it (its version and contract).

What it attaches to (plugin API 2.2, `apis`: the card in apis.py, the feed's and the headlines' alike):
Massive's REST API, its documentation and pricing pages, every part of it (each asset class's sections,
the WebSockets, the Flat Files) said used here or not, and its calls, the ones made here first. What it
learned of the API while it ran it does not say (api_facts, the contract's: nothing): the instance holds
no run's state, the requests and limits of a run are its client's and the machine's ledgers'.

Settings (user environment variables; the key is only ever read from the environment):
    MASSIVE_API_KEY   required for any request
    MASSIVE_TIER      free | starter | developer | advanced   (default: free): your Stocks plan; sets
                      the history the collector reaches back to. The scan (`liminal-charts capabilities massive`)
                      finds it
    MASSIVE_TIER_INDICES / _CURRENCIES / _CRYPTO / _FUTURES   the plan of each other asset class
                      (Massive sells one per class; currencies and crypto are one product, Currencies;
                      default: free). The scan finds them; indices free | starter | advanced, currencies
                      and crypto free | starter, futures free | starter | developer | advanced
    MASSIVE_RPM       override the tier's requests-per-minute limit (0 = unlimited); it caps every
                      other class's window too, never raising one (a free class stays at 5)
    MASSIVE_BASE_URL  API base URL (default: Massive's own)
    MASSIVE_MAX_REQUESTS_PER_RUN   hard cap on API requests in one command (default: 250)
    MASSIVE_MAX_REQUESTS_PER_DAY   hard cap on API requests per day, all runs (default: 2000)
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Mapping

from liminal_libs.config import ConfigError, Tier, asset_tier
from liminal_libs.errors import RateLimited, SourceError, Unauthorized
from liminal_libs.freshness import Delay
from liminal_libs.sources.publisher import Feed, Policy, PublisherPlugin
from liminal_libs.sources.registry import (MAIN, Database, FeedPlugin, KeyVar, MachineLedger, RateLimiter, Scanned, limiter,
                                          machine_caps, minute_window)
from . import timing
from .apis import APIS, KEYS
from .client import BASE_URL, FUTURE_DEPTH, FX_DEPTH, PAGE_LIMIT, MassiveClient, MassiveSource
from .timing import DELAYED, REAL_TIME, WAITING, Timing, judge

ASSETS = ("stock", "index", "fx", "crypto", "future")  # its asset classes, each on a plan of its own
KEY = "MASSIVE_API_KEY"

# Massive's stocks plans (massive.com/pricing), a little inside their published rates.
TIERS: dict[str, Tier] = {
    "free": Tier("free", requests_per_minute=5, history_years=2),
    "starter": Tier("starter", requests_per_minute=None, history_years=5),
    "developer": Tier("developer", requests_per_minute=None, history_years=10),
    # Advanced: all of Massive's stock history, which begins 2003-09-10 (`plan`, 2026-10-24).
    "advanced": Tier("advanced", requests_per_minute=None, history_years=None, history_start=date(2003, 9, 10)),
}
# The variables naming Massive's plan for each asset class besides stocks (MASSIVE_TIER).
MASSIVE_CLASS_TIERS = {"index": "MASSIVE_TIER_INDICES", "fx": "MASSIVE_TIER_CURRENCIES",
                       "crypto": "MASSIVE_TIER_CRYPTO", "future": "MASSIVE_TIER_FUTURES"}

# Massive's plans for each other asset class (0.4.0; massive.com/pricing?product=indices, =currencies, =futures and
# the docs, read 2026-12-03: planning/logs/2026-12-03/massive-scan/plans.md), named as the stocks plans are. A free
# (Basic) plan is the stocks one (5 requests a minute, 2 years). Until 0.4.0 every class took the stocks tables.
CLASS_TIERS: dict[str, dict[str, Tier]] = {
    # Indices Basic, Starter (15 minutes delayed), Advanced (real time); no Developer. Their history as the plugin
    # had it (Massive's pricing page says "1+ year" for each plan, its docs every plan's whole history)
    "index": {"free": TIERS["free"], "starter": Tier("starter", requests_per_minute=None, history_years=5),
              "advanced": TIERS["advanced"]},
    # Currencies (forex and crypto, one product) Basic and Starter (real time, all history); no other plan
    "fx": {"free": TIERS["free"],
           "starter": Tier("starter", requests_per_minute=None, history_years=None, history_start=date(2009, 9, 25))},
    "crypto": {"free": TIERS["free"],
               "starter": Tier("starter", requests_per_minute=None, history_years=None, history_start=date(2013, 11, 1))},
    # Futures Basic and Starter 2 years, Developer 5, Advanced all of it (since 2017-04-03)
    "future": {"free": TIERS["free"], "starter": Tier("starter", requests_per_minute=None, history_years=2),
               "developer": Tier("developer", requests_per_minute=None, history_years=5),
               "advanced": Tier("advanced", requests_per_minute=None, history_years=None, history_start=date(2017, 4, 3))},
}
# A plan name a class does not have, as the plugin took it before 0.4.0 (every class offered all four): the plan of
# that class it is (a setting kept from then still loads; the Plan rows offer only the class's own)
CLASS_ALIASES = {"index": {"developer": "starter"}, "fx": {"developer": "starter", "advanced": "starter"},
                 "crypto": {"developer": "starter", "advanced": "starter"}}


def class_tier(asset: str, name: str, var: str | None = None) -> Tier:
    """An asset class's plan by its name (CLASS_TIERS; the stocks' TIERS), an old name taken as its alias; a
    ConfigError for a name the class has not."""
    plans = CLASS_TIERS.get(asset, TIERS)
    name = CLASS_ALIASES.get(asset, {}).get(name, name)
    if name not in plans:
        raise ConfigError(f"Unknown {var or MASSIVE_CLASS_TIERS.get(asset, 'MASSIVE_TIER')} {name!r}; "
                          f"choose one of {', '.join(plans)}")
    return plans[name]


def tier_for(reach: dict[str, bool]) -> str:
    """The Massive stocks plan (TIERS) a plan probe's reach matches (MassiveSource.plan_reach):
    Advanced has quotes and more than 10 years, Developer trades and 10 years, Starter 5 years,
    the free plan 2."""
    if reach.get("quotes") or reach.get("day_11y") or reach.get("day_21y"):
        return "advanced"
    if reach.get("trades") or reach.get("day_6y"):
        return "developer"
    if reach.get("day_3y") or reach.get("second"):
        return "starter"
    return "free"


# plan_reach's answers, and the plans that have each (tier_for)
REACH = {"day_3y": "stock daily bars 3 years back (Starter and up)",
         "day_6y": "stock daily bars 6 years back (Developer and up)",
         "day_11y": "stock daily bars 11 years back (Advanced)",
         "day_21y": "stock daily bars 21 years back (Advanced)",
         "second": "stock 1-second bars (the paid plans)",
         "trades": "stock trades (Developer and up)",
         "quotes": "stock quotes (Advanced)"}


def index_tier_for(reach: dict, timed: Timing | None = None) -> str | None:
    """The Indices plan I:SPX's snapshot names (MassiveSource.index_reach): refused, or its result not entitled,
    Basic (no snapshot there). Massive's `timeframe` DELAYED is Starter (or Advanced without the exchange agreements
    signed: its data is delayed alike) whatever the stamps say: Massive's own word on the entitlement, while
    `last_updated` may be when the record was refreshed rather than the delayed value's time, so a fresh stamp beside
    DELAYED never makes it real time (one way only). Else how fresh its value is (0.4.1): by its timestamp when that
    decided (`timed`: timing.judge, while the index session is open; it may downgrade a REAL-TIME answer), else by
    the timeframe REAL-TIME: Advanced. Answered with neither deciding (no timeframe said, the market closed or the
    stamp telling nothing), no result or NOT_FOUND: undecided (None; until 0.4.1 an answer without a timeframe was
    Starter, though Advanced answers alike)."""
    said = reach.get("index_snapshot")
    if said in ("NOT_AUTHORIZED", "NOT_ENTITLED"):
        return "free"
    if said is None or said == "NOT_FOUND":
        return None
    if said == "DELAYED":
        return "starter"  # never upgraded by a fresh stamp (see above)
    if timed is not None and timed.decided:
        return "advanced" if timed.verdict == REAL_TIME else "starter"
    if said == "REAL-TIME":
        return "advanced"
    if said == "DELAYED":
        return "starter"
    return None


def fx_tier_for(reach: dict) -> str | None:
    """The Currencies plan: daily bars FX_DEPTH years back served, Starter; else Basic (2 years)."""
    v = reach.get(f"fx_day_{FX_DEPTH}y")
    return None if v is None else "starter" if v else "free"


def crypto_tier_for(reach: dict) -> str | None:
    """Crypto's (Currencies) plan: its trades answered, Starter; refused, Basic."""
    v = reach.get("crypto_trades")
    return None if v is None else "starter" if v else "free"


def future_tier_for(reach: dict) -> str | None:
    """The Futures plan: the snapshot refused, Basic; trades refused, Starter; session bars more than 5 years
    back, Advanced; else Developer (also when the old contract answered nothing: at least Developer)."""
    snap = reach.get("future_snapshot")
    if snap is None:
        return None
    if not snap:
        return "free"
    if not reach.get("future_trades"):
        return "starter"
    return "advanced" if reach.get(f"future_day_{FUTURE_DEPTH}y") else "developer"


# the other classes' probes (MassiveSource's), what each answer means, and the plan each finds
CLASS_REACH = {
    "index_snapshot": "index snapshot, I:SPX (Starter and up; its timeframe: DELAYED Starter, REAL-TIME Advanced)",
    f"fx_day_{FX_DEPTH}y": f"currency daily bars {FX_DEPTH} years back, C:EURUSD (Starter)",
    "crypto_trades": "crypto trades, X:BTCUSD (Starter)",
    "future_snapshot": "futures snapshot, ES (Starter and up)",
    "future_trades": "futures trades, ES (Developer and up)",
    f"future_day_{FUTURE_DEPTH}y": f"futures session bars {FUTURE_DEPTH} years back, ES (Advanced)",
}
CLASS_PROBES = (  # (asset, its plan variable, the source's probe, the finding, the plan's label)
    ("index", "MASSIVE_TIER_INDICES", "index_reach", index_tier_for, "indices"),
    ("fx", "MASSIVE_TIER_CURRENCIES", "fx_reach", fx_tier_for, "currencies"),
    ("crypto", "MASSIVE_TIER_CRYPTO", "crypto_reach", crypto_tier_for, "crypto"),
    ("future", "MASSIVE_TIER_FUTURES", "future_reach", future_tier_for, "futures"),
)
PLAN_NOTE = ("every asset class's plan is probed (stocks 7 requests, indices 1, currencies 1, crypto 1, futures 1 to "
             "3: 11 to 13 a scan), and each found is used where you have not set its variable. A free class is held "
             "to 5 requests a minute, a paid one to none (MASSIVE_RPM caps them all). A class the scan cannot decide "
             "keeps the last scan's finding. Real time or delayed is read from the newest data's timestamps in the "
             "same answers (I:SPX's value, ES's last trade and quote) against the scan's clock, only while that "
             "market's session is open by the app's calendar (holidays and early closes included); for indices "
             "Massive's own timeframe (DELAYED, REAL-TIME) decides when the stamps cannot, and a DELAYED is never "
             "made real time by a fresh stamp. Outside the session an "
             "index plan nothing else decided keeps the last finding, and the hourly sync measures it again once the "
             "session has run long enough (one request). Real time needs Massive's exchange agreements signed in its "
             "dashboard too: without them an index plan answers DELAYED, and the scan finds that; a futures Advanced "
             "plan without the CME agreements is found by its stamps, while the market trades")
# what an undecided class's row says (scan_keeps: the app keeps the last finding)
UNDECIDED = "the last scan's finding stands (yours if you set it; free if there is neither)"
# what a paid futures plan's row adds while its delay is not measured (0.4.0 said "not probed": now it is, by its stamps)
FUTURES_DELAY = ("; its delay is not measured yet (the futures data row): real time (Advanced) needs the CME "
                 "agreements signed in Massive's dashboard, without them the data is delayed though shown as real time")
# How late each measured class's delayed plans publish (0.4.1: Indices Starter 15 minutes, Futures Starter and
# Developer 10; MassivePlugin.delays), the delay its stamps are compared with
MEASURED = {"index": timedelta(minutes=15), "future": timedelta(minutes=10)}
# what a probe's answer carries besides its findings: its newest stamp and when it came (no row of their own)
TIMING_KEYS = frozenset({"index_newest", "future_newest", "future_newest_of", "checked", "server"})
# a class's data row while its market was closed (or open too briefly): `recheck` asks again once it can tell
WAITING_ROW = "waiting for the session"
NEXT_SESSION = ("the next scan during the session decides it: the hourly sync asks again, this class alone (one "
                "request), once the session has run long enough, or the app's start, the weekly scan or Rescan")


def _plan_detail(asset: str, tier: Tier) -> str:
    """What an asset class's plan gives: its history, how fresh, its requests a minute."""
    years = tier.history_years
    history = (f"{years} years of history" if years else
               f"all of Massive's history (since {tier.history_start})" if tier.history_start else "all of Massive's history")
    delay = MassivePlugin.delays.get(tier.name, {}).get(asset)
    rate = f"{tier.requests_per_minute} requests a minute" if tier.requests_per_minute else "no request limit"
    return f"{history}, {delay.describe() if delay else 'end of day'}, {rate}"


@dataclass(frozen=True)
class MassiveSettings:
    """The plugin's own settings (Settings.plugin("massive")): its key, its plans (the stocks plan,
    with the other classes' as the tier's by_asset) and its caps, from the variables the app read."""
    api_key: str | None
    tier: Tier
    base_url: str = ""  # MASSIVE_BASE_URL; empty: Massive's own
    max_requests_per_run: int = 250
    max_requests_per_day: int = 2000

    def __repr__(self) -> str:  # never print the key
        classes = ", ".join(f"{a}={t.name}" for a, t in self.tier.by_asset)
        return (f"MassiveSettings(key={'set' if self.api_key else 'not set'}, tier={self.tier.name}"
                f"{', ' + classes if classes else ''}, caps={self.max_requests_per_run}/{self.max_requests_per_day})")

    def require_api_key(self) -> str:
        if not self.api_key:
            raise ConfigError(f"{KEY} is not set. Set it in your environment or in a .env file (see .env.example).")
        return self.api_key


def _int(variables: Mapping[str, str], name: str) -> int | None:
    raw = (variables.get(name) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as e:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from e
    if value < 0:
        raise ConfigError(f"{name} must not be negative")
    return value


def _own(settings) -> MassiveSettings:
    m = settings.plugin("massive")
    if m is None:
        raise ConfigError("Massive settings missing")
    return m


class MassivePlugin(FeedPlugin):
    """Massive's feed: its plans (one per asset class), its client on its own key and caps, its scan
    of the stocks plan, and its own settings (plugin API 2.0: a FeedPlugin subclass; the record it
    was until 1.4.1 became this class, a field an attribute, a callback a method); what it attaches to
    (2.2: `apis`)."""

    api = "2.2"  # the contract it is written for (the classes; its own settings; its headlines' database; its API's card); its version: the distribution's
    name = "massive"
    title = "Massive"
    about = "stocks, indices, currencies, crypto and futures: 1-second and minute bars, reference data, news"
    order = 0
    assets = frozenset(ASSETS)
    keys = (KeyVar(KEY),)
    signup = KEYS  # the dashboard's API keys page (the card's console link)
    apis = APIS  # Massive's REST API (apis.py), with its headlines'
    plan_vars = ("MASSIVE_TIER", *MASSIVE_CLASS_TIERS.values(), "MASSIVE_MAX_REQUESTS_PER_RUN",
                 "MASSIVE_MAX_REQUESTS_PER_DAY")
    # each class's own plans (CLASS_TIERS): the Plan rows offer only those
    plan_choices = {"MASSIVE_TIER": tuple(TIERS), **{v: tuple(CLASS_TIERS[a]) for a, v in MASSIVE_CLASS_TIERS.items()}}
    plan_note = PLAN_NOTE
    # a scan that leaves one of these out decided nothing about it (its probe failed, or its answers named no
    # plan): the app keeps the last scan's finding for it (liminal-charts' _scan) instead of falling back to free
    scan_keeps = tuple(MASSIVE_CLASS_TIERS.values())
    kind = "consolidated"
    venue_notes = {"crypto": "consolidated across exchanges"}
    # every stock's year of 1-second bars after its minute history (the user, 2026-10-28: "all 7,800");
    # futures at minutes
    bulk_resolution = {"stock": "second", "future": "minute"}
    per_request = {"day": PAGE_LIMIT, "minute": PAGE_LIMIT, "second": PAGE_LIMIT}
    # When each plan publishes (the rows the library's freshness.PLAN_DELAYS held for Massive, declared
    # by the feed itself since 2.0). Observed on Massive, Oct 2026: the free plan's stocks and indices
    # at the end of the day (a session's minute bars appear overnight), its currencies and crypto
    # through the end of the previous UTC day; futures (Basic) 8 hours delayed; the paid stock plans 15
    # minutes delayed (Starter, Developer) or real time (Advanced). Massive's pages, 2026-12-03 (0.4.0):
    # Indices Starter 15 minutes delayed, Advanced real time; Currencies Starter real time; Futures
    # Starter and Developer 10 minutes delayed, Advanced real time (until 0.4.0: 15 minutes for the paid
    # currencies, 8 hours for every futures plan). A row of a plan a class has not (indices Developer,
    # currencies Developer and Advanced) is its alias's (CLASS_ALIASES).
    delays = {
        "free": {"stock": Delay("eod"), "index": Delay("eod"), "fx": Delay("utc_day"), "crypto": Delay("utc_day"),
                 "future": Delay("delay", timedelta(hours=8))},
        "starter": {"stock": Delay("delay", timedelta(minutes=15)), "index": Delay("delay", timedelta(minutes=15)),
                    "fx": Delay("delay"), "crypto": Delay("delay"), "future": Delay("delay", timedelta(minutes=10))},
        "developer": {"stock": Delay("delay", timedelta(minutes=15)), "index": Delay("delay", timedelta(minutes=15)),
                      "fx": Delay("delay"), "crypto": Delay("delay"), "future": Delay("delay", timedelta(minutes=10))},
        "advanced": {"stock": Delay("delay"), "index": Delay("delay"), "fx": Delay("delay"), "crypto": Delay("delay"),
                     "future": Delay("delay")},
    }

    def settings(self, variables: Mapping[str, str]) -> MassiveSettings:
        """The plugin's settings from every variable the app read (the `settings` hook); a value it
        refuses is a ConfigError, which stops the app as any setting's does."""
        tier_name = (variables.get("MASSIVE_TIER") or "").strip().lower() or "free"  # set but empty: the default
        if tier_name not in TIERS:
            raise ConfigError(f"Unknown MASSIVE_TIER {tier_name!r}; choose one of {', '.join(TIERS)}")
        base = TIERS[tier_name]
        tier = base
        rpm = _int(variables, "MASSIVE_RPM")
        if rpm is not None:
            tier = replace(base, requests_per_minute=rpm or None)
        classes = []
        for asset, var in MASSIVE_CLASS_TIERS.items():
            own = class_tier(asset, (variables.get(var) or "").strip().lower() or "free", var)  # set but empty: free
            # its own plan unless it is the stocks plan to the letter (history, rate) as Massive sells it, before
            # MASSIVE_RPM: such a class shares the stocks window, MASSIVE_RPM included (every class free is one
            # window, as before 0.4.0). A class on the same name but another plan (futures Advanced from 2017, not
            # 2003) keeps its own (folded into the stocks plan by its name until 0.4.0)
            if own == replace(base, by_asset=()):
                continue
            if rpm and (own.requests_per_minute is None or own.requests_per_minute > rpm):
                own = replace(own, requests_per_minute=rpm)  # MASSIVE_RPM caps every class's window, never lifts one
            classes.append((asset, own))
        tier = replace(tier, by_asset=tuple(classes))
        per_run = _int(variables, "MASSIVE_MAX_REQUESTS_PER_RUN")
        per_day = _int(variables, "MASSIVE_MAX_REQUESTS_PER_DAY")
        return MassiveSettings(
            api_key=(variables.get(KEY) or "").strip() or None,  # spaces and line breaks around a pasted key taken off
            tier=tier, base_url=(variables.get("MASSIVE_BASE_URL") or "").rstrip("/"),
            max_requests_per_run=250 if per_run is None else per_run,
            max_requests_per_day=2000 if per_day is None else per_day,
        )

    def view(self, base):
        """The app's settings as this feed sees them: its plans (every asset class's) and its caps."""
        m = base.plugin("massive")
        if m is None:
            return base
        return replace(base, tier=m.tier, max_requests_per_run=m.max_requests_per_run,
                       max_requests_per_day=m.max_requests_per_day, origin=base)

    def build(self, settings, request_budget, max_retries: int = 4):
        m = _own(settings)
        key = m.require_api_key()
        client = MassiveClient(
            key,
            base_url=m.base_url or BASE_URL,  # MASSIVE_BASE_URL, else its own
            rate_limiter=limiter("massive", settings, key),
            request_budget=request_budget,
            max_retries=max_retries,
        )
        # Asset classes on another plan keep that plan's rate (the free plan: 5 a minute per class),
        # with the same margin as the feed's own window.
        client.class_limiters = {}
        for a, t in m.tier.by_asset:
            client.class_limiters[a] = RateLimiter(t.requests_per_minute, minute_window(t.requests_per_minute))
            client.class_limiters[a].share(MachineLedger(f"massive:{a}", key))
        return MassiveSource(machine_caps(client, "massive", settings, key))

    def scan(self, source) -> Scanned:
        """Every asset class's plan the key has. Stocks (seven small requests, AAPL's): daily bars 3, 6,
        11 and 21 years back, then the last week's 1-second bars, trades and quotes. Then each other
        class (CLASS_PROBES, 0.4.0): indices I:SPX's snapshot (1), currencies C:EURUSD's daily bars 3
        years back (1), crypto X:BTCUSD's trades (1), futures ES's snapshot, a contract's trades and session
        bars 6 years back (1 to 3, each only when the one before leaves the plan open): 11 to 13 requests.
        A class whose probe failed otherwise than by a refusal is undecided (its row says why; its plan is
        then what you or the last finding set), the others go on; a 429 or a refused key stops the scan."""
        reach = source.plan_reach("AAPL")
        found = tier_for(reach)
        rows = [(REACH.get(k, k), ok, "") for k, ok in reach.items()]
        years = TIERS[found].history_years
        rows.append((f"stocks plan: {found}", True, f"{years} years of history" if years else "all of Massive's history"))
        plan, alike = {"MASSIVE_TIER": found}, {}
        for asset, var, probe, tier_of, label in CLASS_PROBES:
            try:
                said = getattr(source, probe)()
            except (RateLimited, Unauthorized):
                raise  # the server said stop (its window, or the key): the scan ends, as the stocks probes' would
            except SourceError as e:
                rows.append((f"{label} plan: not decided", False, f"its probe failed ({e}); {UNDECIDED}"))
                continue
            rows += [_row(k, v) for k, v in said.items() if k not in TIMING_KEYS]
            timed = _timing(asset, said)
            name = tier_of(said, timed) if asset == "index" else tier_of(said)
            if timed is not None:
                rows.append(_data_row(asset, label, said, timed, name))
            rows.append(_plan_row(asset, var, label, said, timed, name, plan, alike))
        return Scanned(tuple(rows), plan, alike)

    def recheck(self, source, last: Mapping | None) -> Scanned | None:
        """The cheap rescan (0.4.1), asked by the app's hourly sync between its weekly scans (liminal-charts' _scan):
        each class whose data row in the last scan (`last`: the kept scan, Scans.last) says it waited for its
        session, now that the session has run long enough to tell (timing.decidable_from), asked again alone: the
        index snapshot (one request; its plan found again) or the futures snapshot (one request; its delay, the plan
        stands). The last scan with that class's rows replaced and its plan updated, or None when no class is due
        (nothing is asked). A probe failing otherwise than by a refusal leaves the class not measured (no recheck
        again before the next scan)."""
        if not last or not last.get("results"):
            return None
        rows = [tuple(r) for r in last["results"]]
        whats = {r[0] for r in rows}
        plan = {k: str(v) for k, v in (last.get("plan") or {}).items()}
        alike = {k: tuple(v) for k, v in (last.get("alike") or {}).items()}
        now = _clock(source)
        asked = False
        for asset, var, probe, tier_of, label in CLASS_PROBES:
            if asset not in MEASURED or f"{label} data: {WAITING_ROW}" not in whats:
                continue
            if timing.decidable_from(asset, now, MEASURED[asset]) != now:
                continue  # still closed, or open too briefly: a later sync asks
            asked = True
            try:
                said = source.index_reach() if asset == "index" else source.future_reach(snapshot_only=True)
            except (RateLimited, Unauthorized):
                raise
            except SourceError as e:
                new = [(f"{label} data: not measured", False, f"rechecked at the session: its probe failed ({e}); "
                        "the next scan measures it again")]
                rows = _replace(rows, lambda w: w.startswith(f"{label} data:"), new)
                continue
            timed = _timing(asset, said)
            if asset == "index":
                name = tier_of(said, timed)
                new = [_row(k, v) for k, v in said.items() if k not in TIMING_KEYS]
                if timed is not None:
                    new.append(_data_row(asset, label, said, timed, name, rechecked=True))
                found_plan, found_alike = {}, {}
                new.append(_plan_row(asset, var, label, said, timed, name, found_plan, found_alike))
                if name is not None:
                    plan[var] = name
                    alike.pop(var, None)
                    alike.update(found_alike)
                drop = {CLASS_REACH["index_snapshot"]} | ({f"{var}: last finding kept"} if name else set())
                rows = _replace(rows, lambda w: w in drop or w.startswith((f"{label} plan:", f"{label} data:")), new)
            else:
                name = plan.get(var)
                if timed is None:  # the snapshot refused now: the plan changed, the next scan finds it
                    new = [(f"{label} data: not measured", False, "rechecked at the session: the futures snapshot was "
                            "refused (403): the plan has changed; the next scan finds it")]
                else:
                    new = [_data_row(asset, label, said, timed, name, rechecked=True)]
                rows = _replace(rows, lambda w: w.startswith(f"{label} data:"), new)
        if not asked:
            return None
        return Scanned(tuple(rows), plan, {k: v for k, v in alike.items() if k in plan}, dict(last.get("limits") or {}))

    def has_keys(self, settings) -> bool:
        m = settings.plugin("massive")
        return bool(m and m.api_key)

    def serves(self, settings):
        return frozenset(ASSETS) if self.has_keys(settings) else None  # not set up at all without its key

    def markets(self, settings):
        return {"stock": "sip", "index": "index", "fx": "otc", "crypto": "consolidated", "future": "cme"}

    def plan_resolutions(self, tier, asset):
        # 1-second bars on a paid plan of the asset class (the free plan: day and minute bars, 2 years);
        # indices have none on any plan (Massive's pricing, 2026-12-03: index values, not trades)
        if asset == "index" or asset_tier(tier, asset).name == "free":
            return ("day", "minute")
        return ("day", "minute", "second")


REFUSALS = ("NOT_AUTHORIZED", "NOT_ENTITLED", "NOT_FOUND")  # what the index snapshot says when it gives no value


def _clock(source) -> datetime:
    """The scan's clock: the source's (MassiveSource.clock), else this PC's."""
    clock = getattr(source, "clock", None)
    return clock() if callable(clock) else datetime.now(timezone.utc)


def _timing(asset: str, said: Mapping) -> Timing | None:
    """How fresh a measured class's answer shows its data (timing.judge: its newest stamp against when it came, while
    its market is open), or None for a class not measured or an answer with no data (refused)."""
    if asset == "index":
        if said.get("index_snapshot") in (None, *REFUSALS):
            return None
        stamp = said.get("index_newest")
    elif asset == "future":
        if not said.get("future_snapshot"):
            return None
        stamp = said.get("future_newest")
    else:
        return None
    return judge(asset, stamp, said.get("checked"), MEASURED[asset], server=said.get("server"))


def _fresh(asset: str, verdict: str) -> str:
    return "real time" if verdict == REAL_TIME else f"{timing._age(MEASURED[asset])} delayed"


def _data_row(asset: str, label: str, said: Mapping, timed: Timing, name: str | None,
              rechecked: bool = False) -> tuple[str, bool, str]:
    """A measured class's data row: real time or delayed, which signal decided (the timestamps, or for indices
    Massive's timeframe) and when it was measured; or waiting for the session (the next scan in it decides, and
    `recheck` asks), or not measured."""
    again = "rechecked at the session (one request): " if rechecked else ""
    of = said.get("future_newest_of") if asset == "future" else "I:SPX's value (last_updated)"
    measured = timed.why + (f"; {of}" if of and timed.lag is not None else "")
    frame = said.get("index_snapshot") if asset == "index" else None
    frame = frame if frame in ("REAL-TIME", "DELAYED") else None
    frame_says = None if frame is None else REAL_TIME if frame == "REAL-TIME" else DELAYED
    if timed.decided and frame_says == DELAYED and timed.verdict == REAL_TIME:  # one way only: DELAYED stands
        return (f"{label} data: {_fresh(asset, DELAYED)}", True,
                f"{again}Massive's timeframe (DELAYED) decided; the stamp looks real time, kept as delayed (a fresh "
                f"last_updated beside DELAYED may be the record's refresh, not the value's time): {measured}")
    if timed.decided:
        signal = "the timestamps decided"
        if asset == "index":
            signal += ("; Massive's answer named no timeframe" if frame is None else
                       f"; Massive's timeframe ({frame}) agrees" if frame_says == timed.verdict else
                       f"; Massive's timeframe said {frame}, the timestamps win (they may only make it delayed)")
        what = f"{label} data: {_fresh(asset, timed.verdict)}"
        if asset == "future":
            signal += _futures_against_plan(timed.verdict, name)
        return what, True, f"{again}{signal}: {measured}"
    if frame_says is not None:
        return (f"{label} data: {_fresh(asset, frame_says)}", True,
                f"{again}Massive's timeframe ({frame}) decided; the timestamps did not: {measured}")
    if timed.verdict == WAITING:
        rest = NEXT_SESSION + ("; " + UNDECIDED if asset == "index" else "; the plan stands, its delay unmeasured")
        return f"{label} data: {WAITING_ROW}", False, f"{again}{measured}; {rest}"
    rest = UNDECIDED if asset == "index" else "the plan stands; the next scan measures it again"
    return f"{label} data: not measured", False, f"{again}{measured}; {rest}"


def _futures_against_plan(verdict: str, name: str | None) -> str:
    """What a measured futures delay says of the plan found by its history and trades."""
    if name == "advanced" and verdict == DELAYED:
        return ("; delayed on Advanced: the CME agreements are not signed in Massive's dashboard (the plan's delays "
                "say real time: its data comes 10 minutes late until they are)")
    if name in ("starter", "developer") and verdict == REAL_TIME:
        return f"; real time on {name.title()}, a delayed plan (a Business plan's, or Massive's terms changed)"
    return f", as the {name} plan says" if name else ""


def _plan_row(asset: str, var: str, label: str, said: Mapping, timed: Timing | None, name: str | None,
              plan: dict, alike: dict) -> tuple[str, bool, str]:
    """A class's plan row (and its finding into `plan`, `alike`), or its row saying the scan did not decide it."""
    if name is None:
        why = "its answers name no plan"
        if asset == "index" and said.get("index_snapshot") not in (None, *REFUSALS):
            why += " (the snapshot answered: Starter at least; Advanced if it is real time: the indices data row)"
        return f"{label} plan: not decided", False, f"{why}; {UNDECIDED}"
    plan[var] = name
    detail = _plan_detail(asset, CLASS_TIERS[asset][name])
    if asset == "index" and name == "starter":
        alike[var] = ("advanced",)  # Advanced without the exchange agreements answers DELAYED too
        detail += "; or Advanced without Massive's exchange agreements signed (its data is delayed alike)"
    if asset == "future" and name == "developer" and said.get(f"future_day_{FUTURE_DEPTH}y") is None:
        alike[var] = ("advanced",)  # the old contract answered nothing: Developer at least
        detail += f"; at least: the contract of {FUTURE_DEPTH} years back answered nothing"
    if asset == "future" and name != "free":
        detail += (f"; measured {_fresh(asset, timed.verdict)} (the futures data row)" if timed and timed.decided
                   else FUTURES_DELAY)
    return f"{label} plan: {name}", True, detail


def _replace(rows: list, drop, new: list) -> list:
    """`rows` with those whose label `drop` picks replaced by `new`, where the first of them stood (else at the end,
    before the limits row)."""
    at = next((i for i, r in enumerate(rows) if drop(r[0])), None)
    kept = [r for r in rows if not drop(r[0])]
    if at is None:
        at = len(kept) - 1 if kept and kept[-1][0] == "its server's rate limit" else len(kept)
    else:
        at = sum(1 for r in rows[:at] if not drop(r[0]))
    return kept[:at] + list(new) + kept[at:]


def _row(key: str, v) -> tuple[str, bool, str]:
    """A probe's row: what it asked, whether it was served, and what Massive said (refused, nothing, the
    snapshot's timeframe or error)."""
    if isinstance(v, str):
        return CLASS_REACH.get(key, key), v not in REFUSALS, v
    return CLASS_REACH.get(key, key), v is True, ("" if v else "refused (403) or nothing there" if v is False
                                                    else "nothing answered: undecided")


PLUGIN = MassivePlugin()

NEWS_DAYS = 2  # the first read reaches this far back
NEWS_PAGES = 10  # pages of 100 headlines a read follows at most; a longer backlog is kept as a gap for the next reads
NEWS_GAP = "news:massive:gap"  # "from_ms,to_ms": headlines published then that are not read yet


def _gap(kept: str | None) -> tuple[int, int] | None:
    try:
        lo, hi = (int(v) for v in (kept or "").split(","))
    except ValueError:
        return None
    return (lo, hi) if lo <= hi else None


class MassiveHeadlines(PublisherPlugin):
    """Massive's headlines, a publisher in this plugin: read by itself (`read`) on the feed's key and
    limits, into the main database's news."""

    api = MassivePlugin.api  # one plugin: Massive's release and contract (its version: the distribution's)
    apis = APIS  # the feed's card: the news endpoint among its calls, used by these headlines
    name = "massive-news"
    title = "Massive headlines"
    about = "news headlines for the News view and the globe's ticker, on Massive's key and limits"
    order = 300
    kind = "vendor"
    account = "massive"
    part_of = "massive"
    feeds = (Feed("massive-news", "Massive", "Headlines", f"{BASE_URL}/v2/reference/news", "headlines",
                  every_minutes=30, moments=False),)
    policy = Policy(min_minutes=30, per_day=60,
                    terms=f"your Massive plan's terms; one request a read, {NEWS_PAGES} at most when more is new",
                    terms_url="https://massive.com/terms")
    databases = (Database(MAIN, "Massive headlines: the news", shared=True),)  # `read` saves them there

    def read(self, ctx) -> int:
        """Massive's newest headlines (one request, more when over 100 are new; on Massive's limits: its rate
        window, daily cap and kills), into the main database's news for the News view and the globe's ticker.
        Returns how many. Never retried here: a 429 is the account's to answer (RateLimited kills it), anything
        else the reader's to ask again on its schedule.

        The pages are followed down to the newest kept (the review of 2026-11-21, item 26: one page of 100 was
        read and the newest kept then jumped past the rest). At most NEWS_PAGES a read: what a read stops short
        of, at that cap or on an error, is kept as a gap (NEWS_GAP) and read, newest first, once the next reads
        have caught up with what is new."""
        from datetime import datetime, timedelta, timezone

        def at(ms):
            return datetime.fromtimestamp(ms / 1000, timezone.utc)

        source = PLUGIN.build(ctx.settings.for_source("massive"), NEWS_PAGES, max_retries=0)
        source.client.on_request = lambda n: (ctx.store.count_request("massive", now=ctx.now), ctx.count(1))
        newest = ctx.store.latest_news_ms("massive")
        since = at(newest) if newest else ctx.now - timedelta(days=NEWS_DAYS)
        had = gap = _gap(ctx.store.kv_get(NEWS_GAP))
        n, left = 0, NEWS_PAGES
        try:
            for page, more in source.news_pages(since):  # what is new, down to the newest kept
                left -= 1
                n += ctx.store.save_news("massive", page)
                if more and page:  # were it to stop here: from the gap's start (or `since`) to the oldest read
                    gap = (had[0] if had else int(since.timestamp() * 1000), min(r["published_ms"] for r in page))
                elif not more:
                    gap = had
                if not left:
                    break
            if gap == had and had and left:  # caught up: the gap, newest first, with the pages left
                for page, more in source.news_pages(at(had[0]), at(had[1])):
                    left -= 1
                    n += ctx.store.save_news("massive", page)
                    oldest = min((r["published_ms"] for r in page), default=had[1])
                    gap = (had[0], min(oldest, gap[1] - 1000)) if more else None  # a second on at least
                    if not left:
                        break
        finally:
            if gap != had:
                ctx.store.kv_set(NEWS_GAP, f"{gap[0]},{gap[1]}" if gap else "")
        ctx.store.kv_set("news:massive", ctx.now.isoformat())  # the Fetcher's "Headlines" row reads when
        return n


PUBLISHER = MassiveHeadlines()
