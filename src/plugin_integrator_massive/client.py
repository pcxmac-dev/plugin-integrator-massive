"""Massive's client (massive.com, formerly Polygon.io): its REST API, on the app's HTTP client
(the app's sources/http.py) with Massive's key, pagination and per-class windows."""
from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any, Callable, Iterator
from urllib.parse import unquote, urlparse

import requests

from liminal_libs.errors import NotEntitled, SourceError
from liminal_libs.models import Exchange, Instrument, country, instrument_class
from liminal_libs.sources.registry import RateLimiter  # the limiter the contract's clients take
from liminal_libs.sources.base import DataSource
from liminal_libs.sources.http import HttpClient

TIMESPANS = ("second", "minute", "hour", "day", "week", "month", "quarter", "year")
PAGE_LIMIT = 50000
# One query's pages, and the rows kept from one page, apart from the run's request budget. A year of
# one stock's 1-second bars is about 118 pages of PAGE_LIMIT (a session is 6.5 hours); ten years, the
# developer plan's stock history, is about 1,180. Minute bars since 2003-09-10 are about 50 pages.
# 2000 covers that ten-year pull and still stops a next_url that keeps changing, short of an uncapped
# run. A repeated next_url stops on the second call. One page holds at most PAGE_LIMIT rows; a larger
# page is not kept.
MAX_PAGES = 2000
MAX_ROWS = PAGE_LIMIT
BASE_URL = "https://api.massive.com"


def _stop(path: str, fetched: int, max_pages: int | None) -> None:
    """Refuse another page once this query is past its ceiling. The first page is always asked for.
    `max_pages` is the caller's own expected length (listings, futures products). MAX_PAGES applies
    even when the caller set none, and it is not the run's request budget."""
    if not fetched:
        return
    if max_pages is not None and fetched >= max_pages:
        raise SourceError(0, f"{path}: more than {max_pages} pages; stopped (the list is longer than expected)")
    if fetched >= MAX_PAGES:
        raise SourceError(0, f"Massive pages at {path} stopped at {MAX_PAGES}; the result is incomplete")


def _page_rows(path: str, data: dict):
    """The page's results. More than MAX_ROWS is an incomplete result and is not kept."""
    rows = data.get("results") or []
    if isinstance(rows, list) and len(rows) > MAX_ROWS:
        raise SourceError(0, f"Massive rows at {path} stopped at {MAX_ROWS}; the result is incomplete")
    return rows


def _follow(path: str, nxt, seen: set[str]) -> str | None:
    """The next_url to follow, or None when this page is the last. A link already seen, or one that
    is not text, is an incomplete result: the same page would be fetched again."""
    if not nxt:
        return None
    if not isinstance(nxt, str):
        raise SourceError(0, f"Massive next_url at {path} is not a string; the result is incomplete")
    if nxt in seen:
        raise SourceError(0, f"Massive next_url at {path} repeated; the result is incomplete")
    seen.add(nxt)
    return nxt


class MassiveClient(HttpClient):
    """Massive's REST API: its key (a bearer token), its asset classes' windows (asset_class) and
    its pagination (next_url)."""

    def __init__(self, api_key: str, base_url: str = BASE_URL, rate_limiter: RateLimiter | None = None,
                 session: requests.Session | None = None, max_retries: int = 4, timeout: float = 30.0,
                 sleep: Callable[[float], None] = time.sleep, request_budget: int | None = None):
        super().__init__(base_url, {"Authorization": f"Bearer {api_key}"}, rate_limiter=rate_limiter,
                         session=session, max_retries=max_retries, timeout=timeout, sleep=sleep,
                         request_budget=request_budget)
        self.class_of = asset_class

    def pages(self, path: str, params: dict[str, Any] | None = None, max_pages: int | None = None) -> Iterator[list[dict]]:
        """Yield each page of results, following next_url links.

        A next_url already followed, more pages than MAX_PAGES, or a page of more than MAX_ROWS rows
        is an incomplete result. Those bounds are not the request budget: a repeated link is the same
        page again, and it stops here instead of spending the run's cap on it. With `max_pages`, a
        list longer than expected still stops before that."""
        seen: set[str] = set()
        url: str | None = path
        query = params
        fetched = 0
        while url:
            _stop(path, fetched, max_pages)
            data = self.get(url, query)
            fetched += 1
            query = None
            rows = _page_rows(path, data)
            url = _follow(path, data.get("next_url"), seen)
            yield rows


