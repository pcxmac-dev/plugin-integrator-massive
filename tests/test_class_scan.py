"""Every asset class's plan found by the scan (0.4.0; the user, 2026-12-03: "the scan check them all"): each class's
probes answered by stand-ins for every plan Massive sells it (nothing is sent: a session answers by the request's
path), what each answer means, how many requests a scan costs, and that what the scan finds reaches the plans the
fetching runs on (its limiter, its history, its delays) wherever the user has not set the class's plan."""
from __future__ import annotations

from datetime import date, timedelta
from urllib.parse import urlparse

import pytest

import plugin_integrator_massive as massive
from liminal_libs import freshness, sourcing
from liminal_libs.collector import history_floor
from liminal_libs.config import ConfigError, asset_tier, load_settings
from liminal_libs.errors import RateLimited
from liminal_libs.sources import build_source, registry
from plugin_integrator_massive import CLASS_TIERS, PLUGIN, TIERS
from plugin_integrator_massive.client import MassiveClient, MassiveSource, asset_class, front_contract

from .conftest import FakeResponse

TODAY = date(2026, 12, 3)
REFUSED = {"status": "NOT_AUTHORIZED", "message": "You are not entitled to this data. Please upgrade your plan."}
TIMEFRAME = {"status": "NOT_AUTHORIZED", "message": "Your plan doesn't include this data timeframe."}
BAR = {"status": "OK", "results": [{"t": 1, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]}
SESSION_BAR = {"status": "OK", "results": [{"window_start": 1_600_000_000_000_000_000, "session_end_date": "2020-12-04",
                                            "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}]}


class Answers:
    """A stand-in session answering each request by its path (the first rule whose prefix it starts with), and
    recording every request: nothing is sent."""

    def __init__(self, rules: dict[str, FakeResponse | Exception]):
        self.rules = rules
        self.calls: list[tuple[str, dict | None]] = []

    def get(self, url, params=None, headers=None, timeout=None):
        path = urlparse(url).path
        self.calls.append((path, dict(params or {})))
        for prefix, answer in self.rules.items():
            if path.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f"no stand-in answer for {path}")


def stocks(plan: str = "free") -> dict:
    """The seven stocks probes' answers for a stocks plan (free: every probe refused)."""
    ok = FakeResponse(200, BAR)
    no = FakeResponse(403, TIMEFRAME)
    if plan == "free":
        return {"/v2/aggs/ticker/AAPL/": no, "/v3/trades/AAPL": no, "/v3/quotes/AAPL": no}
    return {"/v2/aggs/ticker/AAPL/": ok, "/v3/trades/AAPL": ok, "/v3/quotes/AAPL": ok}  # Advanced


def index(said: str | None) -> dict:
    if said == "403":
        return {"/v3/snapshot/indices": FakeResponse(403, REFUSED)}
    if said in ("NOT_ENTITLED", "NOT_FOUND"):
        return {"/v3/snapshot/indices": FakeResponse(200, {"status": "OK", "results": [
            {"ticker": "I:SPX", "error": said, "message": "Not entitled to this ticker."}]})}
    rows = [] if said is None else [{"ticker": "I:SPX", "value": 6800.0, "timeframe": said}]
    return {"/v3/snapshot/indices": FakeResponse(200, {"status": "OK", "results": rows})}


def fx(plan: str) -> dict:
    return {"/v2/aggs/ticker/C:EURUSD/": FakeResponse(200, BAR) if plan == "starter" else FakeResponse(403, TIMEFRAME)}


def crypto(plan: str) -> dict:
    return {"/v3/trades/X:BTCUSD": FakeResponse(200, {"status": "OK", "results": [{"price": 1}]}) if plan == "starter"
            else FakeResponse(403, REFUSED)}


def futures(plan: str, old: str = "data") -> dict:
    """Futures' answers for a plan: Basic refuses the snapshot, Starter the trades, Developer the session bars more
    than 5 years back (old="empty": the old contract answers nothing)."""
    snap = FakeResponse(200, {"status": "OK", "results": [{"ticker": "ESZ6", "product_code": "ES"}]})
    if plan == "free":
        return {"/futures/v1/snapshot": FakeResponse(403, REFUSED)}
    rules = {"/futures/v1/snapshot": snap}
    rules["/futures/v1/trades/"] = FakeResponse(403, REFUSED) if plan == "starter" else FakeResponse(200, {"results": [{}]})
    if plan == "developer":
        rules["/futures/v1/aggs/"] = FakeResponse(403, TIMEFRAME)
    elif plan == "advanced":
        rules["/futures/v1/aggs/"] = FakeResponse(200, SESSION_BAR if old == "data" else {"status": "OK", "results": []})
    return rules


def _source(rules: dict) -> tuple[MassiveSource, Answers]:
    session = Answers(rules)
    return MassiveSource(MassiveClient("KEY", session=session, sleep=lambda s: None)), session


def _scan(**plans) -> tuple:
    rules = {**stocks(plans.get("stocks", "free")), **index(plans.get("index", "403")), **fx(plans.get("fx", "free")),
             **crypto(plans.get("crypto", "free")), **futures(plans.get("future", "free"), plans.get("old", "data"))}
    src, session = _source(rules)
    return PLUGIN.scan(src), session


def _rows(found) -> dict[str, tuple[bool, str]]:
    return {what: (ok, detail) for what, ok, detail in found.results}


# -- each class's probes, one request each ---------------------------------------------------------------------------
@pytest.mark.parametrize("said, plan", [("403", "free"), ("NOT_ENTITLED", "free"), ("DELAYED", "starter"),
                                        ("REAL-TIME", "advanced"), ("OK", None)])
def test_the_index_snapshot_names_the_indices_plan(said, plan):
    src, session = _source(index(said))
    reach = src.index_reach()
    assert massive.index_tier_for(reach) == plan
    assert session.calls == [("/v3/snapshot/indices", {"ticker.any_of": "I:SPX", "limit": 1})] and src.requests_made == 1


@pytest.mark.parametrize("said", ["NOT_FOUND", None])
def test_an_index_snapshot_naming_nothing_is_undecided(said):
    src, _ = _source(index(said))
    assert massive.index_tier_for(src.index_reach()) is None


@pytest.mark.parametrize("plan", ["free", "starter"])
def test_currency_bars_three_years_back_name_the_currencies_plan(plan):
    src, session = _source(fx(plan))
    reach = src.fx_reach(today=TODAY)
    assert reach == {"fx_day_3y": plan == "starter"} and massive.fx_tier_for(reach) == plan
    (path, params), = session.calls
    start = TODAY - timedelta(days=round(3 * 365.25))
    assert path == f"/v2/aggs/ticker/C:EURUSD/range/1/day/{start}/{start + timedelta(days=7)}" and params["limit"] == 1


def test_currency_bars_answered_empty_are_the_free_plan():
    src, _ = _source({"/v2/aggs/ticker/C:EURUSD/": FakeResponse(200, {"status": "OK", "results": []})})
    assert massive.fx_tier_for(src.fx_reach(today=TODAY)) == "free"


@pytest.mark.parametrize("plan", ["free", "starter"])
def test_crypto_trades_name_the_crypto_plan(plan):
    src, session = _source(crypto(plan))
    reach = src.crypto_reach()
    assert reach == {"crypto_trades": plan == "starter"} and massive.crypto_tier_for(reach) == plan
    assert session.calls == [("/v3/trades/X:BTCUSD", {"limit": 1})]


@pytest.mark.parametrize("plan, asked", [("free", 1), ("starter", 2), ("developer", 3), ("advanced", 3)])
def test_futures_probes_name_the_futures_plan_asking_only_what_is_still_open(plan, asked):
    src, session = _source(futures(plan))
    reach = src.future_reach(today=TODAY)
    assert massive.future_tier_for(reach) == plan
    assert len(session.calls) == asked == src.requests_made  # a refusal settles it: nothing more is asked
    # the front contract and the next, both spellings (0.4.1: by product alone, a back month came first)
    assert session.calls[0] == ("/futures/v1/snapshot", {"ticker.any_of": "ESZ6,ESZ26,ESH7,ESH27", "limit": 4})
    if asked >= 2:
        assert session.calls[1] == ("/futures/v1/trades/ESZ6", {"limit": 1})  # the contract the snapshot named
    if asked == 3:
        path, params = session.calls[2]
        then = TODAY - timedelta(days=round(6 * 365.25))
        assert path == "/futures/v1/aggs/ESZ0" and params["limit"] == 1 and params["resolution"] == "1session"
        assert params["window_start.gte"] == str(then - timedelta(days=1))  # 2020-12-02's session and the week after


def test_an_old_futures_contract_answering_nothing_is_developer_at_least_never_a_refusal():
    src, _ = _source(futures("advanced", old="empty"))
    reach = src.future_reach(today=TODAY)
    assert reach["future_day_6y"] is None and massive.future_tier_for(reach) == "developer"


def test_the_futures_contracts_are_spelled_as_massive_spells_them():
    assert front_contract("ES", TODAY) == "ESZ6" and front_contract("ES", date(2020, 12, 2)) == "ESZ0"
    assert front_contract("ES", date(2020, 12, 12)) == "ESH1"  # a week before December's roll: March
    assert front_contract("ES", date(2021, 1, 5), digits=2) == "ESH21"
    src, session = _source({**futures("advanced"), "/futures/v1/snapshot": FakeResponse(200, {"results": [{"ticker": "ESZ26"}]})})
    src.future_reach(today=TODAY)
    assert [p for p, _ in session.calls[1:]] == ["/futures/v1/trades/ESZ26", "/futures/v1/aggs/ESZ20"]  # two digits alike
    src, session = _source({**futures("developer"), "/futures/v1/snapshot": FakeResponse(200, {"results": []})})
    src.future_reach(today=TODAY)
    assert session.calls[1][0] == "/futures/v1/trades/ESZ6"  # the snapshot named none: the front one by the calendar


def test_each_probe_goes_through_its_own_classes_window():
    assert asset_class("https://api.massive.com/v3/snapshot/indices") == "index"
    assert asset_class("https://api.massive.com/v2/aggs/ticker/C:EURUSD/range/1/day/a/b") == "fx"
    assert asset_class("https://api.massive.com/v3/trades/X:BTCUSD") == "crypto"
    for path in ("/futures/v1/snapshot", "/futures/v1/trades/ESZ6", "/futures/v1/aggs/ESZ0"):
        assert asset_class(f"https://api.massive.com{path}") == "future"


# -- the scan: every class, its rows, its plan ----------------------------------------------------------------------------
def test_a_scan_of_every_class_finds_each_plan_in_11_to_13_requests():
    found, session = _scan(stocks="advanced", index="DELAYED", fx="starter", crypto="starter", future="advanced")
    assert found.plan == {"MASSIVE_TIER": "advanced", "MASSIVE_TIER_INDICES": "starter", "MASSIVE_TIER_CURRENCIES": "starter",
                          "MASSIVE_TIER_CRYPTO": "starter", "MASSIVE_TIER_FUTURES": "advanced"}
    assert len(session.calls) == 13  # the first page alone each, of one row (the futures snapshot: its 4 contracts)
    assert all(p.get("limit") == (4 if path == "/futures/v1/snapshot" else 1) for path, p in session.calls)
    assert found.alike == {"MASSIVE_TIER_INDICES": ("advanced",)}  # DELAYED: Advanced without its agreements, too
    rows = _rows(found)
    assert rows["indices plan: starter"][0] and "15 min delayed" in rows["indices plan: starter"][1]
    assert rows["futures plan: advanced"][0] is True
    assert rows["futures plan: advanced"][1].startswith("all of Massive's history (since 2017-04-03), real time, no request limit")
    assert rows["currencies plan: starter"][1].startswith("all of Massive's history (since 2009-09-25), real time")
    assert rows["index snapshot, I:SPX (Starter and up; its timeframe: DELAYED Starter, REAL-TIME Advanced)"] == (True, "DELAYED")
    free, session = _scan()  # every class free: the fewest requests
    assert len(session.calls) == 11 and set(free.plan.values()) == {"free"} and len(free.plan) == 5
    assert free.results[-1] == ("futures plan: free", True, "2 years of history, 8 h delayed, 5 requests a minute")


@pytest.mark.parametrize("asset, var, kw", [("index", "MASSIVE_TIER_INDICES", {"index": "403"}),
                                            ("fx", "MASSIVE_TIER_CURRENCIES", {"fx": "free"}),
                                            ("crypto", "MASSIVE_TIER_CRYPTO", {"crypto": "free"}),
                                            ("future", "MASSIVE_TIER_FUTURES", {"future": "free"})])
def test_a_403_on_a_class_is_its_free_plan_and_the_others_are_found_still(asset, var, kw):
    paid = {"stocks": "advanced", "index": "REAL-TIME", "fx": "starter", "crypto": "starter", "future": "developer"}
    found, _ = _scan(**{**paid, **kw})
    assert found.plan[var] == "free"
    others = {v: found.plan[v] for v in massive.MASSIVE_CLASS_TIERS.values() if v != var}
    assert "free" not in others.values()


def test_a_class_whose_probe_fails_is_undecided_and_a_429_stops_the_scan():
    rules = {**stocks(), **index("REAL-TIME"), **fx("starter"), **crypto("starter"),
             "/futures/v1/snapshot": FakeResponse(500, {"status": "ERROR", "message": "internal"})}
    found = PLUGIN.scan(_source(rules)[0])
    assert "MASSIVE_TIER_FUTURES" not in found.plan and found.plan["MASSIVE_TIER_INDICES"] == "advanced"
    ok, detail = _rows(found)["futures plan: not decided"]
    assert ok is False and "its probe failed" in detail
    found = PLUGIN.scan(_source({**stocks(), **index("NOT_FOUND"), **fx("free"), **crypto("free"), **futures("free")})[0])
    assert "MASSIVE_TIER_INDICES" not in found.plan and _rows(found)["indices plan: not decided"][0] is False
    rules["/futures/v1/snapshot"] = FakeResponse(429, {"status": "ERROR", "message": "too many"})
    with pytest.raises(RateLimited):
        PLUGIN.scan(MassiveSource(MassiveClient("KEY", session=Answers(rules), sleep=lambda s: None, max_retries=0)))


def test_an_old_contract_answering_nothing_says_so_and_names_advanced_alike():
    found, _ = _scan(future="advanced", old="empty")
    assert found.plan["MASSIVE_TIER_FUTURES"] == "developer" and found.alike["MASSIVE_TIER_FUTURES"] == ("advanced",)
    assert "answered nothing" in _rows(found)["futures plan: developer"][1]


# -- what the scan finds reaches the plans fetching runs on --------------------------------------------------------------
def _found_plans(**plans) -> dict[str, str]:
    """The plan variables a scan found as every command applies them: run_scan's (its own variables only), kept
    and read back as the app's Scans.plans reads the last scans."""
    rules = {**stocks(plans.get("stocks", "free")), **index(plans.get("index", "403")), **fx(plans.get("fx", "free")),
             **crypto(plans.get("crypto", "free")), **futures(plans.get("future", "free"))}
    registry.reload()
    found = registry.providers()["massive"].run_scan(_source(rules)[0])
    return sourcing.Scans.plans({"massive": {"plan": dict(found.plan)}})


def test_a_class_found_paid_lifts_its_5_a_minute_hold_and_reaches_back_as_its_plan_does():
    """Fails if a class's scan result is ignored: the scan's finding is what the next run's client, history and
    delays are built from (Scans.apply -> with_detected -> MassivePlugin.settings -> build)."""
    plans = _found_plans(stocks="advanced", index="DELAYED", fx="starter", crypto="free", future="advanced")
    assert plans["MASSIVE_TIER_FUTURES"] == "advanced" and plans["MASSIVE_TIER_INDICES"] == "starter"
    s = load_settings(env={"MASSIVE_API_KEY": "k"}, env_file=None).with_detected(plans)
    assert s.detected == plans
    src = build_source("massive", s, request_budget=1)
    lim = src.client.class_limiters
    assert lim["future"].max_calls is None and lim["index"].max_calls is None and lim["fx"].max_calls is None
    assert lim["crypto"].max_calls == 5  # crypto still free: its own window of 5 a minute
    tier = s.for_source("massive").tier
    assert history_floor(tier, TODAY, "future") == date(2017, 4, 3)  # futures Advanced: since Massive's first record
    assert history_floor(tier, TODAY, "fx") == date(2009, 9, 25)
    registry.reload()
    assert freshness.plan_delay(tier, "future").describe() == "real time"
    assert freshness.plan_delay(tier, "index").lag == timedelta(minutes=15)
    assert PLUGIN.plan_resolutions(tier, "future") == ("day", "minute", "second")
    assert PLUGIN.plan_resolutions(tier, "index") == ("day", "minute")  # no index second bars on any plan
    rows = {v["name"]: v for v in PLUGIN.plan_state(s)}
    assert rows["MASSIVE_TIER_FUTURES"]["origin"] == "scan" and rows["MASSIVE_TIER_FUTURES"]["value"] == "advanced"


def test_a_class_plan_you_set_wins_over_the_scan():
    plans = _found_plans(stocks="advanced", future="developer", index="REAL-TIME")
    s = load_settings(env={"MASSIVE_API_KEY": "k", "MASSIVE_TIER_FUTURES": "starter"}, env_file=None).with_detected(plans)
    tier = s.for_source("massive").tier
    assert asset_tier(tier, "future") == CLASS_TIERS["future"]["starter"]  # yours
    assert asset_tier(tier, "index").name == "advanced"  # the scan's, where you set none
    rows = {v["name"]: v for v in PLUGIN.plan_state(s)}
    assert (rows["MASSIVE_TIER_FUTURES"]["origin"], rows["MASSIVE_TIER_FUTURES"]["value"]) == ("you", "starter")
    assert rows["MASSIVE_TIER_INDICES"]["origin"] == "scan"
    assert build_source("massive", s, request_budget=1).client.class_limiters["future"].max_calls is None


# -- each class's own plans ---------------------------------------------------------------------------------------------
def test_each_class_has_massives_own_plans_and_an_old_name_still_loads():
    assert PLUGIN.plan_choices["MASSIVE_TIER_INDICES"] == ("free", "starter", "advanced")
    assert PLUGIN.plan_choices["MASSIVE_TIER_CURRENCIES"] == PLUGIN.plan_choices["MASSIVE_TIER_CRYPTO"] == ("free", "starter")
    assert PLUGIN.plan_choices["MASSIVE_TIER_FUTURES"] == PLUGIN.plan_choices["MASSIVE_TIER"] == tuple(TIERS)
    f = CLASS_TIERS["future"]
    assert (f["starter"].history_years, f["developer"].history_years, f["advanced"].history_start) == (2, 5, date(2017, 4, 3))
    old = PLUGIN.settings({"MASSIVE_TIER_INDICES": "developer", "MASSIVE_TIER_CRYPTO": "advanced"}).tier
    assert asset_tier(old, "index").name == "starter" and asset_tier(old, "crypto").name == "starter"  # their aliases
    with pytest.raises(ConfigError, match="MASSIVE_TIER_FUTURES"):
        PLUGIN.settings({"MASSIVE_TIER_FUTURES": "gold"})


def test_a_class_on_the_stocks_plans_name_keeps_its_own_plan():
    """Until 0.4.0 a class on the same name as the stocks plan was folded into it: futures on Advanced got the
    stocks' history from 2003 and no window of their own."""
    tier = PLUGIN.settings({"MASSIVE_TIER": "advanced", "MASSIVE_TIER_FUTURES": "advanced"}).tier
    assert asset_tier(tier, "future").history_start == date(2017, 4, 3) and asset_tier(tier, "stock").history_start == date(2003, 9, 10)
    free = PLUGIN.settings({}).tier
    assert free.by_asset == ()  # every class free, the stocks plan to the letter: one window, as before
    assert dict(PLUGIN.settings({"MASSIVE_TIER": "starter"}).tier.by_asset) == {
        "index": TIERS["free"], "fx": TIERS["free"], "crypto": TIERS["free"], "future": TIERS["free"]}
    assert PLUGIN.settings({"MASSIVE_TIER": "starter", "MASSIVE_TIER_INDICES": "starter"}).tier.by_asset[0][0] == "fx"


def test_massive_rpm_still_caps_every_class_and_never_lifts_a_free_one():
    """The review of 0.4.0: the folding compared each class with the stocks plan after MASSIVE_RPM had changed its
    rate, so with MASSIVE_RPM set no class was ever folded and each free class got its own window of 5 (3 a minute
    asked, up to 23 sent), and a paid class none at all. A class on the stocks plan to the letter shares its window,
    MASSIVE_RPM included; any other class's window is capped by MASSIVE_RPM, never raised."""
    low = PLUGIN.settings({"MASSIVE_RPM": "3"}).tier
    assert low.by_asset == () and low.requests_per_minute == 3  # every class free: one window of 3, as before 0.4.0
    lim = build_source("massive", load_settings(env={"MASSIVE_API_KEY": "k", "MASSIVE_RPM": "3"}, env_file=None),
                       request_budget=1).client.class_limiters
    assert lim == {}  # no class window of its own: every request through the one of 3
    paid = PLUGIN.settings({"MASSIVE_TIER": "advanced", "MASSIVE_RPM": "100", "MASSIVE_TIER_FUTURES": "advanced"}).tier
    assert asset_tier(paid, "future").requests_per_minute == 100  # capped as before 0.4.0, not unlimited
    assert asset_tier(paid, "future").history_start == date(2017, 4, 3)  # still its own plan
    assert asset_tier(paid, "index").requests_per_minute == 5  # a free class is never raised by MASSIVE_RPM
    unlimited = PLUGIN.settings({"MASSIVE_TIER": "advanced", "MASSIVE_RPM": "0", "MASSIVE_TIER_FUTURES": "developer"}).tier
    assert asset_tier(unlimited, "index").requests_per_minute == 5 and asset_tier(unlimited, "future").requests_per_minute is None
    folded = PLUGIN.settings({"MASSIVE_TIER": "starter", "MASSIVE_RPM": "50", "MASSIVE_TIER_INDICES": "starter"}).tier
    assert "index" not in dict(folded.by_asset) and asset_tier(folded, "index").requests_per_minute == 50  # the stocks window
    assert asset_tier(folded, "fx").requests_per_minute == 5


def test_an_undecided_class_says_the_last_finding_stands_and_the_plugin_lets_it():
    """A class whose probe fails or names no plan is left out of the scan's plan; the plugin names its classes in
    `scan_keeps`, so the app keeps the last finding for it (liminal-charts' _scan) rather than falling back to free,
    and the row says so (it said "the plan stays as set", which was not so)."""
    assert PLUGIN.scan_keeps == tuple(massive.MASSIVE_CLASS_TIERS.values())
    assert "MASSIVE_TIER" not in PLUGIN.scan_keeps and set(PLUGIN.scan_keeps) <= set(PLUGIN.plan_vars)
    rules = {**stocks(), **index(None), **fx("free"), **crypto("free"),
             "/futures/v1/snapshot": FakeResponse(500, {"status": "ERROR", "message": "internal"})}
    found = PLUGIN.scan(MassiveSource(MassiveClient("KEY", session=Answers(rules), sleep=lambda s: None, max_retries=0)))
    rows = _rows(found)
    for label in ("futures", "indices"):
        ok, detail = rows[f"{label} plan: not decided"]
        assert ok is False and "last scan's finding stands" in detail and "stays as set" not in detail


def test_a_paid_futures_plan_whose_delay_was_not_measured_says_so():
    """The futures plan is found by history and trades; how fresh its data is, by its snapshot's stamps while CME
    trades (0.4.1, test_timing.py). Answers without stamps measure nothing, and the plan row says its delay is not
    measured yet (0.4.0: "not probed")."""
    for plan in ("starter", "developer", "advanced"):
        found, _ = _scan(future=plan)
        assert "delay is not measured yet" in _rows(found)[f"futures plan: {plan}"][1]
    found, _ = _scan(future="free")
    assert "not measured" not in _rows(found)["futures plan: free"][1]
    found, _ = _scan(index="DELAYED")
    assert "not measured" not in _rows(found)["indices plan: starter"][1]
    note = massive.PLAN_NOTE
    assert "index plan answers DELAYED, and the scan finds that" in note
    assert "timestamps" in note and "futures Advanced plan without the CME agreements is found by its stamps" in note
