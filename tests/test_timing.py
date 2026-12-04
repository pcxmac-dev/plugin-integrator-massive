"""Real time or delayed from the newest data's timestamps (0.4.1; the user, 2026-12-03: "Find a way to compare or look
at time stamps on data"; "If the exchange is open or closed, that's what matters for regular session"). Stand-in
answers carry I:SPX's `last_updated` and ES's last trade, quote and minute stamps; the scan's clock is set by the test.
Nothing is sent: a stand-in session answers by the request's path. The open or closed market is the app's own
calendar (liminal_libs.freshness.CALENDAR: NYSE holidays and early closes, CME's sessions), never hours written here."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import plugin_integrator_massive as massive
from plugin_integrator_massive import PLUGIN, timing
from plugin_integrator_massive.client import MassiveClient, MassiveSource
from plugin_integrator_massive.timing import DELAYED, REAL_TIME, UNDECIDED, WAITING, judge, to_utc

from .conftest import FakeResponse
from .test_class_scan import Answers, crypto, futures, fx, stocks

UTC = timezone.utc
OPEN = datetime(2026, 12, 3, 15, 42, tzinfo=UTC)  # a Thursday, 10:42 ET: the index session and CME's open
SATURDAY = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)
THANKSGIVING = datetime(2026, 11, 26, 15, 42, tzinfo=UTC)  # NYSE closed all day
EARLY_CLOSE = datetime(2026, 11, 27, 18, 30, tzinfo=UTC)  # 13:30 ET the day after: closed since 13:00
CHRISTMAS = datetime(2026, 12, 25, 15, 42, tzinfo=UTC)  # CME closed too
MONDAY = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)  # 10:00 ET


def ns(t: datetime) -> int:
    return int(t.timestamp()) * 10**9 + t.microsecond * 1000


def index_answer(stamp: datetime | None, timeframe: str | None = None, headers: dict | None = None) -> dict:
    row = {"ticker": "I:SPX", "value": 6800.0, "name": "S&P 500", "type": "indices", "market_status": "open"}
    if stamp is not None:
        row["last_updated"] = ns(stamp)
    if timeframe:
        row["timeframe"] = timeframe
    return {"/v3/snapshot/indices": FakeResponse(200, {"status": "OK", "results": [row]}, headers)}


def futures_answer(plan: str, trade: datetime, quote: datetime | None = None, stale: datetime | None = None) -> dict:
    """ES's snapshot for a paid plan: the front contract last traded at `trade` (and quoted at `quote`; its minute in
    milliseconds, as Massive's sample has it), the next one (`stale`) long before."""
    front = {"ticker": "ESZ6", "product_code": "ES", "last_trade": {"price": 6800.25, "size": 1, "last_updated": ns(trade)},
             "last_minute": {"close": 6800.0, "last_updated": int((trade - timedelta(seconds=40)).timestamp() * 1000)}}
    if quote is not None:
        front["last_quote"] = {"bid": 6800.0, "ask": 6800.25, "last_updated": ns(quote)}
    rows = [front]
    if stale is not None:
        rows.insert(0, {"ticker": "ESH7", "product_code": "ES", "last_trade": {"price": 6850, "size": 1, "last_updated": ns(stale)}})
    return {**futures(plan), "/futures/v1/snapshot": FakeResponse(200, {"status": "OK", "results": rows})}


def _source(rules: dict, now: datetime) -> tuple[MassiveSource, Answers]:
    session = Answers(rules)
    src = MassiveSource(MassiveClient("KEY", session=session, sleep=lambda s: None))
    src.clock = lambda: now
    return src, session


def _scan(now: datetime, index_rules: dict, future_rules: dict | None = None):
    rules = {**stocks("advanced"), **index_rules, **fx("starter"), **crypto("starter"), **(future_rules or futures("free"))}
    src, session = _source(rules, now)
    return PLUGIN.scan(src), session


def _rows(found) -> dict[str, tuple[bool, str]]:
    return {what: (ok, detail) for what, ok, detail in found.results}


