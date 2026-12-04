"""Real time or delayed, read from the newest data's timestamps (0.4.1; the user, 2026-12-03: "Find a way to compare
or look at time stamps on data"; "If the exchange is open or closed, that's what matters for regular session").

The scan's answers carry the time their newest data was made: the index snapshot's `last_updated` (I:SPX's newest
value), the futures snapshot's `last_trade`, `last_quote` and `last_minute` stamps. Compared with the scan's own clock
when the answer came, they tell real time (the newest stamp within REAL_TIME_WITHIN of now) from a plan's delay (the
newest about the plan's delay old: 15 minutes for indices, 10 for futures), but only while the market trades: the
instrument's exchange open in its regular session, by the app's own calendar (liminal_libs.freshness.CALENDAR, the
one the Fetcher and the globe use, with the official holidays and early closes it was given), and long enough since
the open for a delayed plan to show this session's data. Outside it, or with a stamp too old to be either (a stale
instrument, a halt), between the two, or ahead of this PC's clock (or this PC's clock off Massive's own, by the
answer's Date header), the answer is undecided: nothing is read from it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from liminal_libs import freshness
from liminal_libs.sessions import ET, nyse_holidays

REAL_TIME_WITHIN = timedelta(minutes=2)  # the newest stamp this young: real time
SKEW = timedelta(seconds=60)  # a stamp this far ahead of the clock counts as now; this PC's clock this far off Massive's
DELAYED_BELOW, DELAYED_ABOVE = timedelta(minutes=3), timedelta(minutes=5)  # the band around a plan's delay
SETTLE = timedelta(minutes=5)  # after the open, beyond the delay, before a delayed plan shows this session's data

# The instrument each class is measured on, its market and how the page names that market
MARKETS = {
    "index": ("index", None, "the US index session (I:SPX, Cboe; 09:30-16:00 ET on NYSE trading days)"),
    "future": ("future", "ES", "CME Globex's ES session (18:00-17:00 ET, Sunday to Friday)"),
}

REAL_TIME, DELAYED, WAITING, UNDECIDED = "real time", "delayed", "waiting", "undecided"


@dataclass(frozen=True)
class Timing:
    """What the stamps say: `verdict` REAL_TIME or DELAYED (decided), WAITING (the market closed, or open too briefly:
    the next scan in its session decides) or UNDECIDED (open, but the stamps tell neither); `lag` the newest stamp's
    age; `measured` the scan's clock when the answer came; `why` the page's words."""
    verdict: str
    measured: datetime | None
    why: str
    lag: timedelta | None = None

    @property
    def decided(self) -> bool:
        return self.verdict in (REAL_TIME, DELAYED)


def to_utc(v) -> datetime | None:
    """A Massive timestamp as an aware UTC time: nanoseconds, microseconds, milliseconds or seconds since the epoch (by
    its size: the futures snapshot mixes nanoseconds and milliseconds), or an ISO text; None when there is none."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, str):
        try:
            t = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            try:
                v = float(v)
            except ValueError:
                return None
        else:
            return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    for scale in (1e9, 1e6, 1e3, 1.0):  # ns, us, ms, s: a time between 2001 and 2286 at that scale
        if n >= 1e9 * scale:
            return datetime.fromtimestamp(n / scale, timezone.utc)
    return None


