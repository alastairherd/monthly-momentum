"""Live tracker: the real $100/month All World — UK-accessible portfolio since inception.

Unlike the backtests, this follows the strategy forward from the day the repository
started (``inception``). Once a month, at the first close on/after the buy date, it splits
``monthly_amount`` equally across that month's Top 3. In January and July it first sells
whatever fails the sell check (``sell_check.py``), and that money joins the buys. The benchmark
puts ``monthly_amount`` into the ACWI ETF. Values are marked in US dollars at daily
dividend-adjusted closes; once the record is older than ``DAILY_MONTHS`` months, the chart keeps
daily detail for the opening stretch and month-end points after it.

State lives in ``data/live``:

* ``tracker.json`` — inception date, settings, and the ledger of monthly buys and sales.
  Buys store an amount and sales store the fraction sold, because units are derived from the
  current adjusted series so dividends are always handled consistently.
* ``daily_closes.csv`` — daily adjusted closes in US dollars since inception for every ticker
  held plus the benchmark.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from monthly_momentum.acwi import NOT_ON_TRADING_212
from monthly_momentum.normalize import months_between
from monthly_momentum.sell_check import (
    CAP_FROM_MONTH,
    SellCheck,
    Verdict,
    choose_buys,
    is_sell_month,
    plan_sales,
    read_sell_check_csv,
)

LIVE_DIR = Path("data") / "live"
TRACKER_JSON = "tracker.json"
DAILY_CLOSES_CSV = "daily_closes.csv"
LIVE_CHART_ASSET = Path("assets") / "live_tracker.png"
LIVE_SELL_CHECK = Path("data") / "global" / "rankings" / "sell_check_acwi_uk_accessible.csv"
DAILY_MONTHS = 6
PICKS_PER_MONTH = 3
# Longer than any market holiday, so a share that has left the list by then has been bought out.
STOPPED_AFTER_DAYS = 5

PriceFetcher = Callable[[Sequence[str], date, date], list[dict[str, str]]]


@dataclass(slots=True)
class LiveBuy:
    """One monthly buy: equal cash into each pick plus the same total into the benchmark."""

    window: str
    date: date
    amounts: dict[str, float]
    benchmark_amount: float


@dataclass(slots=True)
class LiveSell:
    """One sale, made at the same close as that month's buys.

    ``fraction`` of the units held is what leaves the portfolio. ``proceeds`` and ``cost`` (what
    had been paid for that part) are kept as a record of the result.
    """

    window: str
    date: date
    ticker: str
    fraction: float
    proceeds: float
    cost: float
    reason: str

    @property
    def return_pct(self) -> float:
        return (self.proceeds / self.cost - 1.0) * 100.0 if self.cost > 0 else 0.0


@dataclass(slots=True)
class LiveTracker:
    """Tracker settings and the ledger of buys and sales."""

    inception: date
    universe: str = "All World — UK-accessible"
    monthly_amount: float = 100.0
    benchmark: str = "ACWI"
    benchmark_label: str = "ACWI ETF"
    names: dict[str, str] = field(default_factory=dict)
    # Quote currency of every holding not priced in US dollars.
    currencies: dict[str, str] = field(default_factory=dict)
    buys: list[LiveBuy] = field(default_factory=list)
    sells: list[LiveSell] = field(default_factory=list)
    pending: dict[str, Any] | None = None
    # Dated context shown on the chart, e.g. why the start date matters.
    notes: list[dict[str, str]] = field(default_factory=list)

    @property
    def tickers(self) -> list[str]:
        """Everything ever bought, plus the queued picks."""
        seen: dict[str, None] = {}
        for buy in self.buys:
            for ticker in buy.amounts:
                seen.setdefault(ticker, None)
        if self.pending:
            for ticker in self.pending.get("tickers", []):
                seen.setdefault(ticker, None)
        return list(seen)

    def trades(self, before: str | None = None) -> list[LiveSell | LiveBuy]:
        """Every trade in order (optionally only those before a window).

        Sales come ahead of the buys they helped pay for.
        """
        trades: list[LiveSell | LiveBuy] = [*self.sells, *self.buys]
        return sorted(
            (t for t in trades if before is None or t.window < before),
            key=lambda t: (t.date, isinstance(t, LiveBuy)),
        )

    def cost_basis(self, before: str | None = None) -> dict[str, float]:
        """What was paid for the shares still held, by ticker."""
        cost: dict[str, float] = {}
        for trade in self.trades(before):
            if isinstance(trade, LiveBuy):
                for ticker, amount in trade.amounts.items():
                    cost[ticker] = cost.get(ticker, 0.0) + amount
            elif trade.fraction >= 1.0:
                cost.pop(trade.ticker, None)
            else:
                cost[trade.ticker] *= 1.0 - trade.fraction
        return cost

    def first_bought(self, before: str | None = None) -> dict[str, str]:
        """The window in which each share still held was first bought."""
        first: dict[str, str] = {}
        for trade in self.trades(before):
            if isinstance(trade, LiveBuy):
                for ticker in trade.amounts:
                    first.setdefault(ticker, trade.window)
            elif trade.fraction >= 1.0:
                del first[trade.ticker]
        return first


@dataclass(slots=True)
class LivePoint:
    date: date
    holdings: dict[str, float]
    total: float
    benchmark: float
    cash: float


@dataclass(slots=True)
class LiveHolding:
    ticker: str
    name: str
    value: float
    invested: float

    @property
    def return_pct(self) -> float:
        return (self.value / self.invested - 1.0) * 100.0 if self.invested > 0 else 0.0


@dataclass(slots=True)
class LiveSeries:
    points: list[LivePoint]
    holdings: list[LiveHolding]
    daily_through: date | None

    @property
    def latest(self) -> LivePoint:
        return self.points[-1]


# --------------------------------------------------------------------------- state I/O


def load_tracker(path: Path) -> LiveTracker:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return LiveTracker(
        inception=date.fromisoformat(raw["inception"]),
        universe=raw.get("universe", "All World — UK-accessible"),
        monthly_amount=float(raw.get("monthly_amount", 100.0)),
        benchmark=raw.get("benchmark", "ACWI"),
        benchmark_label=raw.get("benchmark_label", "ACWI ETF"),
        names=dict(raw.get("names", {})),
        currencies=dict(raw.get("currencies", {})),
        buys=[
            LiveBuy(
                window=b["window"],
                date=date.fromisoformat(b["date"]),
                amounts={k: float(v) for k, v in b["amounts"].items()},
                benchmark_amount=float(b["benchmark_amount"]),
            )
            for b in raw.get("buys", [])
        ],
        sells=[
            LiveSell(
                window=s["window"],
                date=date.fromisoformat(s["date"]),
                ticker=s["ticker"],
                fraction=float(s["fraction"]),
                proceeds=float(s["proceeds"]),
                cost=float(s["cost"]),
                reason=s["reason"],
            )
            for s in raw.get("sells", [])
        ],
        pending=raw.get("pending"),
        notes=list(raw.get("notes", [])),
    )


def save_tracker(tracker: LiveTracker, path: Path) -> None:
    payload: dict[str, Any] = {
        "inception": tracker.inception.isoformat(),
        "universe": tracker.universe,
        "monthly_amount": tracker.monthly_amount,
        "benchmark": tracker.benchmark,
        "benchmark_label": tracker.benchmark_label,
        "names": tracker.names,
        "currencies": tracker.currencies,
        "buys": [
            {
                "window": b.window,
                "date": b.date.isoformat(),
                "amounts": b.amounts,
                "benchmark_amount": b.benchmark_amount,
            }
            for b in tracker.buys
        ],
        "sells": [
            {
                "window": s.window,
                "date": s.date.isoformat(),
                "ticker": s.ticker,
                "fraction": s.fraction,
                "proceeds": s.proceeds,
                "cost": s.cost,
                "reason": s.reason,
            }
            for s in tracker.sells
        ],
        "pending": tracker.pending,
        "notes": tracker.notes,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_daily_closes(path: Path) -> dict[str, dict[date, float]]:
    out: dict[str, dict[date, float]] = {}
    if not path.exists():
        return out
    with path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            try:
                out.setdefault(row["ticker"], {})[date.fromisoformat(row["date"])] = float(
                    row["adj_close"]
                )
            except (KeyError, ValueError):
                continue
    return out


def write_daily_closes(closes: Mapping[str, Mapping[date, float]], path: Path) -> None:
    rows = sorted(
        (d.isoformat(), t, px) for t, series in closes.items() for d, px in series.items()
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["date", "ticker", "adj_close"])
        for d_s, ticker, px in rows:
            writer.writerow([d_s, ticker, f"{px:.4f}"])


# --------------------------------------------------------------------------- ledger logic


@dataclass(frozen=True, slots=True)
class Pick:
    """One ranked candidate for the month's buys."""

    ticker: str
    name: str = ""
    currency: str = "USD"


