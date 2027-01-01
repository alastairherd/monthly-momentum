"""Tests for the sell check, its timetable and the 25% cap."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from monthly_momentum.backtest.data import PricePoint
from monthly_momentum.normalize import add_months
from monthly_momentum.quality_momentum import rank_quality_momentum
from monthly_momentum.sell_check import (
    HoldingCheck,
    ListedStock,
    SellCheck,
    Verdict,
    choose_buys,
    is_sell_month,
    next_sell_month,
    plan_sales,
    read_sell_check_csv,
    write_sell_check_csv,
)


def _check(*stocks: ListedStock, month: str = "2027-01") -> SellCheck:
    return SellCheck(month, cutoff_1y=20, cutoff_3y=10, stocks={s.ticker: s for s in stocks})


def test_sells_only_when_outside_the_cutoff_on_both_scores() -> None:
    check = _check(
        ListedStock("BOTH", "Both", 20, 10),
        ListedStock("YEAR1", "Year One", 20, 11),
        ListedStock("YEAR3", "Year Three", 21, 10),
        ListedStock("YOUNG", "Too New For A 3-Year Score", 21, None),
        ListedStock("OUT", "Out", 21, 11),
        ListedStock("BLANK", "No Accounts", None, None),
    )
    verdicts = {t: check.check(t, first_bought="2026-01").verdict for t in check.stocks}
    assert verdicts == {
        "BOTH": Verdict.KEEP,
        "YEAR1": Verdict.KEEP,
        "YEAR3": Verdict.KEEP,
        "YOUNG": Verdict.SELL,
        "OUT": Verdict.SELL,
        "BLANK": Verdict.REVIEW,  # missing data is never a reason to sell
    }
    gone = check.check("LEFT", "Left The Index", "2026-01")
    assert (gone.verdict, gone.reason, gone.listed_as) == (
        Verdict.SELL,
        "no longer on the list",
        None,
    )


def test_the_next_date_a_share_can_be_sold() -> None:
    assert [m for m in range(1, 13) if is_sell_month(f"2027-{m:02d}")] == [1, 7]
    assert next_sell_month("2027-01") == "2027-01"
    assert next_sell_month("2027-02") == "2027-07"
    assert next_sell_month("2027-08") == "2028-01"
    # Six months count from the month it was first bought.
    assert next_sell_month("2027-01", "2026-07") == "2027-01"
    assert next_sell_month("2027-01", "2026-08") == "2027-07"
    assert next_sell_month("2027-02", "2027-02") == "2028-01"


@pytest.mark.parametrize(
    ("month", "first_bought", "verdict", "ending"),
    [
        ("2027-01", "2026-07", Verdict.SELL, ""),
        ("2027-01", "2026-12", Verdict.HOLD, ", but can't be sold before July 2027"),
        ("2027-06", "2020-01", Verdict.HOLD, ", but can't be sold before July 2027"),
        ("2027-06", None, Verdict.HOLD, ", but can't be sold before July 2027"),
        # It may still be in its first six months, so a person decides.
        ("2027-01", None, Verdict.REVIEW, ", so sell it if you've had it for 6 months"),
        ("2027-01", "", Verdict.REVIEW, ", so sell it if you've had it for 6 months"),
    ],
)
def test_a_share_that_fails_waits_until_it_can_be_sold(
    month: str, first_bought: str | None, verdict: Verdict, ending: str
) -> None:
    check = _check(ListedStock("OUT", "Out", 21, 11), ListedStock("IN", "In", 1, 1), month=month)
    failed = check.check("OUT", first_bought=first_bought)
    assert (failed.verdict, failed.reason) == (
        verdict,
        f"outside the top 20% on both scores{ending}",
    )
    assert check.check("LEFT", first_bought=first_bought).verdict is verdict
    assert check.check("IN", first_bought=first_bought).verdict is Verdict.KEEP


def test_finds_a_holding_under_another_ticker() -> None:
    check = _check(
        ListedStock("ORNBV.HE", "ORION CLASS B", 3, 8),
        ListedStock("NEWCO", "RENAMED PLC", 5, 5),
        ListedStock("TWIN1", "TWIN", 1, 1),
        ListedStock("TWIN2", "TWIN", 1, 1),
        ListedStock("ABC.L", "ALPHABETICAL PLC", 1, 1),
    )
    # A broker that leaves off the exchange, and a company that changed ticker.
    assert check.check("ORNBV", "Orion").listed_as == "ORNBV.HE"
    assert check.check("OLDCO", "Renamed plc").listed_as == "NEWCO"
    # Not enough to go on: two matches, a different company, or no name.
    assert check.find("TWIN", "Twin") is None
    assert check.find("ABC", "Another Business Corp") is None
    assert check.find("ORNBV") is None


def test_cap_trims_from_month_24_against_everything_held() -> None:
    values = {"BIG": 60.0, "FAILED": 20.0, "SMALL": 20.0}
    checks = [
        HoldingCheck("BIG", "Big", Verdict.KEEP, ""),
        HoldingCheck("FAILED", "Failed", Verdict.SELL, "outside"),
        HoldingCheck("SMALL", "Small", Verdict.KEEP, ""),
    ]
    assert [s.ticker for s in plan_sales(checks, values, 23)] == ["FAILED"]
    assert [s.ticker for s in plan_sales(checks, values, None)] == ["FAILED"]

    failed, trim = plan_sales(checks, values, 24)
    assert (failed.ticker, failed.fraction) == ("FAILED", 1.0)
    # 25% of all 100, including the holding being sold, because that money stays invested.
    assert trim.ticker == "BIG"
    assert values["BIG"] * (1.0 - trim.fraction) == pytest.approx(25.0)

    # A failed holding above the cap is sold once, in full.
    checks[0] = HoldingCheck("BIG", "Big", Verdict.SELL, "outside")
    assert [(s.ticker, s.fraction) for s in plan_sales(checks, values, 24)] == [
        ("BIG", 1.0),
        ("FAILED", 1.0),
    ]


def test_buys_pass_over_a_pick_that_would_go_above_the_cap() -> None:
    held = {"A": 24.0, "B": 10.0, "X": 56.0}
    ranked = ["A", "B", "C", "D"]
    # Total 100 after a deposit of 10, so 3.33 more takes A to 27%.
    assert choose_buys(ranked, held, 10.0, top_n=3, months_invested=24) == ["B", "C", "D"]
    assert choose_buys(ranked, held, 10.0, top_n=3, months_invested=23) == ["A", "B", "C"]


def test_matches_the_ranking_it_was_built_from_and_survives_a_round_trip(tmp_path: Path) -> None:
    months = [add_months("2023-01", i) for i in range(37)]
    prices = {
        f"S{n:02d}": {
            m: PricePoint(date(int(m[:4]), int(m[5:]), 1), m, f"S{n:02d}", px, px)
            for i, m in enumerate(months)
            if (px := 100.0 * (1.0 + 0.002 * n) ** i) and (n != 7 or i > 20)
        }
        for n in range(20)
    }
    accounts = {f"S{n:02d}": (0.1 + 0.03 * ((n * 7) % 20), 0.1 + 0.02 * n) for n in range(19)}
    ranking = rank_quality_momentum(
        prices,
        window_month="2026-02",
        signal_month="2026-01",
        fundamentals=accounts,
        fundamentals_month="2025-07",
    )
    members = {**{t: f"{t} plc" for t in prices}, "NOPRICE": "No Price plc"}
    check = SellCheck.from_ranking(ranking, members)
    for ticker in accounts:
        assert (check.check(ticker).verdict is Verdict.KEEP) == ranking.is_retained(ticker)
    assert check.check("S19").verdict is Verdict.REVIEW  # no accounts
    assert check.check("NOPRICE").verdict is Verdict.REVIEW

    path = tmp_path / "rankings" / "sell_check.csv"
    assert read_sell_check_csv(path) is None
    write_sell_check_csv(check, path)
    assert read_sell_check_csv(path) == check
