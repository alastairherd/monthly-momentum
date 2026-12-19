"""Tests for monthly point-in-time accounting fundamentals snapshots."""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import yfinance as yf
from typer.testing import CliRunner

from monthly_momentum.cli import app
from monthly_momentum.fundamentals import (
    FUNDAMENTAL_SNAPSHOT_COLUMNS,
    AnnualAccount,
    FundamentalRecord,
    FundamentalsRefreshResult,
    extract_annual_accounts,
    fetch_ticker_fundamentals,
    refresh_fundamentals_snapshots,
    resolve_snapshot_month,
    update_annual_accounts,
    update_fundamentals_snapshots,
)


def test_fetch_ticker_fundamentals_metrics_and_jpm_style_financial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeTicker:
        def __init__(self, symbol: str) -> None:
            self.symbol = symbol
            if symbol == "AAPL":
                self.info: dict[str, Any] = {
                    "currency": "USD",
                    "financialCurrency": "USD",
                    "marketCap": 3_000_000.0,
                    "enterpriseValue": 3_100_000.0,
                    "totalRevenue": 1_000.0,
                    "grossProfits": 480.0,
                    "grossMargins": 0.48,
                    "operatingMargins": 0.30,
                    "profitMargins": 0.25,
                    "returnOnEquity": 1.20,
                    "returnOnAssets": 0.22,
                    "trailingPE": 30.0,
                    "priceToBook": 40.0,
                }
                self.balance_sheet = pd.DataFrame(
                    {
                        pd.Timestamp("2025-09-30"): [750.0],
                        pd.Timestamp("2026-09-30"): [800.0],
                    },
                    index=["Total Assets"],
                )
            elif symbol == "JPM":
                self.info = {
                    "currency": "USD",
                    "financialCurrency": "USD",
                    "marketCap": 700_000.0,
                    "totalRevenue": 200.0,
                    "grossProfits": 200.0,
                    "grossMargins": 0.0,
                    "operatingMargins": 0.45,
                    "profitMargins": 0.34,
                }
                self.balance_sheet = pd.DataFrame(
                    {pd.Timestamp("2025-12-31"): [4_000.0]},
                    index=["Total Assets"],
                )
            else:
                raise AssertionError(f"Unexpected symbol {symbol}")

    monkeypatch.setattr(yf, "Ticker", FakeTicker)

    aapl = fetch_ticker_fundamentals("aapl", "2026-12", date(2026, 12, 17), retries=0)
    assert aapl is not None
    assert aapl.ticker == "AAPL"
    assert aapl.fiscal_period_end == "2026-09-30"
    assert aapl.total_assets == pytest.approx(800.0)
    assert aapl.gp_to_assets == pytest.approx(480.0 / 800.0)
    assert aapl.operating_income == pytest.approx(300.0)
    assert aapl.gross_margin == pytest.approx(0.48)

    # Financial stock with grossMargins == 0.0 preserves 0.0 while still computing gp_to_assets.
    jpm = fetch_ticker_fundamentals("JPM", "2026-12", date(2026, 12, 17), retries=0)
    assert jpm is not None
    assert jpm.gross_margin == pytest.approx(0.0)
    assert jpm.gp_to_assets == pytest.approx(200.0 / 4_000.0)
    assert jpm.fiscal_period_end == "2025-12-31"


def test_fetch_ticker_fundamentals_statement_and_epoch_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epoch_end = int(datetime(2026, 9, 30, tzinfo=UTC).timestamp())

    class FallbackTicker:
        def __init__(self, symbol: str) -> None:
            self.symbol = symbol
            if symbol == "BRK-B":
                self.info: dict[str, Any] = {
                    "currency": "USD",
                    "marketCap": 900_000.0,
                    "operatingMargins": 0.20,
                    "mostRecentQuarter": epoch_end,
                }
                self.balance_sheet = pd.DataFrame()
                self.quarterly_balance_sheet = pd.DataFrame()
                self.income_stmt = pd.DataFrame(
                    {"2026-09-30": [500.0, 200.0, 100.0]},
                    index=["Total Revenue", "Gross Profit", "Operating Income"],
                )
            else:
                self.info = {
                    "currency": "EUR",
                    "marketCap": 50_000.0,
                    "totalRevenue": 400.0,
                    "grossProfits": 240.0,
                }
                self.balance_sheet = pd.DataFrame()
                self.quarterly_balance_sheet = pd.DataFrame(
                    {pd.Timestamp("2026-06-30"): [float("nan"), 600.0]},
                    index=["Other", "TotalAssets"],
                )

    monkeypatch.setattr(yf, "Ticker", FallbackTicker)

    brk = fetch_ticker_fundamentals("BRK.B", "2026-12", date(2026, 12, 17), retries=0)
    assert brk is not None
    assert brk.ticker == "BRK.B"
    assert brk.financial_currency == "USD"
    assert brk.fiscal_period_end == "2026-09-30"
    assert brk.total_revenue == pytest.approx(500.0)
    assert brk.gross_profit == pytest.approx(200.0)
    assert brk.operating_income == pytest.approx(100.0)
    assert brk.gross_margin == pytest.approx(0.40)

    asml = fetch_ticker_fundamentals("ASML.AS", "2026-12", date(2026, 12, 17), retries=0)
    assert asml is not None
    assert asml.total_assets == pytest.approx(600.0)
    assert asml.fiscal_period_end == "2026-06-30"
    assert asml.gp_to_assets == pytest.approx(240.0 / 600.0)
    assert asml.gross_margin == pytest.approx(0.60)