def queue_window_picks(tracker: LiveTracker, window: str, ranked: Sequence[Pick]) -> bool:
    """Queue a window's picks, best first. Returns True when something was queued or changed.

    Names after the first three are backups, used if the 25% cap rules a pick out. Until the
    month's trades are made, a later run replaces the queue if the picks changed.
    """
    inception_window = tracker.inception.strftime("%Y-%m")
    if window < inception_window or any(b.window == window for b in tracker.buys):
        return False
    usable = [p for p in ranked if p.ticker and p.ticker not in NOT_ON_TRADING_212]
    if not usable:
        return False
    start = (
        tracker.inception
        if window == inception_window
        else date(int(window[:4]), int(window[5:7]), 1)
    )
    queued: dict[str, Any] = {
        "window": window,
        "tickers": [p.ticker for p in usable[:PICKS_PER_MONTH]],
        "backups": [p.ticker for p in usable[PICKS_PER_MONTH:]],
        "on_or_after": start.isoformat(),
        "names": {p.ticker: p.name for p in usable if p.name},
        "currencies": {p.ticker: p.currency for p in usable if p.currency != "USD"},
    }
    if queued == tracker.pending:
        return False
    tracker.pending = queued
    return True


def _month_number(tracker: LiveTracker, window: str) -> int:
    """Months since the first window, which is month 0."""
    return months_between(tracker.inception.strftime("%Y-%m"), window)


