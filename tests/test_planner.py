"""Tests for monthly cash allocation planner and Rule 8 fees."""

from __future__ import annotations

import pytest

from monthly_momentum.models import Holding, HoldingStatus, RankingResult, SecurityMetric
from monthly_momentum.planner import apply_plan_to_holdings, build_monthly_plan
from monthly_momentum.ranking import rank_securities
from monthly_momentum.sell_check import ListedStock, SellCheck


def test_monthly_plan_equal_split_fees_and_warnings() -> None:
    ranking = rank_securities(
        [
            SecurityMetric("NVDA", "NVIDIA", "S&P 500", 500.0, 12.0, "total_return", "test"),
            SecurityMetric("AVGO", "Broadcom", "S&P 500", 300.0, 5.0, "total_return", "test"),
            SecurityMetric("LLY", "Eli Lilly", "S&P 500", 200.0, 3.0, "total_return", "test"),
        ],
        month="2026-11",
        top_n=3,
    )
    holdings = [
        Holding("NVDA", "NVIDIA", "S&P 500", "2025-01-02", "2026-10", HoldingStatus.HOLDING),
        Holding("OLD", "Old Winner", "S&P 500", "2018-01-02", "2020-11", HoldingStatus.HOLDING),
    ]

    plan = build_monthly_plan(
        ranking=ranking,
        holdings=holdings,
        contribution=500.0,
        rule6_cash=100.0,
        takeover_cash=300.0,
        currency="GBP",
        market="us",
    )

    assert plan.total_investable == 900.0
    assert plan.fee_pct == 0.15
    assert len(plan.allocations) == 3
    assert plan.allocations[0].gross_amount == 300.0
    assert plan.allocations[0].estimated_fee == pytest.approx(0.45, abs=0.01)
    assert plan.allocations[0].already_held is True
    assert plan.allocations[1].already_held is False

    uk_plan = build_monthly_plan(ranking=ranking, holdings=[], contribution=600.0, market="uk")
    assert uk_plan.fee_pct == 0.50
    assert uk_plan.allocations[0].estimated_fee == pytest.approx(1.0, abs=0.01)

    agg_ranking = rank_securities(
        [SecurityMetric("NVDA", "NVIDIA", "S&P 500", 500.0, 12.0, "total_return", "test")],
        month="2026-11",
        top_n=1,
    )
    agg_plan = build_monthly_plan(agg_ranking, holdings=[], contribution=500.0)
    assert any("-76%" in w for w in agg_plan.warnings)


def _ranking(*tickers: str) -> RankingResult:
    """A ranking in the given order."""
    metrics = [
        SecurityMetric(t, f"{t} Corp", "World", 900.0 - i, 1.0, "total_return", "test")
        for i, t in enumerate(tickers)
    ]
    return rank_securities(metrics, month="2027-01", top_n=3)


def _held(ticker: str, name: str, value: float | None, first_bought: str = "2026-05-01") -> Holding:
    return Holding(ticker, name, "", first_bought, "", HoldingStatus.HOLDING, value=value)


def _check(month: str = "2027-01", **ranks: int) -> SellCheck:
    stocks = {
        t.replace("_", "."): ListedStock(t.replace("_", "."), f"{t.split('_')[0]} Corp", r, r)
        for t, r in ranks.items()
    }
    return SellCheck(month, cutoff_1y=10, cutoff_3y=10, stocks=stocks)


def test_sale_money_joins_the_months_buys() -> None:
    plan = build_monthly_plan(
        _ranking("A", "NOISA.HE", "B", "C"),
        holdings=[_held("OUT", "OUT Corp", 40.0), _held("B", "B Corp", 60.0)],
        contribution=100.0,
        sell_check=_check(A=1, NOISA_HE=2, B=3, C=4, OUT=99),
        months_invested=2,
        skip=["NOISA.HE"],
    )
    assert [(s.ticker, s.fraction) for s in plan.sales] == [("OUT", 1.0)]
    assert plan.sale_proceeds == pytest.approx(39.94)  # 40 less 0.15%
    assert plan.total_investable == pytest.approx(139.94)
    assert [(a.ticker, a.already_held) for a in plan.allocations] == [
        ("A", False),
        ("B", True),
        ("C", False),
    ]
    assert plan.allocations[0].gross_amount == pytest.approx(46.65)
    assert plan.rule6_recommendations == [] and plan.warnings == []