def test_update_fundamentals_snapshots_appends_sorts_and_merges_non_destructively(
    tmp_path: Path,
) -> None:
    snap_path = tmp_path / "data" / "fundamentals_snapshots.csv"

    dec_records = [
        FundamentalRecord("2026-12", "2026-12-17", "MSFT", gross_margin=0.68, gp_to_assets=0.31),
        FundamentalRecord("2026-12", "2026-12-17", "AAPL", gross_margin=0.48, gp_to_assets=0.58),
    ]
    n1 = update_fundamentals_snapshots(snap_path, "2026-12", dec_records)
    assert n1 == 2

    # Partial retry in same month only returns AAPL (updated) — MSFT must remain preserved!
    dec_retry = [
        FundamentalRecord("2026-12", "2026-12-18", "AAPL", gross_margin=0.49, gp_to_assets=0.59),
    ]
    n2 = update_fundamentals_snapshots(snap_path, "2026-12", dec_retry)
    assert n2 == 2

    # Next month appends cleanly.
    jan_records = [
        FundamentalRecord("2027-01", "2027-01-02", "AAPL", gross_margin=0.50, gp_to_assets=0.60),
    ]
    n3 = update_fundamentals_snapshots(snap_path, "2027-01", jan_records)
    assert n3 == 3

    with snap_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == FUNDAMENTAL_SNAPSHOT_COLUMNS
        rows = list(reader)

    assert [(r["snapshot_month"], r["ticker"]) for r in rows] == [
        ("2026-12", "AAPL"),
        ("2026-12", "MSFT"),
        ("2027-01", "AAPL"),
    ]
    assert rows[0]["gross_margin"] == "0.490000"
    assert rows[1]["gross_margin"] == "0.680000"