def _last_traded(series: Mapping[date, float], day: date) -> date:
    """The latest day with a close, up to ``day``."""
    return max(d for d in series if d <= day)


def _close_on(series: Mapping[date, float], day: date) -> float:
    """The latest close up to ``day``, for a holding whose exchange was shut or that stopped."""
    return series[_last_traded(series, day)]


def _apply_trade(
    units: dict[str, float],
    trade: LiveSell | LiveBuy,
    closes: Mapping[str, Mapping[date, float]],
) -> None:
    if isinstance(trade, LiveSell):
        units[trade.ticker] *= 1.0 - trade.fraction
        if trade.fraction >= 1.0:
            del units[trade.ticker]
        return
    for ticker, amount in trade.amounts.items():
        px = closes.get(ticker, {}).get(trade.date)
        if px is None or px <= 0:
            raise ValueError(f"No {trade.date} close for {ticker} to price its buy.")
        units[ticker] = units.get(ticker, 0.0) + amount / px


def settle_pending(
    tracker: LiveTracker,
    closes: Mapping[str, Mapping[date, float]],
    check: SellCheck | None = None,
) -> bool:
    """Make the queued month's trades at the first close where every pick has traded.

    In January and July, sells what fails ``check`` or sits above the cap. A share that has been
    bought out is cashed in whatever the month, because its holders were paid. Then splits the
    monthly amount plus that money equally across the picks. Without a ``check`` nothing is sold
    for its rank.
    """
    pending = tracker.pending
    if not pending:
        return False
    window = str(pending["window"])
    month_no = _month_number(tracker, window)
    candidates = [*pending["tickers"], *pending.get("backups", [])]
    cost = tracker.cost_basis()
    checks = (
        [check.check(t, tracker.names.get(t, ""), m) for t, m in tracker.first_bought().items()]
        if check
        else []
    )
    units: dict[str, float] = {}
    for trade in tracker.trades():
        _apply_trade(units, trade, closes)

    on_or_after = date.fromisoformat(pending["on_or_after"])
    for day in sorted(d for d in closes.get(tracker.benchmark, {}) if d >= on_or_after):
        values = {t: n * _close_on(closes[t], day) for t, n in units.items()}
        decisions = [
            replace(c, verdict=Verdict.SELL, reason="bought out, so cashed in at its last price")
            if c.listed_as is None
            and (day - _last_traded(closes[c.ticker], day)).days > STOPPED_AFTER_DAYS
            else c
            for c in checks
        ]
        sales = plan_sales(decisions, values, month_no if is_sell_month(window) else None)
        proceeds = {s.ticker: values[s.ticker] * s.fraction for s in sales}
        cash = tracker.monthly_amount + sum(proceeds.values())
        picks = choose_buys(
            candidates,
            {t: v - proceeds.get(t, 0.0) for t, v in values.items()},
            cash,
            top_n=len(pending["tickers"]),
            months_invested=month_no,
        )
        if not picks or any(day not in closes.get(t, {}) for t in picks):
            continue
        tracker.sells.extend(
            LiveSell(
                window=window,
                date=day,
                ticker=s.ticker,
                fraction=round(s.fraction, 8),
                proceeds=round(proceeds[s.ticker], 4),
                cost=round(cost[s.ticker] * s.fraction, 4),
                reason=s.reason,
            )
            for s in sales
        )
        tracker.buys.append(
            LiveBuy(
                window=window,
                date=day,
                amounts={t: round(cash / len(picks), 6) for t in picks},
                benchmark_amount=tracker.monthly_amount,
            )
        )
        for field_name in ("names", "currencies"):
            known = pending.get(field_name, {})
            getattr(tracker, field_name).update({t: known[t] for t in picks if t in known})
        tracker.pending = None
        return True
    return False