class MassiveSource(DataSource):
    name = "massive"

    def __init__(self, client: MassiveClient):
        self.client = client
        # the scan's own clock (0.4.1): when an answer came, against which its newest timestamps are compared
        self.clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    def _answered(self) -> dict[str, datetime | None]:
        """When the answer just received came: the scan's clock (`checked`) and Massive's own (`server`, the answer's
        Date header, or None)."""
        from .timing import server_time

        return {"checked": self.clock(), "server": server_time(getattr(self.client, "last_headers", None))}

    @property
    def requests_made(self) -> int:
        return self.client.requests_made

    def is_entitled(self, resolution: str, ticker: str, asset: str = "stock") -> bool:
        """One request with limit=1 over the last week."""
        end = datetime.now(timezone.utc).date()
        start = end - timedelta(days=7)
        try:
            if resolution == "trades":
                ns = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp()) * 10**9
                next(iter(self._trade_pages(ticker, gte_ns=ns, limit=1)), None)
            elif asset == "future":
                next(iter(self._future_pages(ticker, start, end, resolution, False, limit=1)), None)
            else:
                next(iter(self._bar_pages(ticker, start, end, resolution, 1, False, limit=1)), None)
        except NotEntitled:
            return False
        return True

    PLAN_DEPTHS = (3, 6, 11, 21)  # years back the plan probe asks for daily bars

    def plan_reach(self, ticker: str = "AAPL", today: date | None = None) -> dict[str, bool]:
        """What the key's plan may ask for, one small request each: a week of daily bars at
        PLAN_DEPTHS years back (`day_<n>y`: data returned), then second bars, trades and quotes of
        the last week (`tier_for` names the plan)."""
        today = today or datetime.now(timezone.utc).date()
        out: dict[str, bool] = {}
        for years in self.PLAN_DEPTHS:
            start = today - timedelta(days=round(years * 365.25))
            try:
                out[f"day_{years}y"] = bool(next(iter(self._bar_pages(ticker, start, start + timedelta(days=7), "day",
                                                                      1, False, limit=1)), []))
            except NotEntitled:
                out[f"day_{years}y"] = False
        out["second"] = self.is_entitled("second", ticker)
        out["trades"] = self.is_entitled("trades", ticker)
        try:
            self.client.get(f"/v3/quotes/{ticker.upper()}", {"limit": 1})
            out["quotes"] = True
        except NotEntitled:
            out["quotes"] = False
        return out

    # The other asset classes' plan probes (0.4.0; the user, 2026-12-03: "the scan check them all"): one request
    # each, the first page alone (limit 1), each through its own class's window (asset_class picks it by the path).
    # What Massive's answers say (planning/logs/2026-12-03/massive-scan/plans.md): a product or endpoint outside the
    # plan is a 403 NOT_AUTHORIZED (NotEntitled), and so is a day outside its history; the v3 index snapshot names
    # each result's timeframe (DELAYED, REAL-TIME) or its per-ticker error (NOT_ENTITLED). The plugin's
    # index_tier_for, fx_tier_for, crypto_tier_for and future_tier_for name the plan.

    def index_reach(self) -> dict:
        """Indices (one request): I:SPX's v3 snapshot. {"index_snapshot": NOT_AUTHORIZED (a 403: no snapshot on the
        plan, Indices Basic) | NOT_ENTITLED | NOT_FOUND (its result's error) | DELAYED | REAL-TIME (its timeframe) |
        OK (answered, no timeframe said) | None (no result)}; with a value, its newest stamp too (0.4.1: "index_newest",
        the result's `last_updated`) and when the answer came ("checked", "server": timing.judge compares them)."""
        try:
            data = self.client.get("/v3/snapshot/indices", {"ticker.any_of": INDEX_PROBE, "limit": 1})
        except NotEntitled:
            return {"index_snapshot": "NOT_AUTHORIZED"}
        answered = self._answered()
        rows = [r for r in data.get("results") or [] if isinstance(r, dict)]
        r = next((r for r in rows if r.get("ticker") == INDEX_PROBE), rows[0] if rows else None)
        if r is None:
            return {"index_snapshot": None}
        said = str(r.get("error") or r.get("timeframe") or "OK").upper()
        if r.get("error"):
            return {"index_snapshot": said}
        return {"index_snapshot": said, "index_newest": r.get("last_updated"), **answered}

    def fx_reach(self, today: date | None = None) -> dict[str, bool]:
        """Currencies (one request): a week of C:EURUSD's daily bars FX_DEPTH years back. {"fx_day_3y": data
        returned} (Currencies Basic keeps 2 years, Starter all since 2009)."""
        return {f"fx_day_{FX_DEPTH}y": self._day_back(FX_PROBE, FX_DEPTH, today)}

    def crypto_reach(self) -> dict[str, bool]:
        """Crypto (one request): X:BTCUSD's newest trade. {"crypto_trades": answered} (trades are Currencies
        Starter's; Basic is refused). Crypto is asked apart from the currencies though Massive sells them together."""
        try:
            self.client.get(f"/v3/trades/{CRYPTO_PROBE}", {"limit": 1})
            return {"crypto_trades": True}
        except NotEntitled:
            return {"crypto_trades": False}

    def future_reach(self, today: date | None = None, snapshot_only: bool = False) -> dict:
        """Futures (one to three requests, each asked only when the one before leaves the plan open): the snapshot of
        ES's front and next contracts (refused on Futures Basic), then the newest trade of the contract it named
        (Developer and up), then a week of session bars of the ES contract that was front FUTURE_DEPTH years back
        (more than Developer's 5 years: Advanced). {"future_snapshot", "future_trades", "future_day_6y"}: a key not
        asked is left out; the old contract answering nothing is None (undecided, its name may not be Massive's),
        never a refusal. With the snapshot, its newest stamp (0.4.1: "future_newest", of the contract and field in
        "future_newest_of": the most recently traded of them, the front one) and when it came ("checked", "server").
        `snapshot_only`: the snapshot alone (one request: the delay's recheck)."""
        today = today or self.clock().astimezone(_ET).date()  # the contracts front by the scan's clock
        try:
            data = self.client.get("/futures/v1/snapshot", {"ticker.any_of": ",".join(future_probes(FUTURE_PROBE, today)),
                                                            "limit": 4})
        except NotEntitled:
            return {"future_snapshot": False}
        answered = self._answered()
        out: dict = {"future_snapshot": True}
        rows = [r for r in data.get("results") or [] if isinstance(r, dict)]
        newest = max(((t, f"{r.get('ticker') or '?'} {field}", raw, r) for r in rows
                      for field, raw, t in _future_stamps(r)), key=lambda x: x[0], default=None)
        out.update({"future_newest": newest[2] if newest else None, "future_newest_of": newest[1] if newest else None,
                    **answered})
        if snapshot_only:
            return out
        row = newest[3] if newest else rows[0] if rows else {}
        named = str(row.get("ticker") or "")
        live = named if named.upper().startswith(FUTURE_PROBE) else front_contract(FUTURE_PROBE, today)
        try:
            self.client.get(f"/futures/v1/trades/{live.upper()}", {"limit": 1})
            out["future_trades"] = True
        except NotEntitled:
            out["future_trades"] = False
            return out
        then = today - timedelta(days=round(FUTURE_DEPTH * 365.25))
        digits = len(live) - len(FUTURE_PROBE) - 1 if live[len(FUTURE_PROBE) + 1:].isdigit() else 1
        old = front_contract(FUTURE_PROBE, then, digits=2 if digits == 2 else 1)  # spelled as Massive named the live one
        try:
            page = next(iter(self._future_pages(old, then, then + timedelta(days=7), "day", False, limit=1)), [])
            out[f"future_day_{FUTURE_DEPTH}y"] = True if page else None
        except NotEntitled:
            out[f"future_day_{FUTURE_DEPTH}y"] = False
        return out

    def _day_back(self, ticker: str, years: int, today: date | None) -> bool:
        """Whether a week of a ticker's daily bars `years` back is served (one request, limit 1)."""
        today = today or datetime.now(timezone.utc).date()
        start = today - timedelta(days=round(years * 365.25))
        try:
            return bool(next(iter(self._bar_pages(ticker, start, start + timedelta(days=7), "day", 1, False, limit=1)), []))
        except NotEntitled:
            return False

    def oldest_day(self, ticker: str = "AAPL", today: date | None = None) -> date | None:
        """The first day of a ticker's daily bars the plan serves (one request): where the
        source's history begins, for a symbol listed long before it."""
        today = today or datetime.now(timezone.utc).date()
        try:
            page = next(iter(self._bar_pages(ticker, date(1970, 1, 2), today, "day", 1, False, limit=1)), [])
        except NotEntitled:
            return None
        return datetime.fromtimestamp(page[0]["t"] / 1000, _ET).date() if page else None

    def trade_pages(self, ticker, gte_ns=None, lt_ns=None, descending=False):
        return self._trade_pages(ticker, gte_ns, lt_ns, descending)

    def _trade_pages(self, ticker, gte_ns=None, lt_ns=None, descending=False, limit=PAGE_LIMIT):
        params: dict[str, Any] = {"order": "desc" if descending else "asc", "sort": "timestamp", "limit": limit}
        if gte_ns is not None:
            params["timestamp.gte"] = gte_ns
        if lt_ns is not None:
            params["timestamp.lt"] = lt_ns
        pages = self.client.pages(f"/v3/trades/{ticker.upper()}", params)
        return pages if limit == PAGE_LIMIT else _first(pages)

    def bar_pages(self, ticker, start, end, timespan, multiplier=1, descending=False, asset="stock"):
        if asset == "future":
            if multiplier != 1:
                raise ValueError("futures bars are fetched at multiplier 1")
            return self._future_pages(ticker, start, end, timespan, descending)
        # Stocks, indices (I:...), currencies (C:...) and crypto (X:...) share the aggregates endpoint.
        return self._bar_pages(ticker, start, end, timespan, multiplier, descending)

    # -- futures ---------------------------------------------------------------

    def _future_pages(self, contract, start, end, timespan, descending, limit=PAGE_LIMIT):
        if timespan not in FUTURE_RESOLUTIONS:
            raise ValueError(f"futures timespan must be one of {tuple(FUTURE_RESOLUTIONS)}")
        params = {
            "resolution": FUTURE_RESOLUTIONS[timespan],
            # Sessions open the evening before they settle: a day early, so `start`'s session is
            # included, and `end`'s is the last (the session opening on `end`'s evening settles after it).
            "window_start.gte": str(start - timedelta(days=1) if timespan == "day" else start),
            "window_start.lt": str(end if timespan == "day" else end + timedelta(days=1)),
            "sort": f"window_start.{'desc' if descending else 'asc'}",
            "limit": limit,
        }
        pages = (
            [normalize_future_bar(b, timespan) for b in page]
            for page in self.client.pages(f"/futures/v1/aggs/{contract.upper()}", params)
        )
        return pages if limit == PAGE_LIMIT else _first(pages)


    def _bar_pages(self, ticker, start, end, timespan, multiplier, descending, limit=PAGE_LIMIT):
        if timespan not in TIMESPANS:
            raise ValueError(f"timespan must be one of {TIMESPANS}")
        # dates are whole days; datetimes are sent as ms timestamps (the endpoint takes either)
        start, end = (int(x.timestamp() * 1000) if isinstance(x, datetime) else x for x in (start, end))
        path = f"/v2/aggs/ticker/{ticker.upper()}/range/{multiplier}/{timespan}/{start}/{end}"
        params = {"adjusted": "true", "sort": "desc" if descending else "asc", "limit": limit}
        pages = self.client.pages(path, params)
        return pages if limit == PAGE_LIMIT else _first(pages)

    def exchanges(self) -> list[Exchange]:
        data = self.client.get("/v3/reference/exchanges", {"asset_class": "stocks"})
        return [
            Exchange(
                source=self.name, id=int(r["id"]), name=r.get("name") or "",
                country=country(r.get("locale")), mic=r.get("mic") or r.get("operating_mic"),
                acronym=r.get("acronym"), type=r.get("type"),
            )
            for r in data.get("results") or [] if r.get("id") is not None
        ]

    def instrument(self, ticker: str, resolve_exchange: bool = True) -> Instrument:
        r = self.client.get(f"/v3/reference/tickers/{ticker.upper()}").get("results") or {}
        mic = r.get("primary_exchange")
        exchange = None
        if mic:
            known = self.exchanges() if resolve_exchange else []
            exchange = next((e for e in known if e.mic == mic), None) or Exchange(
                self.name, -1, mic, country(r.get("locale")), mic=mic
            )
        list_date = r.get("list_date")
        cls = instrument_class(r.get("type"))
        return cls(
            ticker=r.get("ticker", ticker.upper()), name=r.get("name"),
            primary_exchange=exchange, currency=(r.get("currency_name") or "usd").upper(),
            list_date=date.fromisoformat(list_date) if list_date else None,
            figi=r.get("composite_figi"),
            active=bool(r.get("active", True)) and not r.get("delisted_utc"),
            details=r,
        )

    def latest_bar(self, ticker: str, since: date, asset: str = "stock", timespan: str = "minute") -> dict | None:
        """The newest bar from `since` to today, or None: one request (limit 1, newest first)."""
        end = datetime.now(timezone.utc).date() + timedelta(days=1)
        if asset == "future":
            page = next(iter(self._future_pages(ticker, since, end, timespan, True, limit=1)), [])
        else:
            page = next(iter(self._bar_pages(ticker, since, end, timespan, 1, True, limit=1)), [])
        return page[0] if page else None

    def market_holidays(self) -> list[dict]:
        data = self.client.get("/v1/marketstatus/upcoming")
        rows = data if isinstance(data, list) else data.get("results") or []
        ms = lambda v: int(datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp() * 1000) if v else None  # noqa: E731
        return [{"date": r["date"], "exchange": r.get("exchange", ""), "status": r.get("status", "closed"),
                 "name": r.get("name"), "open_ms": ms(r.get("open")), "close_ms": ms(r.get("close"))}
                for r in rows if r.get("date")]

    def futures_schedule(self, product: str, since: date) -> list[tuple[str, str, int]]:
        out = []
        # Near term only: official schedules matter for holidays and special sessions ahead; the
        # calendar's rules cover everything further out.
        params = {"product_code": product.upper(), "session_end_date.gte": str(since),
                  "session_end_date.lte": str(since + timedelta(days=60)), "limit": 1000,
                  "sort": "session_end_date.asc"}
        for page in self.client.pages("/futures/v1/schedules", params):
            for r in page:
                if r.get("product_code", product).upper() != product.upper():
                    continue
                t = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00"))
                out.append((r["session_end_date"], r["event"], int(t.timestamp() * 1000)))
        return out

    def news(self, since: datetime | None = None, limit: int = 100) -> list[dict]:
        """The newest headlines since `since`: the first page alone (one request)."""
        return next(self.news_pages(since, limit=limit))[0]

    def news_pages(self, since: datetime | None = None, until: datetime | None = None,
                   limit: int = 100) -> Iterator[tuple[list[dict], bool]]:
        """Headlines published in [since, until], newest first, a page at a time with whether another follows: its
        next_url is followed (on the API host alone, as the bar pages' are) only when the next page is asked for,
        so a reader that stops asks for nothing more (the review of 2026-11-21, item 26: one page of 100 and the
        rest of a busy half hour was skipped). A next_url already followed, more pages than MAX_PAGES, or a page
        of more than MAX_ROWS rows is an incomplete result, on the same bounds as the bar pages."""
        params: dict[str, Any] = {"order": "desc", "sort": "published_utc", "limit": limit}
        if since:
            params["published_utc.gte"] = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if until:
            params["published_utc.lte"] = until.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        path = "/v2/reference/news"
        seen: set[str] = set()
        url: str | None = path
        query: dict | None = params
        fetched = 0
        while url:
            _stop(path, fetched, None)
            data = self.client.get(url, query)
            fetched += 1
            query = None
            rows = _page_rows(path, data)
            url = _follow(path, data.get("next_url"), seen)
            yield _news_rows(rows), bool(url)

    def listings(self, exchange: str) -> list[dict]:
        params = {"market": "stocks", "exchange": exchange.upper(), "active": "true", "limit": 1000, "order": "asc",
                  "sort": "ticker"}
        out = []
        for page in self.client.pages("/v3/reference/tickers", params, max_pages=20):  # ~6 pages for Nasdaq
            out += [{"ticker": r["ticker"], "name": r.get("name"), "exchange": r.get("primary_exchange") or exchange,
                     "type": r.get("type"), "figi": r.get("composite_figi"), "kind": "stock"} for r in page if r.get("ticker")]
        return out

    def futures_products(self, day: date | None = None) -> list[dict]:
        """The futures products as of one day (single contracts, not spreads), in one request. The
        endpoint keeps a dated record of every product for every day since 2017: asked without a
        date it pages through all of them. A day without a record (weekend, holiday, not yet
        published) steps back a day, at most a week."""
        day = day or datetime.now(timezone.utc).date()
        for back in range(8):
            d = day - timedelta(days=back)
            params = {"date": d.isoformat(), "type": "single", "limit": 50000}
            rows = [r for page in self.client.pages("/futures/v1/products", params, max_pages=3) for r in page]
            if not rows:
                continue
            out = {}
            for r in rows:
                code = r.get("product_code")
                if code and code not in out:
                    out[code] = {"ticker": code, "name": r.get("name"), "exchange": r.get("trading_venue"),
                                 "type": r.get("sector") or r.get("asset_class"), "figi": None, "kind": "future"}
            return list(out.values())
        return []

    def icon(self, url: str) -> tuple[bytes, str]:
        return self.client.get_bytes(url)

    def trade_conditions(self) -> list[dict]:
        out = []
        params = {"asset_class": "stocks", "data_type": "trade", "limit": 1000}
        for page in self.client.pages("/v3/reference/conditions", params):
            for r in page:
                sip = r.get("sip_mapping") or {}
                rules = (r.get("update_rules") or {}).get("consolidated") or {}
                if r.get("id") is None:
                    continue
                out.append({"id": int(r["id"]), "name": r.get("name"), "cta": sip.get("CTA"), "utp": sip.get("UTP"),
                            "high_low": rules.get("updates_high_low", True),
                            "open_close": rules.get("updates_open_close", True),
                            "volume": rules.get("updates_volume", True)})
        return out

    def market_daily(self, day: date) -> list[dict]:
        data = self.client.get(f"/v2/aggs/grouped/locale/us/market/stocks/{day}", {"adjusted": "true"})
        return data.get("results") or []