def test_cap_uses_the_brokers_values_and_tickers() -> None:
    check = _check(WIN_HE=1, A=2, B=3, C=4, D=5)
    holdings = [_held("WIN", "WIN Corp", 300.0), *[_held(t, f"{t} Corp", 100.0) for t in "ABCD"]]
    ranking = _ranking("WIN.HE", "A", "B", "C")
    capped = build_monthly_plan(
        ranking, holdings, contribution=100.0, sell_check=check, months_invested=24, market="uk"
    )
    (trim,) = capped.sales
    assert trim.ticker == "WIN"
    assert capped.sale_proceeds == pytest.approx(300.0 - 0.25 * 700.0)  # no stamp duty on sales
    assert [a.ticker for a in capped.allocations] == ["A", "B", "C"]

    # Between January and July nothing is trimmed, but it still doesn't buy more of it.
    check.month = "2027-02"
    between = build_monthly_plan(
        ranking, holdings, contribution=100.0, sell_check=check, months_invested=25
    )
    assert between.sales == []
    assert [a.ticker for a in between.allocations] == ["A", "B", "C"]

    check.month = "2027-01"
    early = build_monthly_plan(
        ranking, holdings, contribution=100.0, sell_check=check, months_invested=23
    )
    assert early.sales == []
    assert [a.ticker for a in early.allocations] == ["WIN.HE", "A", "B"]
    assert early.allocations[0].already_held


def test_plan_says_when_it_cannot_tell() -> None:
    check = _check(A=1, B=2, C=3, OUT=99)
    check.stocks["GAP"] = ListedStock("GAP", "GAP Corp", None, None)
    holdings = [_held(t, f"{t} Corp", None) for t in ("OUT", "GAP", "GONE")]
    holdings.append(_held("MOVED", "MOVED Corp", None, first_bought=""))
    plan = build_monthly_plan(
        _ranking("A", "B", "C"), holdings, contribution=90.0, sell_check=check
    )
    assert [s.ticker for s in plan.sales] == ["OUT", "GONE"]  # the others are held for a look
    assert plan.total_investable == 90.0
    text = " ".join(plan.warnings)
    assert "GONE, MOVED: not on this list" in text
    assert "GAP: no score this month" in text
    assert "MOVED: fails the check, but the plan doesn't know when you bought it" in text
    assert "--sale-cash" in text and "--started" in text


def test_a_share_too_new_to_sell_is_held_without_fuss() -> None:
    plan = build_monthly_plan(
        _ranking("A", "B", "C"),
        holdings=[_held("GONE", "GONE Corp", 40.0, first_bought="2026-12-01")],
        contribution=90.0,
        sell_check=_check(A=1, B=2, C=3),
        months_invested=1,
    )
    assert plan.sales == [] and plan.warnings == []
    assert plan.total_investable == 90.0
    (held,) = plan.checks
    assert held.reason == "no longer on the list, but can't be sold before July 2027"


def test_saving_a_plan_records_buys_and_optionally_sales() -> None:
    plan = build_monthly_plan(
        _ranking("A", "B", "C"),
        holdings := [_held("OUT", "OUT Corp", 40.0), _held("A", "A Corp", 60.0)],
        contribution=100.0,
        sell_check=_check(A=1, B=2, C=3, OUT=99),
        months_invested=2,
    )
    kept = apply_plan_to_holdings(holdings, plan, "2027-01-04", apply_sells=False)
    assert [(h.ticker, h.status.value) for h in kept] == [
        ("OUT", "holding"),
        ("A", "holding"),
        ("B", "holding"),
        ("C", "holding"),
    ]
    sold = apply_plan_to_holdings(holdings, plan, "2027-01-04", apply_sells=True)
    assert sold[0].status is HoldingStatus.SOLD
    assert sold[0].notes == "Sold 2027-01: outside the top 20% on both scores"
    assert holdings[0].status is HoldingStatus.HOLDING  # the original list is untouched