# --------------------------------------------------------------------------- series


def _month_end_sample(dates: Sequence[date]) -> list[date]:
    by_month: dict[tuple[int, int], date] = {}
    for d in dates:
        key = (d.year, d.month)
        if key not in by_month or d > by_month[key]:
            by_month[key] = d
    return sorted(by_month.values())


def _add_months(day: date, months: int) -> date:
    m = day.month - 1 + months
    y = day.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(day.day, 28))


def build_live_series(
    tracker: LiveTracker,
    closes: Mapping[str, Mapping[date, float]],
    *,
    daily_months: int = DAILY_MONTHS,
) -> LiveSeries:
    """Mark the ledger to market at each session where every held leg has a close."""
    if not tracker.buys:
        raise ValueError("The live tracker has no settled buys yet.")

    bench = closes.get(tracker.benchmark, {})
    first_buy = min(b.date for b in tracker.buys)
    all_dates = sorted(d for d in bench if d >= first_buy)

    bench_units: list[tuple[date, float]] = []
    for buy in tracker.buys:
        bpx = bench.get(buy.date)
        if bpx is None or bpx <= 0:
            raise ValueError(f"No {buy.date} close for {tracker.benchmark}.")
        bench_units.append((buy.date, buy.benchmark_amount / bpx))

    points: list[LivePoint] = []
    last_px: dict[str, float] = {}
    units: dict[str, float] = {}
    upcoming = tracker.trades()
    for d in all_dates:
        while upcoming and upcoming[0].date <= d:
            _apply_trade(units, upcoming.pop(0), closes)
        holdings: dict[str, float] = {}
        complete = True
        for ticker, u in units.items():
            px = closes.get(ticker, {}).get(d)
            if px is None:
                # Different exchange holiday: carry the last close forward.
                px = last_px.get(ticker)
            if px is None:
                complete = False
                break
            last_px[ticker] = px
            holdings[ticker] = u * px
        if not complete:
            continue
        bench_val = sum(u * bench[d] for bd, u in bench_units if bd <= d)
        cash = sum(bb.benchmark_amount for bb in tracker.buys if bb.date <= d)
        points.append(
            LivePoint(
                date=d,
                holdings=holdings,
                total=sum(holdings.values()),
                benchmark=bench_val,
                cash=cash,
            )
        )

    if not points:
        raise ValueError("No sessions with complete prices since the first buy.")

    daily_through: date | None = None
    daily_cutoff = _add_months(first_buy, daily_months)
    if points[-1].date > daily_cutoff:
        early = [p for p in points if p.date <= daily_cutoff]
        late = [p for p in points if p.date > daily_cutoff]
        keep = set(_month_end_sample([p.date for p in late])) | {late[-1].date}
        points = early + [p for p in late if p.date in keep]
        daily_through = early[-1].date if early else None

    invested = tracker.cost_basis()
    latest = points[-1]
    holdings_now = sorted(
        (
            LiveHolding(
                ticker=t,
                name=tracker.names.get(t, t),
                value=v,
                invested=invested.get(t, 0.0),
            )
            for t, v in latest.holdings.items()
        ),
        key=lambda h: -h.value,
    )
    return LiveSeries(points=points, holdings=holdings_now, daily_through=daily_through)