FUTURE_RESOLUTIONS = {"second": "1sec", "minute": "1min", "hour": "1hour", "day": "1session"}
_ET = ZoneInfo("America/New_York")

# What the other classes' plan probes ask for (MassiveSource.index_reach, fx_reach, crypto_reach, future_reach)
INDEX_PROBE, FX_PROBE, CRYPTO_PROBE, FUTURE_PROBE = "I:SPX", "C:EURUSD", "X:BTCUSD", "ES"
FX_DEPTH = 3  # years back: Currencies Basic keeps 2 years, Starter all (forex since 2009-09-25)
FUTURE_DEPTH = 6  # years back: Futures Developer keeps 5 years, Advanced all (since 2017-04-03)
_MONTHS = "FGHJKMNQUVXZ"  # futures month codes, January to December


def future_probes(product: str, day: date) -> tuple[str, ...]:
    """The contracts the futures snapshot asks for (0.4.1): the one front on `day` and the next, each spelled with a
    one-digit year (ESZ6) and two (ESZ26), as Massive's examples spell both: the liquid ones, whose newest trade is
    seconds old while the market trades (asked by product alone, the first by name came first: a back month)."""
    y, m = _front(day)
    after = date(y, m, 15) - timedelta(days=7)  # the day the front one rolls: the next is front from then
    return (front_contract(product, day), front_contract(product, day, digits=2),
            front_contract(product, after), front_contract(product, after, digits=2))