# -- the comparison itself --------------------------------------------------------------------------------------------
def test_massives_stamps_are_read_in_any_unit():
    t = datetime(2026, 12, 3, 15, 41, 57, 250000, tzinfo=UTC)
    for raw in (ns(t), ns(t) // 1000, ns(t) // 10**6, t.isoformat().replace("+00:00", "Z")):
        assert abs(to_utc(raw) - t) < timedelta(milliseconds=1)
    assert abs(to_utc(int(t.timestamp())) - t) < timedelta(seconds=1)
    assert to_utc(None) is None and to_utc(0) is None and to_utc("soon") is None and to_utc(True) is None


def test_the_delays_compared_are_the_plans_own():
    assert massive.MEASURED["index"] == PLUGIN.delays["starter"]["index"].lag
    assert massive.MEASURED["future"] == PLUGIN.delays["starter"]["future"].lag == PLUGIN.delays["developer"]["future"].lag


@pytest.mark.parametrize("lag, verdict", [(timedelta(seconds=3), REAL_TIME), (timedelta(seconds=110), REAL_TIME),
                                          (timedelta(minutes=15, seconds=2), DELAYED), (timedelta(minutes=12), DELAYED),
                                          (timedelta(minutes=20), DELAYED), (timedelta(minutes=7), UNDECIDED),
                                          (timedelta(minutes=21), UNDECIDED), (timedelta(hours=2), UNDECIDED)])
def test_the_newest_stamps_age_tells_real_time_from_the_plans_delay_only_near_either(lag, verdict):
    t = judge("index", ns(OPEN - lag), OPEN, timedelta(minutes=15))
    assert t.verdict == verdict and t.measured == OPEN and t.lag == lag
    assert "measured 2026-12-03 15:42 UTC (10:42 ET)" in t.why


def test_clock_skew_is_tolerated_within_a_minute_and_refused_beyond():
    assert judge("index", ns(OPEN + timedelta(seconds=30)), OPEN, timedelta(minutes=15)).verdict == REAL_TIME
    ahead = judge("index", ns(OPEN + timedelta(minutes=5)), OPEN, timedelta(minutes=15))
    assert ahead.verdict == UNDECIDED and "ahead of this PC's clock" in ahead.why
    # Massive's Date header: this PC's clock 3 minutes fast, so a real-time stamp would look 3 minutes old
    off = judge("index", ns(OPEN - timedelta(minutes=3)), OPEN, timedelta(minutes=15), server=OPEN - timedelta(minutes=3))
    assert off.verdict == UNDECIDED and "this PC's clock is 3 min ahead of Massive's" in off.why
    near = judge("index", ns(OPEN), OPEN, timedelta(minutes=15), server=OPEN - timedelta(seconds=20))
    assert near.verdict == REAL_TIME


@pytest.mark.parametrize("now, words", [(SATURDAY, "is closed; it opens 2026-12-07 14:30 UTC (09:30 ET)"),
                                        (THANKSGIVING, "is closed (Thanksgiving Day)"),
                                        (EARLY_CLOSE, "is closed; it opens 2026-11-30 14:30 UTC (09:30 ET)"),
                                        (datetime(2026, 12, 3, 14, 35, tzinfo=UTC), "too recently")])
def test_a_closed_index_session_by_the_apps_calendar_decides_nothing(now, words):
    """Closed on a weekend, an NYSE holiday, after an early close (13:00 ET, not the usual 16:00), or open too briefly
    for a 15-minute delay to show: a real-time stamp from the last session would look delayed or stale."""
    t = judge("index", ns(now - timedelta(minutes=15)), now, timedelta(minutes=15))
    assert t.verdict == WAITING and words in t.why


def test_the_index_session_is_the_apps_calendar_with_its_official_closures(monkeypatch):
    """Not hours written here: an unscheduled closure the app's calendar was given (its official overrides) closes it."""
    from liminal_libs import freshness
    from liminal_libs.sessions import MarketCalendar, Overrides

    assert judge("index", ns(OPEN), OPEN, timedelta(minutes=15)).verdict == REAL_TIME
    closed = MarketCalendar(Overrides(us={OPEN.date(): ("closed", None, None)}))
    monkeypatch.setattr(freshness, "CALENDAR", closed)
    assert judge("index", ns(OPEN), OPEN, timedelta(minutes=15)).verdict == WAITING


def test_futures_follow_cmes_sessions():
    d = timedelta(minutes=10)
    assert judge("future", ns(SATURDAY), SATURDAY, d).verdict == WAITING
    assert judge("future", ns(CHRISTMAS), CHRISTMAS, d).verdict == WAITING  # CME closed on Christmas Day
    evening = datetime(2026, 12, 3, 1, 30, tzinfo=UTC)  # 20:30 ET Wednesday: Globex open, the index session not
    assert judge("future", ns(evening - d), evening, d).verdict == DELAYED
    assert judge("index", ns(evening - d), evening, timedelta(minutes=15)).verdict == WAITING
    halt = datetime(2026, 12, 3, 22, 30, tzinfo=UTC)  # 17:30 ET: the daily halt
    assert judge("future", ns(halt), halt, d).verdict == WAITING


# -- indices: the plan from the stamps, Massive's timeframe beside them --------------------------------------------------
def test_a_real_time_index_stamp_is_advanced_without_a_timeframe():
    """Fails if the stamp comparison is undone: an answer naming no timeframe decided nothing (0.4.0 called it
    Starter, though Advanced answers alike)."""
    found, session = _scan(OPEN, index_answer(OPEN - timedelta(seconds=3)))
    assert found.plan["MASSIVE_TIER_INDICES"] == "advanced" and "MASSIVE_TIER_INDICES" not in found.alike
    ok, detail = _rows(found)["indices data: real time"]
    assert ok and detail.startswith("the timestamps decided; Massive's answer named no timeframe: measured "
                                    "2026-12-03 15:42 UTC (10:42 ET)")
    assert "the newest stamp is 3 s old" in detail and "I:SPX's value (last_updated)" in detail
    assert len(session.calls) == 11  # no request more (futures free: its snapshot refused)


def test_an_index_stamp_15_minutes_old_is_starter_whatever_the_timeframe_says():
    """Fails if the stamp comparison is undone: the timeframe says REAL-TIME, the value comes 15 minutes late."""
    found, _ = _scan(OPEN, index_answer(OPEN - timedelta(minutes=15, seconds=2), "REAL-TIME"))
    assert found.plan["MASSIVE_TIER_INDICES"] == "starter" and found.alike["MASSIVE_TIER_INDICES"] == ("advanced",)
    ok, detail = _rows(found)["indices data: 15 min delayed"]
    assert ok and "Massive's timeframe said REAL-TIME, the timestamps win" in detail and "15 min 02 s old" in detail
    found, _ = _scan(OPEN, index_answer(OPEN - timedelta(minutes=15), "DELAYED"))
    assert "Massive's timeframe (DELAYED) agrees" in _rows(found)["indices data: 15 min delayed"][1]
    assert "its data is delayed alike" in _rows(found)["indices plan: starter"][1]


def test_a_fresh_stamp_never_makes_a_delayed_timeframe_real_time():
    """Fails if the stamps may overrule Massive's DELAYED (one way only): a Starter key (or Advanced without the
    exchange agreements) whose last_updated is the record's refresh, seconds old, stays delayed, never Advanced."""
    found, _ = _scan(OPEN, index_answer(OPEN - timedelta(seconds=3), "DELAYED"))
    assert found.plan["MASSIVE_TIER_INDICES"] == "starter" and found.alike["MASSIVE_TIER_INDICES"] == ("advanced",)
    rows = _rows(found)
    assert "indices data: real time" not in rows
    ok, detail = rows["indices data: 15 min delayed"]
    assert ok and detail.startswith("Massive's timeframe (DELAYED) decided; the stamp looks real time, kept as delayed")
    assert "the newest stamp is 3 s old" in detail and "its data is delayed alike" in rows["indices plan: starter"][1]
    assert massive.index_tier_for({"index_snapshot": "DELAYED"},
                                  judge("index", ns(OPEN - timedelta(seconds=3)), OPEN, timedelta(minutes=15))) \
        == "starter"


def test_a_closed_market_leaves_the_index_to_its_timeframe_or_undecided():
    found, _ = _scan(SATURDAY, index_answer(SATURDAY - timedelta(hours=26), "REAL-TIME"))
    assert found.plan["MASSIVE_TIER_INDICES"] == "advanced"  # Massive's timeframe decided
    ok, detail = _rows(found)["indices data: real time"]
    assert ok and detail.startswith("Massive's timeframe (REAL-TIME) decided; the timestamps did not: measured "
                                    "2026-12-05 18:00 UTC (13:00 ET): the US index session")
    found, _ = _scan(SATURDAY, index_answer(SATURDAY - timedelta(hours=26)))  # no timeframe: undecided
    assert "MASSIVE_TIER_INDICES" not in found.plan  # the app keeps the last finding (scan_keeps)
    ok, detail = _rows(found)[f"indices data: {massive.WAITING_ROW}"]
    assert not ok and "is closed; it opens 2026-12-07 14:30 UTC (09:30 ET)" in detail
    assert "the hourly sync asks again, this class alone (one request)" in detail and "finding stands" in detail
    assert "Starter at least" in _rows(found)["indices plan: not decided"][1]


def test_a_stale_or_ambiguous_index_stamp_in_session_decides_nothing():
    for lag in (timedelta(hours=3), timedelta(minutes=7)):
        found, _ = _scan(OPEN, index_answer(OPEN - lag))
        assert "MASSIVE_TIER_INDICES" not in found.plan
        ok, detail = _rows(found)["indices data: not measured"]
        assert not ok and "finding stands" in detail


def test_a_holiday_measures_nothing():
    found, _ = _scan(THANKSGIVING, index_answer(THANKSGIVING - timedelta(minutes=15)))
    assert "MASSIVE_TIER_INDICES" not in found.plan
    assert "(Thanksgiving Day)" in _rows(found)[f"indices data: {massive.WAITING_ROW}"][1]


# -- futures: the delay from the front contract's stamps ------------------------------------------------------------------
def test_the_futures_delay_is_read_from_the_most_recently_traded_contract():
    found, session = _scan(OPEN, index_answer(OPEN), futures_answer("advanced", OPEN - timedelta(seconds=4),
                                                                    quote=OPEN - timedelta(seconds=1),
                                                                    stale=OPEN - timedelta(minutes=40)))
    assert found.plan["MASSIVE_TIER_FUTURES"] == "advanced"
    ok, detail = _rows(found)["futures data: real time"]
    assert ok and "the newest stamp is 1 s old" in detail and "ESZ6 last_quote.last_updated" in detail
    assert detail.startswith("the timestamps decided, as the advanced plan says: measured 2026-12-03 15:42 UTC")
    assert "measured real time (the futures data row)" in _rows(found)["futures plan: advanced"][1]
    assert [p for p, _ in session.calls if p.startswith("/futures/v1/trades/")] == ["/futures/v1/trades/ESZ6"]  # not ESH7
    assert len(session.calls) == 13


def test_a_futures_advanced_key_answering_10_minutes_late_says_the_agreements_are_missing():
    """Fails if the stamp comparison is undone (0.4.0: "its delay is not probed")."""
    found, _ = _scan(OPEN, index_answer(OPEN), futures_answer("advanced", OPEN - timedelta(minutes=10, seconds=5)))
    ok, detail = _rows(found)["futures data: 10 min delayed"]
    assert ok and "delayed on Advanced: the CME agreements are not signed" in detail
    found, _ = _scan(OPEN, index_answer(OPEN), futures_answer("developer", OPEN - timedelta(minutes=10)))
    assert ", as the developer plan says" in _rows(found)["futures data: 10 min delayed"][1]
    found, _ = _scan(SATURDAY, index_answer(SATURDAY), futures_answer("developer", SATURDAY - timedelta(hours=20)))
    ok, detail = _rows(found)[f"futures data: {massive.WAITING_ROW}"]
    assert not ok and "CME Globex's ES session" in detail and "the plan stands" in detail
    assert found.plan["MASSIVE_TIER_FUTURES"] == "developer"  # the plan is history and trades: decided all the same


# -- the recheck at the next session: one request, that class alone ----------------------------------------------------------
def _kept(found, at: str = "2026-12-05T10:00:00-08:00") -> dict:
    return {"at": at, "results": [list(r) for r in found.results] + [["its server's rate limit", True, "x"]],
            "plan": dict(found.plan), "alike": {k: list(v) for k, v in found.alike.items()}, "limits": {"seen": {}}}


def test_an_index_undecided_while_closed_is_rechecked_alone_once_the_session_can_tell():
    found, _ = _scan(SATURDAY, index_answer(SATURDAY - timedelta(hours=26)))
    last = _kept(found)
    last["plan"]["MASSIVE_TIER_INDICES"] = "starter"  # carried over by the app from an earlier scan
    last["results"].insert(-1, ["MASSIVE_TIER_INDICES: last finding kept", True, "starter (the scan of 2026-11-28)"])
    src, session = _source(index_answer(SATURDAY), SATURDAY)
    assert PLUGIN.recheck(src, last) is None and session.calls == []  # still closed: nothing asked
    early = datetime(2026, 12, 7, 14, 40, tzinfo=UTC)  # 09:40 ET: open, too briefly for a 15-minute delay
    src, session = _source(index_answer(early), early)
    assert PLUGIN.recheck(src, last) is None and session.calls == []
    src, session = _source(index_answer(MONDAY - timedelta(seconds=2)), MONDAY)
    again = PLUGIN.recheck(src, last)
    assert session.calls == [("/v3/snapshot/indices", {"ticker.any_of": "I:SPX", "limit": 1})]  # one request
    assert again.plan["MASSIVE_TIER_INDICES"] == "advanced" and "MASSIVE_TIER_INDICES" not in again.alike
    assert {k: v for k, v in again.plan.items() if k != "MASSIVE_TIER_INDICES"} == \
        {k: v for k, v in last["plan"].items() if k != "MASSIVE_TIER_INDICES"}  # the other classes as they were
    rows = _rows(again)
    assert rows["indices data: real time"][1].startswith("rechecked at the session (one request): the timestamps decided")
    assert "2026-12-07 15:00 UTC (10:00 ET)" in rows["indices data: real time"][1]
    assert "indices plan: advanced" in rows and "indices plan: not decided" not in rows
    assert f"indices data: {massive.WAITING_ROW}" not in rows and "MASSIVE_TIER_INDICES: last finding kept" not in rows
    whats = [r[0] for r in again.results]
    assert whats[-1] == "its server's rate limit" and whats.index("indices plan: advanced") < whats.index("currencies plan: starter")
    assert again.limits == {"seen": {}}
    src, session = _source({}, MONDAY)
    assert PLUGIN.recheck(src, _kept(again)) is None and session.calls == []  # decided: never asked again


def test_a_recheck_that_still_cannot_tell_keeps_the_finding_and_asks_no_more():
    found, _ = _scan(SATURDAY, index_answer(SATURDAY - timedelta(hours=26)))
    last = _kept(found)
    last["plan"]["MASSIVE_TIER_INDICES"] = "advanced"
    src, _ = _source(index_answer(MONDAY - timedelta(hours=3)), MONDAY)  # a stale value in session
    again = PLUGIN.recheck(src, last)
    assert again.plan["MASSIVE_TIER_INDICES"] == "advanced"  # the last finding stands
    assert "indices data: not measured" in _rows(again)
    src, session = _source({}, MONDAY + timedelta(hours=1))
    assert PLUGIN.recheck(src, _kept(again)) is None and session.calls == []


def test_a_failing_recheck_is_not_asked_again_before_the_next_scan():
    found, _ = _scan(SATURDAY, index_answer(SATURDAY - timedelta(hours=26)))
    session = Answers({"/v3/snapshot/indices": FakeResponse(500, {"status": "ERROR", "message": "internal"})})
    src = MassiveSource(MassiveClient("KEY", session=session, sleep=lambda s: None, max_retries=0))
    src.clock = lambda: MONDAY
    again = PLUGIN.recheck(src, _kept(found))
    ok, detail = _rows(again)["indices data: not measured"]
    assert not ok and "its probe failed" in detail
    assert PLUGIN.recheck(src, _kept(again)) is None


def test_the_futures_delay_waiting_for_cme_is_rechecked_by_its_snapshot_alone():
    found, _ = _scan(SATURDAY, index_answer(SATURDAY, "REAL-TIME"), futures_answer("advanced", SATURDAY - timedelta(hours=20)))
    last = _kept(found)
    sunday_night = datetime(2026, 12, 7, 0, 30, tzinfo=UTC)  # 19:30 ET Sunday: Globex open since 18:00
    src, session = _source(futures_answer("advanced", sunday_night - timedelta(minutes=10)), sunday_night)
    again = PLUGIN.recheck(src, last)
    assert session.calls == [("/futures/v1/snapshot", {"ticker.any_of": "ESZ6,ESZ26,ESH7,ESH27", "limit": 4})]
    assert again.plan == last["plan"]
    ok, detail = _rows(again)["futures data: 10 min delayed"]
    assert ok and "CME agreements are not signed" in detail and detail.startswith("rechecked at the session")
    assert f"futures data: {massive.WAITING_ROW}" not in _rows(again)