# --------------------------------------------------------------------------- refresh


def _latest_uk_picks(root_dir: Path) -> tuple[str, list[Pick]] | None:
    summary_path = root_dir / "data" / "global" / "summary.json"
    if not summary_path.exists():
        return None
    section = json.loads(summary_path.read_text(encoding="utf-8")).get("acwi_uk_accessible", {})
    window = section.get("latest_window")
    ranked = section.get("top10") or section.get("top3") or []
    if not window or not ranked:
        return None
    return str(window), [
        Pick(
            ticker=str(p.get("ticker", "")),
            name=str(p.get("name", "")),
            currency=str(p.get("currency") or "USD"),
        )
        for p in ranked
    ]


def _fx_pair(currency: str) -> str:
    return f"USD{currency}=X"


def _in_dollars(series: Mapping[date, float], rates: Mapping[date, float]) -> dict[date, float]:
    """Convert closes with the latest rate up to each day (rates are units per US dollar)."""
    first_rate = min(rates, default=date.max)
    return {d: px / _close_on(rates, d) for d, px in series.items() if d >= first_rate}


def _default_fetcher(tickers: Sequence[str], start: date, end: date) -> list[dict[str, str]]:
    from monthly_momentum.acwi import fetch_yahoo_v8_daily_bars

    return fetch_yahoo_v8_daily_bars(tickers, start=start, end=end)


@dataclass(slots=True)
class TrackResult:
    tracker: LiveTracker
    series: LiveSeries | None
    chart_path: Path | None
    bought_window: str | None
    missing: list[str]
    sold: list[LiveSell] = field(default_factory=list)
    # False when this month's trades were made without a sell check to go with them.
    had_sell_check: bool = True