def _future_stamps(row: dict):
    """A futures snapshot row's stamps: (field, raw value, UTC time) for its last trade, quote and minute."""
    from .timing import to_utc

    for part in ("last_trade", "last_quote", "last_minute"):
        got = row.get(part)
        if not isinstance(got, dict):
            continue
        for key in ("last_updated", "sip_timestamp", "timestamp", "bid_timestamp", "ask_timestamp"):
            t = to_utc(got.get(key))
            if t is not None:
                yield f"{part}.{key}", got.get(key), t


def front_contract(product: str, day: date, digits: int = 1) -> str:
    """The quarterly (March, June, September, December) contract of `product` that is front on `day`: the first
    whose month's 15th is more than a week after it (ES rolls about a week before its third Friday), with a one-digit
    year (Massive's spelling, ESZ6) or two."""
    y, m = _front(day)
    return f"{product.upper()}{_MONTHS[m - 1]}{y % 10 if digits == 1 else f'{y % 100:02d}'}"


def _front(day: date) -> tuple[int, int]:
    """The year and month of the quarterly contract front on `day` (front_contract)."""
    y, m = day.year, day.month
    while m % 3 or date(y, m, 15) <= day + timedelta(days=7):
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return y, m


def _news_rows(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        try:
            t = datetime.fromisoformat(r["published_utc"].replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        out.append({"id": r.get("id"), "published_ms": int(t.timestamp() * 1000), "title": r.get("title"),
                    "publisher": (r.get("publisher") or {}).get("name"), "url": r.get("article_url"),
                    "tickers": r.get("tickers") or []})
    return out


def normalize_future_bar(b: dict, timespan: str) -> dict:
    """Massive futures bar -> the common bar shape (t ms, o, h, l, c, v, vw, n).

    Session ("day") bars are stamped at midnight US/Eastern of their settlement date,
    like stock daily bars, so the date shown is the trading date.
    """
    if timespan == "day" and b.get("session_end_date"):
        d = date.fromisoformat(b["session_end_date"])
        t = int(datetime(d.year, d.month, d.day, tzinfo=_ET).timestamp() * 1000)
    else:
        t = int(b["window_start"]) // 10**6
    volume = b.get("volume")
    dollar = b.get("dollar_volume")
    return {
        "t": t, "o": b.get("open"), "h": b.get("high"), "l": b.get("low"), "c": b.get("close"),
        "v": volume, "vw": dollar / volume if dollar is not None and volume else None,
        "n": b.get("transactions"),
    }


def asset_class(url: str) -> str:
    """The Massive asset class a request belongs to (each class has its own plan and rate): by its
    ticker's prefix (X: crypto, C: currencies, I: indices), its futures or market path, else stocks."""
    path = unquote(urlparse(url).path)
    if path.startswith("/futures/"):
        return "future"
    for prefix, asset in (("X:", "crypto"), ("C:", "fx"), ("I:", "index")):
        if f"/{prefix}" in path:
            return asset
    for market, asset in (("/market/crypto", "crypto"), ("/market/fx", "fx"), ("/indices", "index")):
        if market in path:
            return asset
    return "stock"


def _first(pages: Iterator[list[dict]]) -> Iterator[list[dict]]:
    """Only the first page (used by probes, so they cost exactly one request)."""
    yield next(pages)