def test_refresh_fundamentals_snapshots_deduplicates_aligns_month_and_guards_coverage(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    global_dir = data_dir / "global"
    data_dir.mkdir(parents=True)
    global_dir.mkdir(parents=True)

    (data_dir / "constituents.csv").write_text(
        "ticker,name,sector\nAAPL,Apple,Tech\nMSFT,Microsoft,Tech\n",
        encoding="utf-8",
    )
    (global_dir / "acwi_constituents.csv").write_text(
        "ticker,name\nAAPL,Apple\nAZN.L,AstraZeneca\n",
        encoding="utf-8",
    )
    (global_dir / "constituents.csv").write_text(
        "ticker,name\nAZN.L,AstraZeneca\nRY.TO,Royal Bank\n",
        encoding="utf-8",
    )
    (data_dir / "constituent_snapshots.csv").write_text(
        "snapshot_month,ticker,name\n2026-11,AAPL,Apple\n2026-12,AAPL,Apple\n",
        encoding="utf-8",
    )

    assert resolve_snapshot_month(tmp_path, None, date(2026, 12, 17)) == "2026-12"

    seen_calls: list[str] = []

    def fake_fetcher(
        ticker: str, snapshot_month: str, fetched_on: date
    ) -> FundamentalRecord | None:
        seen_calls.append(ticker)
        return FundamentalRecord(
            snapshot_month=snapshot_month,
            fetched_on=fetched_on.isoformat(),
            ticker=ticker,
            market_cap=1000.0,
            gross_margin=0.5,
            annual_accounts=(AnnualAccount("2025-12-31", 0.5, 0.3),),
        )

    res = refresh_fundamentals_snapshots(
        root_dir=tmp_path,
        as_of=date(2026, 12, 17),
        max_workers=2,
        fetcher=fake_fetcher,
    )
    assert res.snapshot_month == "2026-12"
    assert res.us_requested == 2
    assert res.us_captured == 2
    assert res.global_requested == 3
    assert res.global_captured == 3
    assert sorted(seen_calls) == ["AAPL", "AZN.L", "MSFT", "RY.TO"]

    assert (data_dir / "fundamentals_snapshots.csv").exists()
    assert (global_dir / "fundamentals_snapshots.csv").exists()

    assert res.us_annual == 2
    with (data_dir / "annual_accounts.csv").open(encoding="utf-8", newline="") as fh:
        assert [r["ticker"] for r in csv.DictReader(fh)] == ["AAPL", "AZN.L", "MSFT", "RY.TO"]

    def no_accounts_fetcher(
        ticker: str, snapshot_month: str, fetched_on: date
    ) -> FundamentalRecord:
        return FundamentalRecord(snapshot_month, fetched_on.isoformat(), ticker, market_cap=1.0)

    with pytest.raises(RuntimeError, match="annual accounts coverage too low"):
        refresh_fundamentals_snapshots(
            root_dir=tmp_path, as_of=date(2026, 12, 17), fetcher=no_accounts_fetcher
        )

    # Coverage guard raises when US capture drops below threshold.
    def failing_fetcher(
        ticker: str, snapshot_month: str, fetched_on: date
    ) -> FundamentalRecord | None:
        return None

    with pytest.raises(RuntimeError, match="US fundamentals coverage too low"):
        refresh_fundamentals_snapshots(
            root_dir=tmp_path,
            as_of=date(2026, 12, 17),
            min_us_coverage_pct=50.0,
            fetcher=failing_fetcher,
        )


def test_annual_accounts_match_compustat_definitions(tmp_path: Path) -> None:
    def statement(rows: dict[str, float]) -> pd.DataFrame:
        return pd.DataFrame({pd.Timestamp("2025-12-31"): rows})

    assets = statement({"Total Assets": 1_000.0})
    # Depreciation hidden inside cost of revenue is added back...
    rows = {"Gross Profit": 600.0, "Cost Of Revenue": 400.0, "Reconciled Depreciation": 50.0}
    (hidden,) = extract_annual_accounts(statement(rows), assets)
    assert (hidden.gross_margin, hidden.gp_to_assets) == pytest.approx((0.65, 0.65))
    # ...but not when the income statement already shows it as its own line.
    rows["Depreciation And Amortization In Income Statement"] = 50.0
    (shown,) = extract_annual_accounts(statement(rows), assets)
    assert shown.gross_margin == pytest.approx(0.60)

    # Depreciation bigger than half the cost of sales must sit elsewhere, so leave it out.
    rows = {"Gross Profit": 800.0, "Cost Of Revenue": 200.0, "Reconciled Depreciation": 150.0}
    (pharma,) = extract_annual_accounts(statement(rows), assets)
    assert pharma.gross_margin == pytest.approx(0.80)

    # Banks have no gross profit: pre-tax profit before overheads, over revenue plus interest paid.
    bank = statement(
        {
            "Operating Revenue": 100.0,
            "Interest Income": 120.0,
            "Net Interest Income": 60.0,
            "Pretax Income": 40.0,
            "Selling General And Administration": 35.0,
            "Reconciled Depreciation": 5.0,
        }
    )
    (jpm,) = extract_annual_accounts(bank, assets)
    assert (jpm.gross_margin, jpm.gp_to_assets) == pytest.approx((80.0 / 160.0, 0.08))
    assert extract_annual_accounts(None, assets) == ()

    # Years already stored keep their first-seen values.
    path = tmp_path / "annual_accounts.csv"
    for margin in (0.50, 0.99):
        record = FundamentalRecord(
            "2026-12",
            "2026-12-17",
            "AAPL",
            annual_accounts=(AnnualAccount("2025-09-30", margin, 0.6),),
        )
        assert update_annual_accounts(path, [record], date(2026, 12, 17)) == 1
    assert "AAPL,2025-09-30,0.500000,0.600000,2026-12-17" in path.read_text(encoding="utf-8")


def test_cli_fundamentals_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_refresh(**kwargs: Any) -> FundamentalsRefreshResult:
        return FundamentalsRefreshResult(
            snapshot_month="2026-12",
            fetched_on="2026-12-17",
            us_requested=503,
            us_captured=500,
            global_requested=2200,
            global_captured=2150,
            us_path=tmp_path / "data" / "fundamentals_snapshots.csv",
            global_path=tmp_path / "data" / "global" / "fundamentals_snapshots.csv",
        )

    monkeypatch.setattr("monthly_momentum.cli.refresh_fundamentals_snapshots", fake_refresh)
    runner = CliRunner()
    res = runner.invoke(
        app,
        ["fundamentals", "--root", str(tmp_path), "--with-global", "--max-workers", "4"],
    )
    assert res.exit_code == 0
    assert "2026-12" in res.stdout
    assert "500/503" in res.stdout
    assert "2150/2200" in res.stdout