def run_live_tracker(
    root_dir: Path = Path("."),
    *,
    today: date | None = None,
    fetcher: PriceFetcher | None = None,
    render: bool = True,
) -> TrackResult:
    """Queue any new picks, fetch daily closes, make the month's trades, and redraw."""
    today = today or date.today()
    fetch = fetcher or _default_fetcher
    live_dir = root_dir / LIVE_DIR
    tracker_path = live_dir / TRACKER_JSON
    closes_path = live_dir / DAILY_CLOSES_CSV
    if not tracker_path.exists():
        raise FileNotFoundError(f"{tracker_path} not found; create it with an inception date.")
    tracker = load_tracker(tracker_path)

    picks = _latest_uk_picks(root_dir)
    if picks is not None:
        queue_window_picks(tracker, *picks)
    pending = tracker.pending or {}

    closes = load_daily_closes(closes_path)
    # Shares sold earlier keep the closes already saved.
    wanted = list(dict.fromkeys([*tracker.cost_basis(), *pending.get("tickers", [])]))
    if pending and _month_number(tracker, pending["window"]) >= CAP_FROM_MONTH:
        wanted += [t for t in pending.get("backups", []) if t not in wanted]
    wanted.append(tracker.benchmark)
    currencies = {**pending.get("currencies", {}), **tracker.currencies}
    currencies = {t: currencies[t] for t in wanted if t in currencies}
    rows = fetch(
        [*wanted, *sorted({_fx_pair(c) for c in currencies.values()})],
        tracker.inception - timedelta(days=5),
        today + timedelta(days=1),
    )
    fetched: dict[str, dict[date, float]] = {}
    for row in rows:
        try:
            d = date.fromisoformat(row["date"])
            fetched.setdefault(row["ticker"], {})[d] = float(row["adj_close"])
        except (KeyError, ValueError):
            continue
    for ticker, currency in currencies.items():
        fetched[ticker] = _in_dollars(fetched.get(ticker, {}), fetched.get(_fx_pair(currency), {}))
    missing = [t for t in wanted if not fetched.get(t)]
    for ticker in wanted:
        # A fresh full fetch replaces the ticker's history (adjusted closes shift on
        # dividends); a failed fetch keeps what was committed.
        if fetched.get(ticker):
            closes[ticker] = {d: px for d, px in fetched[ticker].items() if d >= tracker.inception}

    check = read_sell_check_csv(root_dir / LIVE_SELL_CHECK)
    if check is not None and check.month != pending.get("window"):
        check = None
    settled = settle_pending(tracker, closes, check)
    bought_window = str(pending["window"]) if settled else None

    save_tracker(tracker, tracker_path)
    # A share that was queued but never bought leaves the file again.
    used = {*tracker.tickers, tracker.benchmark}
    write_daily_closes({t: px for t, px in closes.items() if t in used}, closes_path)

    series: LiveSeries | None = None
    chart_path: Path | None = None
    if tracker.buys:
        series = build_live_series(tracker, closes)
        write_live_summary(tracker, series, live_dir / "summary.json")
        if render:
            from monthly_momentum.chart import generate_live_tracker_chart

            chart_path = generate_live_tracker_chart(tracker, series, root_dir / LIVE_CHART_ASSET)
    return TrackResult(
        tracker=tracker,
        series=series,
        chart_path=chart_path,
        bought_window=bought_window,
        missing=missing,
        sold=[s for s in tracker.sells if s.window == bought_window],
        had_sell_check=check is not None or not settled,
    )


def write_live_summary(tracker: LiveTracker, series: LiveSeries, path: Path) -> None:
    latest = series.latest
    payload = {
        "inception": tracker.inception.isoformat(),
        "as_of": latest.date.isoformat(),
        "sessions": len(series.points),
        "cash_in": round(latest.cash, 2),
        "portfolio_value": round(latest.total, 2),
        "benchmark_value": round(latest.benchmark, 2),
        "portfolio_return_pct": round((latest.total / latest.cash - 1.0) * 100.0, 2) + 0.0,
        "benchmark_return_pct": round((latest.benchmark / latest.cash - 1.0) * 100.0, 2) + 0.0,
        "holdings": [
            {
                "ticker": h.ticker,
                "name": h.name,
                "invested": round(h.invested, 2),
                "value": round(h.value, 2),
                "return_pct": round(h.return_pct, 2) + 0.0,
            }
            for h in series.holdings
        ],
        "sold": [
            {
                "window": s.window,
                "date": s.date.isoformat(),
                "ticker": s.ticker,
                "name": tracker.names.get(s.ticker, s.ticker),
                "share_sold_pct": round(s.fraction * 100.0, 1),
                "cost": round(s.cost, 2),
                "proceeds": round(s.proceeds, 2),
                "return_pct": round(s.return_pct, 2) + 0.0,
                "reason": s.reason,
            }
            for s in tracker.sells
        ],
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