def server_time(headers) -> datetime | None:
    """Massive's own clock: the answer's Date header, or None."""
    raw = (headers or {}).get("Date") or (headers or {}).get("date")
    if not raw:
        return None
    try:
        t = parsedate_to_datetime(str(raw))
    except (TypeError, ValueError, IndexError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _when(t: datetime) -> str:
    return f"{t.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC ({t.astimezone(ET):%H:%M} ET)"


def _age(lag: timedelta) -> str:
    s = int(round(lag.total_seconds()))
    if s < 120:
        return f"{s} s"
    return f"{s // 60} min" + (f" {s % 60:02d} s" if s % 60 else "")


def session_now(asset: str, now: datetime, calendar=None):
    """The session of the class's market open at `now` (the app's calendar), else None."""
    cal = calendar or freshness.CALENDAR
    kind, product, _ = MARKETS[asset]
    t = now.astimezone(ET)
    for s in cal.sessions(kind, t.date() - timedelta(days=1), t.date() + timedelta(days=1), product, extended=False):
        if s.open <= t < s.close:
            return s
    return None


def next_open(asset: str, now: datetime, calendar=None) -> datetime | None:
    """When the class's market next opens after `now` (the app's calendar, ten days on at most)."""
    cal = calendar or freshness.CALENDAR
    kind, product, _ = MARKETS[asset]
    t = now.astimezone(ET)
    for s in cal.sessions(kind, t.date(), t.date() + timedelta(days=10), product, extended=False):
        if s.open > t:
            return s.open
    return None


def decidable_from(asset: str, now: datetime, delay: timedelta, calendar=None) -> datetime | None:
    """The first moment from `now` on at which the stamps can tell: inside a session, `delay` + SETTLE after its
    open. `now` itself when that is now; None when nothing opens within ten days."""
    s = session_now(asset, now, calendar)
    if s is not None:
        ready = s.open + delay + SETTLE
        if now < ready < s.close:
            return ready
        if ready <= now:
            return now
    nxt = next_open(asset, now, calendar)
    return nxt + delay + SETTLE if nxt else None


def judge(asset: str, stamp, now: datetime | None, delay: timedelta, *, server: datetime | None = None,
          calendar=None) -> Timing:
    """Real time, delayed (about `delay`, the class's delayed plans'), waiting or undecided, from the newest stamp of
    an answer received at `now` (the scan's clock; `server`: Massive's own, the answer's Date header)."""
    _, _, market = MARKETS[asset]
    if now is None:
        return Timing(UNDECIDED, None, "the scan's clock was not read: nothing measured")
    measured = f"measured {_when(now)}"
    if server is not None and abs(now - server) > SKEW:
        return Timing(UNDECIDED, now, f"{measured}: this PC's clock is {_age(abs(now - server))} "
                                      f"{'ahead of' if now > server else 'behind'} Massive's (its Date header): "
                                      "its stamps are not compared")
    s = session_now(asset, now, calendar)
    if s is None:
        nxt = next_open(asset, now, calendar)
        d = now.astimezone(ET).date()
        holiday = nyse_holidays(d.year).get(d)
        closed = f"{market} is closed" + (f" ({holiday})" if holiday else "")
        return Timing(WAITING, now, f"{measured}: {closed}"
                                    + (f"; it opens {_when(nxt)}" if nxt else ""))
    if now < s.open + delay + SETTLE:
        return Timing(WAITING, now, f"{measured}: {market} opened at {s.open:%H:%M} ET, too recently to see a "
                                    f"{_age(delay)} delay; from {(s.open + delay + SETTLE):%H:%M} ET it can")
    t = to_utc(stamp)
    if t is None:
        return Timing(UNDECIDED, now, f"{measured}: the answer carried no timestamp")
    lag = now - t
    if lag < -SKEW:
        return Timing(UNDECIDED, now, f"{measured}: the newest stamp is {_age(-lag)} ahead of this PC's clock", lag)
    lag = max(lag, timedelta(0))
    said = f"{measured}, {market} open: the newest stamp is {_age(lag)} old"
    if lag <= REAL_TIME_WITHIN:
        return Timing(REAL_TIME, now, f"{said} (real time: within {_age(REAL_TIME_WITHIN)})", lag)
    if delay - DELAYED_BELOW <= lag <= delay + DELAYED_ABOVE:
        return Timing(DELAYED, now, f"{said} (about the {_age(delay)} delay)", lag)
    if lag > delay + DELAYED_ABOVE:
        return Timing(UNDECIDED, now, f"{said}: older than any plan's delay (the instrument is not trading, or "
                                      "the answer is stale)", lag)
    return Timing(UNDECIDED, now, f"{said}: neither real time nor the {_age(delay)} delay", lag)
