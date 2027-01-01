"""Tests for the live forward-tracked portfolio."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path

import pytest

from monthly_momentum.acwi import NOT_ON_TRADING_212
from monthly_momentum.chart import _squarify
from monthly_momentum.sell_check import ListedStock, SellCheck, write_sell_check_csv
from monthly_momentum.tracker import (
    LIVE_SELL_CHECK,
    LiveBuy,
    LiveTracker,
    Pick,
    build_live_series,
    load_tracker,
    queue_window_picks,
    run_live_tracker,
    settle_pending,
)


def _seed_repo(root: Path, window: str = "2026-11", picks: Sequence[str] = ("A", "B", "C")) -> None:
    live = root / "data" / "live"
    live.mkdir(parents=True)
    (live / "tracker.json").write_text(
        json.dumps({"inception": "2026-11-25", "buys": [], "pending": None}), encoding="utf-8"
    )
    glob = root / "data" / "global"
    glob.mkdir(parents=True)
    (glob / "summary.json").write_text(
        json.dumps(
            {
                "acwi_uk_accessible": {
                    "latest_window": window,
                    "top3": [{"ticker": t, "name": f"{t} Corp"} for t in picks],
                }
            }
        ),
        encoding="utf-8",
    )


def _fetcher(prices: dict[str, dict[str, float]]):
    def fetch(tickers: Sequence[str], start: date, end: date) -> list[dict[str, str]]:
        return [
            {"date": d, "ticker": t, "adj_close": str(px)}
            for t in tickers
            for d, px in prices.get(t, {}).items()
            if start <= date.fromisoformat(d) <= end
        ]

    return fetch


def _picks(*tickers: str) -> list[Pick]:
    return [Pick(t, f"{t} Corp") for t in tickers]


def _sell_check(month: str, *, keep: Sequence[str], sell: Sequence[str] = ()) -> SellCheck:
    """A check whose cutoffs are 10, with ``keep`` ranked 1st and ``sell`` ranked 99th."""
    ranks = {**dict.fromkeys(keep, 1), **dict.fromkeys(sell, 99)}
    stocks = {t: ListedStock(t, f"{t} Corp", rank, rank) for t, rank in ranks.items()}
    return SellCheck(month, cutoff_1y=10, cutoff_3y=10, stocks=stocks)


def test_day_one_is_a_single_point_at_cash(tmp_path: Path) -> None:
    _seed_repo(tmp_path)
    prices = {t: {"2026-11-24": 9.0, "2026-11-25": 10.0} for t in ("A", "B", "C", "ACWI")}
    res = run_live_tracker(tmp_path, today=date(2026, 11, 26), fetcher=_fetcher(prices))

    assert res.bought_window == "2026-11"
    assert res.series is not None
    assert [p.date for p in res.series.points] == [date(2026, 11, 25)]
    pt = res.series.latest
    assert pt.total == pytest.approx(100.0)
    assert pt.benchmark == pytest.approx(100.0)
    assert pt.cash == pytest.approx(100.0)
    assert res.chart_path is not None and res.chart_path.exists()
    summary = json.loads((tmp_path / "data" / "live" / "summary.json").read_text())
    assert summary["portfolio_return_pct"] == 0.0


def test_second_close_marks_holdings_and_benchmark(tmp_path: Path) -> None:
    _seed_repo(tmp_path)
    prices = {
        "A": {"2026-11-25": 10.0, "2026-11-27": 20.0},
        "B": {"2026-11-25": 10.0, "2026-11-27": 10.0},
        "C": {"2026-11-25": 10.0, "2026-11-27": 5.0},
        "ACWI": {"2026-11-25": 100.0, "2026-11-27": 101.0},
    }
    res = run_live_tracker(tmp_path, today=date(2026, 11, 27), fetcher=_fetcher(prices))
    assert res.series is not None
    pt = res.series.latest
    assert pt.date == date(2026, 11, 27)
    assert pt.holdings["A"] == pytest.approx(200.0 / 3)
    assert pt.total == pytest.approx(100.0 / 3 * (2 + 1 + 0.5))
    assert pt.benchmark == pytest.approx(101.0)
    assert [h.ticker for h in res.series.holdings] == ["A", "B", "C"]

    # Re-running is idempotent: the window is bought exactly once.
    run_live_tracker(tmp_path, today=date(2026, 11, 27), fetcher=_fetcher(prices))
    tracker = load_tracker(tmp_path / "data" / "live" / "tracker.json")
    assert len(tracker.buys) == 1


def test_new_window_waits_for_first_close_of_month() -> None:
    tracker = LiveTracker(inception=date(2026, 11, 25))
    assert queue_window_picks(tracker, "2026-11", _picks("A", "B", "C"))
    closes = {t: {date(2026, 11, 25): 10.0} for t in ("A", "B", "C", "ACWI")}
    assert settle_pending(tracker, closes)

    assert queue_window_picks(tracker, "2026-12", _picks("A", "D", "E"))
    assert not settle_pending(tracker, closes)  # no December close yet
    for t in ("A", "D", "E", "ACWI"):
        closes.setdefault(t, {})[date(2026, 12, 1)] = 12.0
    assert settle_pending(tracker, closes)
    assert tracker.buys[-1].date == date(2026, 12, 1)

    series = build_live_series(tracker, closes)
    assert series.latest.cash == pytest.approx(200.0)
    a = next(h for h in series.holdings if h.ticker == "A")
    assert a.invested == pytest.approx(200.0 / 3)


def test_old_windows_before_inception_are_ignored() -> None:
    tracker = LiveTracker(inception=date(2026, 11, 25))
    assert not queue_window_picks(tracker, "2026-10", _picks("A", "B", "C"))


def test_long_record_switches_to_month_end_after_daily_stretch() -> None:
    tracker = LiveTracker(inception=date(2026, 1, 2))
    queue_window_picks(tracker, "2026-01", _picks("A"))
    days = [date(2026, 1, 2) + timedelta(days=i) for i in range(400)]
    closes = {t: {d: 10.0 + i * 0.01 for i, d in enumerate(days)} for t in ("A", "ACWI")}
    settle_pending(tracker, closes)
    series = build_live_series(tracker, closes, daily_months=6)

    assert series.daily_through is not None
    late = [p.date for p in series.points if p.date > series.daily_through]
    assert len(late) <= 14  # one per month plus the latest close
    assert series.points[-1].date == days[-1]


def _two_month_prices() -> dict[str, dict[str, float]]:
    """A halves, B doubles and C is flat between the two buying days."""
    nov, dec, late = "2026-11-25", "2026-12-01", "2026-12-02"
    return {
        "A": {nov: 10.0, dec: 5.0, late: 50.0},
        "B": {nov: 10.0, dec: 20.0, late: 20.0},
        "C": {nov: 10.0, dec: 10.0, late: 10.0},
        "D": {nov: 7.0, dec: 8.0, late: 8.0},
        "E": {nov: 7.0, dec: 9.0, late: 9.0},
        "ACWI": {nov: 100.0, dec: 100.0, late: 100.0},
    }


def test_sells_a_failed_holding_and_reinvests_the_money(tmp_path: Path) -> None:
    _seed_repo(tmp_path)
    prices = _two_month_prices()
    run_live_tracker(tmp_path, today=date(2026, 11, 25), fetcher=_fetcher(prices), render=False)

    summary_path = tmp_path / "data" / "global" / "summary.json"
    section = {"latest_window": "2026-12", "top10": [{"ticker": t} for t in ("B", "D", "E", "C")]}
    summary_path.write_text(json.dumps({"acwi_uk_accessible": section}), encoding="utf-8")
    write_sell_check_csv(
        _sell_check("2026-12", keep=("B", "C", "D", "E"), sell=("A",)), tmp_path / LIVE_SELL_CHECK
    )
    res = run_live_tracker(
        tmp_path, today=date(2026, 12, 2), fetcher=_fetcher(prices), render=False
    )

    third = 100.0 / 3
    (sale,) = res.sold
    assert (sale.ticker, sale.date, sale.fraction) == ("A", date(2026, 12, 1), 1.0)
    assert sale.proceeds == pytest.approx(third / 2, abs=1e-3)
    assert sale.return_pct == pytest.approx(-50.0, abs=0.01)
    assert res.had_sell_check

    # $100 plus the sale money, in equal parts. The benchmark only gets the $100.
    buy = res.tracker.buys[-1]
    assert set(buy.amounts) == {"B", "D", "E"}
    assert sum(buy.amounts.values()) == pytest.approx(100.0 + third / 2, abs=1e-3)
    assert buy.benchmark_amount == 100.0

    assert res.series is not None
    sale_day = next(p for p in res.series.points if p.date == date(2026, 12, 1))
    # Selling and rebuying at the same close moves money without changing the total.
    assert sale_day.total == pytest.approx(third * (0.5 + 2 + 1) + 100.0, abs=1e-3)
    # A's later jump belongs to someone else.
    assert set(res.series.latest.holdings) == {"B", "C", "D", "E"}
    assert res.series.latest.total == pytest.approx(sale_day.total, abs=1e-3)
    assert res.series.latest.cash == 200.0
    assert sum(h.invested for h in res.series.holdings) == pytest.approx(
        200.0 - third + third / 2, abs=1e-3
    )

    saved = json.loads((tmp_path / "data" / "live" / "summary.json").read_text())
    assert [(s["ticker"], s["return_pct"]) for s in saved["sold"]] == [("A", -50.0)]
    assert load_tracker(tmp_path / "data" / "live" / "tracker.json") == res.tracker

    # The next run keeps A's saved prices, doesn't fetch it, and trades nothing twice.
    del prices["A"]
    again = run_live_tracker(
        tmp_path, today=date(2026, 12, 2), fetcher=_fetcher(prices), render=False
    )
    assert again.missing == [] and again.sold == [] and again.bought_window is None
    assert again.series is not None
    assert [p.total for p in again.series.points] == pytest.approx(
        [p.total for p in res.series.points]
    )


def test_without_this_months_check_it_buys_but_sells_nothing(tmp_path: Path) -> None:
    _seed_repo(tmp_path)
    prices = _two_month_prices()
    run_live_tracker(tmp_path, today=date(2026, 11, 25), fetcher=_fetcher(prices), render=False)
    section = {"latest_window": "2026-12", "top10": [{"ticker": t} for t in ("B", "D", "E")]}
    (tmp_path / "data" / "global" / "summary.json").write_text(
        json.dumps({"acwi_uk_accessible": section}), encoding="utf-8"
    )
    write_sell_check_csv(
        _sell_check("2026-11", keep=("B",), sell=("A",)), tmp_path / LIVE_SELL_CHECK
    )
    res = run_live_tracker(
        tmp_path, today=date(2026, 12, 1), fetcher=_fetcher(prices), render=False
    )
    assert res.bought_window == "2026-12"
    assert res.tracker.sells == []
    assert not res.had_sell_check


def test_dividend_adjusted_history_does_not_change_past_results() -> None:
    days = [date(2026, 11, 25), date(2026, 12, 1), date(2026, 12, 2)]
    closes = {t: {d: px[d.isoformat()] for d in days} for t, px in _two_month_prices().items()}
    tracker = LiveTracker(inception=days[0])
    queue_window_picks(tracker, "2026-11", _picks("A", "B", "C"))
    settle_pending(tracker, closes)
    queue_window_picks(tracker, "2026-12", _picks("B", "D", "E"))
    settle_pending(tracker, closes, _sell_check("2026-12", keep=("B", "C"), sell=("A",)))
    before = [p.total for p in build_live_series(tracker, closes).points]

    # A later dividend scales every earlier close down by the same factor.
    for ticker in ("A", "B"):
        closes[ticker] = {d: px * 0.9 for d, px in closes[ticker].items()}
    assert [p.total for p in build_live_series(tracker, closes).points] == pytest.approx(before)


def test_sells_a_stopped_stock_at_its_last_close() -> None:
    nov, dec = date(2026, 11, 25), date(2026, 12, 1)
    tracker = LiveTracker(inception=nov, names={"A": "A Corp"})
    tracker.buys.append(LiveBuy("2026-11", nov, {"A": 60.0, "B": 40.0}, 100.0))
    closes = {
        "A": {nov: 10.0, date(2026, 11, 27): 15.0},  # taken over, so no December close
        "B": {nov: 10.0, dec: 10.0},
        "C": {dec: 1.0},
        "ACWI": {nov: 1.0, dec: 1.0},
    }
    queue_window_picks(tracker, "2026-12", _picks("C"))
    assert settle_pending(tracker, closes, _sell_check("2026-12", keep=("B", "C")))
    (sale,) = tracker.sells
    assert (sale.ticker, sale.reason) == ("A", "no longer on the list")
    assert sale.proceeds == pytest.approx(90.0)
    assert tracker.cost_basis() == pytest.approx({"B": 40.0, "C": 190.0})
    assert list(tracker.cost_basis(before="2026-12")) == ["A", "B"]


def test_cap_trims_and_moves_on_to_the_next_pick_after_two_years() -> None:
    first, later = date(2024, 12, 2), date(2026, 12, 1)
    tracker = LiveTracker(inception=first)
    held = {t: 10.0 for t in "ABCDEFGHI"}
    tracker.buys.append(LiveBuy("2024-12", first, {"WIN": 10.0, **held}, 100.0))
    closes = {t: {first: 1.0, later: 1.0} for t in [*held, "NEW", "NEXT", "LAST", "ACWI"]}
    closes["WIN"] = {first: 1.0, later: 11.0}  # 110 of 200, so 55%
    queue_window_picks(tracker, "2026-12", _picks("WIN", "NEW", "NEXT", "LAST"))
    everything = [*held, "WIN", "NEW", "NEXT", "LAST"]
    assert settle_pending(tracker, closes, _sell_check("2026-12", keep=everything))

    (trim,) = tracker.sells
    assert trim.ticker == "WIN" and trim.reason == "trimmed back to 25% of the portfolio"
    assert trim.proceeds == pytest.approx(60.0, abs=1e-3)
    # Buying more WIN would take it past 25% again, so the backup gets its share.
    assert list(tracker.buys[-1].amounts) == ["NEW", "NEXT", "LAST"]
    series = build_live_series(tracker, closes)
    assert series.latest.holdings["WIN"] == pytest.approx(50.0, abs=1e-3)
    assert series.latest.total == pytest.approx(300.0, abs=1e-3)
    win = next(h for h in series.holdings if h.ticker == "WIN")
    assert win.return_pct == pytest.approx(1000.0, abs=0.1)  # unchanged by selling part of it


def test_shares_not_on_trading_212_are_passed_over_even_once_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracker = LiveTracker(inception=date(2026, 11, 25))
    # Queued by an older version, without backups.
    tracker.pending = {"window": "2026-12", "tickers": ["A", "B", "C"], "on_or_after": "2026-12-01"}
    ranked = _picks("A", "B", "C", "D", "E")
    assert queue_window_picks(tracker, "2026-12", ranked)
    assert tracker.pending["backups"] == ["D", "E"]
    assert not queue_window_picks(tracker, "2026-12", ranked)

    monkeypatch.setitem(NOT_ON_TRADING_212, "C", "CFD only")
    assert queue_window_picks(tracker, "2026-12", ranked)
    assert tracker.pending["tickers"] == ["A", "B", "D"]
    closes = {t: {date(2026, 12, 1): 1.0} for t in ("A", "B", "D", "ACWI")}
    assert settle_pending(tracker, closes)
    assert tracker.names == {t: f"{t} Corp" for t in ("A", "B", "D")}


def test_a_share_queued_by_mistake_leaves_no_prices_behind(tmp_path: Path) -> None:
    _seed_repo(tmp_path)
    closes = tmp_path / "data" / "live" / "daily_closes.csv"
    closes.write_text("date,ticker,adj_close\n2026-11-25,ORNBV.HE,60.0\n", encoding="utf-8")
    prices = {t: {"2026-11-25": 10.0} for t in ("A", "B", "C", "ACWI")}
    run_live_tracker(tmp_path, today=date(2026, 11, 25), fetcher=_fetcher(prices), render=False)
    assert {line.split(",")[1] for line in closes.read_text().splitlines()[1:]} == set(prices)


def test_waits_for_a_day_every_pick_trades() -> None:
    tracker = LiveTracker(inception=date(2026, 11, 25))
    queue_window_picks(tracker, "2026-12", _picks("US", "HOLIDAY"))
    d1, d2, d3 = (date(2026, 12, d) for d in (1, 2, 3))
    closes = {
        "US": {d1: 1.0, d3: 1.0},  # shut on the 2nd
        "HOLIDAY": {d2: 1.0, d3: 1.0},  # shut on the 1st
        "ACWI": {d1: 1.0, d2: 1.0, d3: 1.0},
    }
    assert settle_pending(tracker, closes)
    assert tracker.buys[-1].date == d3


def test_overseas_prices_are_converted_to_dollars(tmp_path: Path) -> None:
    _seed_repo(tmp_path)
    picks = [{"ticker": "A"}, {"ticker": "B"}, {"ticker": "EU.PA", "currency": "EUR"}]
    section = {"latest_window": "2026-11", "top10": picks}
    (tmp_path / "data" / "global" / "summary.json").write_text(
        json.dumps({"acwi_uk_accessible": section}), encoding="utf-8"
    )
    d1, d2 = "2026-11-25", "2026-11-26"
    prices = {t: {d1: 10.0, d2: 10.0} for t in ("A", "B", "EU.PA", "ACWI")}
    prices["USDEUR=X"] = {"2026-11-24": 0.8, d2: 0.5}  # the euro goes from $1.25 to $2
    res = run_live_tracker(
        tmp_path, today=date(2026, 11, 26), fetcher=_fetcher(prices), render=False
    )
    assert res.tracker.currencies == {"EU.PA": "EUR"}
    assert res.series is not None
    assert res.series.latest.holdings["EU.PA"] == pytest.approx(100.0 / 3 * 2.0 / 1.25)

    # Without an exchange rate, keep the last converted prices rather than mix currencies.
    del prices["USDEUR=X"]
    again = run_live_tracker(
        tmp_path, today=date(2026, 11, 26), fetcher=_fetcher(prices), render=False
    )
    assert again.missing == ["EU.PA"]
    assert again.series is not None
    assert again.series.latest.holdings == pytest.approx(res.series.latest.holdings)


def test_squarify_preserves_area_and_bounds() -> None:
    vals = [50.0, 30.0, 20.0]
    rects = _squarify(vals, 0.0, 0.0, 1.0, 1.0)
    for v, (x, y, w, h) in zip(vals, rects, strict=True):
        assert w * h == pytest.approx(v / 100.0)
        assert x >= 0.0 and x + w <= 1.0 + 1e-9
        assert y >= 0.0 and y + h <= 1.0 + 1e-9
