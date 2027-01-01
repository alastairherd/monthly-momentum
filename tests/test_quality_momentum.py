"""Tests for Quality + 1-Year Smooth Momentum ranking, retention, CLI, and reporting."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from monthly_momentum.acwi import AcwiConstituent, write_acwi_constituents_csv
from monthly_momentum.backtest.data import PricePoint
from monthly_momentum.cli import app
from monthly_momentum.normalize import add_months
from monthly_momentum.quality_momentum import (
    QUALITY_MOMENTUM_RULE,
    load_annual_accounts,
    percentile_ranks,
    rank_quality_momentum,
    read_pre_ranked_qm_csv,
    write_qm_ranking_csv,
)
from monthly_momentum.report import README_END_MARKER, README_START_MARKER, rebuild_public_reports
from monthly_momentum.sell_check import SellCheck, read_sell_check_csv, write_sell_check_csv

runner = CliRunner()


def test_percentile_ranks_handles_ties_and_singletons() -> None:
    assert percentile_ranks([]) == []
    assert percentile_ranks([42.0]) == [1.0]

    # Financials often share tied 0.0 gross margins; midpoint rank treats ties symmetrically.
    ranks = percentile_ranks([0.0, 0.0, 0.4, 0.8])
    assert ranks == pytest.approx([1.0 / 6.0, 1.0 / 6.0, 2.0 / 3.0, 1.0])


def test_rank_quality_momentum_scores_short_history_and_forgiving_retention() -> None:
    months_37 = [add_months("2023-11", i) for i in range(37)]  # 2023-11..2026-11
    prices: dict[str, dict[str, PricePoint]] = {}

    # 1. YOUNG (<36m history): 18 bars with strong 12-1m + high quality, but flat final month
    #    (final month reversal shouldn't hurt 12-1m!).
    young_map: dict[str, PricePoint] = {}
    for idx, m in enumerate(months_37[-18:]):
        yr, mo = int(m[:4]), int(m[5:7])
        px = 100.0 * (1.06**idx) if idx < 17 else 100.0 * (1.06**16) * 0.99
        young_map[m] = PricePoint(
            dt=date(yr, mo, 1), month=m, ticker="YOUNG", close=px, adj_close=px
        )
    prices["YOUNG"] = young_map

    # 2. Compounder fading on 1Y (flat over past year) but still strong over 3Y -> saved by 3Y Q+M.
    fade_map: dict[str, PricePoint] = {}
    for idx, m in enumerate(months_37):
        yr, mo = int(m[:4]), int(m[5:7])
        px = 100.0 * (1.12**idx) if idx < 24 else 100.0 * (1.12**23) * (0.998 ** (idx - 23))
        fade_map[m] = PricePoint(
            dt=date(yr, mo, 1), month=m, ticker="FADE1Y", close=px, adj_close=px
        )
    prices["FADE1Y"] = fade_map

    # 3. Four weaker peers with 37m histories to populate the distribution.
    rates = {"PEER1": 1.03, "PEER2": 1.02, "PEER3": 1.01, "PEER4": 0.995}
    for tk, rate in rates.items():
        pm: dict[str, PricePoint] = {}
        for idx, m in enumerate(months_37):
            yr, mo = int(m[:4]), int(m[5:7])
            px = 100.0 * (rate**idx)
            pm[m] = PricePoint(dt=date(yr, mo, 1), month=m, ticker=tk, close=px, adj_close=px)
        prices[tk] = pm

    fundamentals = {
        "YOUNG": (0.85, 0.95),
        "FADE1Y": (0.80, 0.70),
        "PEER1": (0.50, 0.40),
        "PEER2": (0.40, 0.30),
        "PEER3": (0.20, 0.15),
        "PEER4": (0.10, 0.05),
    }

    ranking = rank_quality_momentum(
        prices,
        window_month="2026-12",
        signal_month="2026-11",
        fundamentals=fundamentals,
        fundamentals_month="2026-12",
        index="S&P 500",
        top_n=3,
        retention_pct=20.0,
    )

    assert ranking.eligible_1y_count == 6
    assert ranking.eligible_3y_count == 5  # YOUNG lacks 36m history
    assert ranking.top_picks[0].ticker == "YOUNG"
    assert ranking.top_picks[0].rank_3y_qm is None
    assert ranking.top_picks[0].return_3y_pct is None
    assert ranking.retention_cutoff_1y == 2  # ceil(6 * 0.20)
    assert ranking.retention_cutoff_3y == 1  # ceil(5 * 0.20)

    # FADE1Y fell outside 1Y top-2 cutoff, yet remains #1 on 3Y Q+M -> retained!
    fade_row = ranking.by_ticker["FADE1Y"]
    assert fade_row.rank > ranking.retention_cutoff_1y
    assert fade_row.rank_3y_qm == 1
    assert fade_row.in_retention_zone is True
    assert ranking.is_retained("FADE1Y") is True
    assert ranking.is_retained("PEER4") is False


def test_load_annual_accounts_uses_backtest_timing(tmp_path: Path) -> None:
    path = tmp_path / "annual_accounts.csv"
    path.write_text(
        "ticker,period_end,gross_margin,gp_to_assets,fetched_on\n"
        "SNDK,2025-06-30,0.30,0.16,2026-12-19\n"
        "SNDK,2026-06-30,0.80,1.03,2026-12-19\n"
        "EBAY,2024-12-31,0.70,0.40,2026-12-19\n"
        "EBAY,2025-12-31,0.72,0.50,2026-12-19\n"
        "OLD,2024-04-30,0.90,0.90,2026-12-19\n"
        "BLANK,2025-12-31,,0.50,2026-12-19\n",
        encoding="utf-8",
    )
    # December buys use November prices: June 2026 accounts are only 5 months old, so wait.
    cutoff, accounts = load_annual_accounts(path, "2026-11")
    assert cutoff == "2026-05"
    assert accounts["SNDK"] == pytest.approx((0.30, 0.16))
    assert accounts["EBAY"] == pytest.approx((0.72, 0.50))
    assert "OLD" not in accounts  # more than 24 months past first use
    assert "BLANK" not in accounts

    # One month later the same accounts reach 6 months and take over.
    assert load_annual_accounts(path, "2026-12")[1]["SNDK"] == pytest.approx((0.80, 1.03))
    assert load_annual_accounts(tmp_path / "missing.csv", "2026-12")[1] == {}


def test_cli_run_reads_pre_ranked_qm_csv_preserving_short_history(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.chdir(tmp_path)  # type: ignore[attr-defined]
    runner.invoke(app, ["init"])
    latest = tmp_path / "data" / "rankings" / "latest.csv"
    latest.parent.mkdir(parents=True, exist_ok=True)

    months = [add_months("2025-01", i) for i in range(18)]
    prices: dict[str, dict[str, PricePoint]] = {}
    for tk, rate, gap in [
        ("SNDK", 1.07, 1.0),
        ("MU", 1.05, 1.0),
        ("EBAY", 1.02, 1.0),
        ("Z", 1.01, 1.0),
    ]:
        prices[tk] = {
            m: PricePoint(
                dt=date(int(m[:4]), int(m[5:7]), 1),
                month=m,
                ticker=tk,
                close=100.0 * (rate**i) * gap,
                adj_close=100.0 * (rate**i) * gap,
            )
            for i, m in enumerate(months)
        }
    qm = rank_quality_momentum(
        prices,
        window_month="2026-07",
        signal_month="2026-06",
        fundamentals={
            "SNDK": (0.80, 1.02),
            "MU": (0.81, 0.55),
            "EBAY": (0.72, 0.51),
            "Z": (0.2, 0.1),
        },
        fundamentals_month="2026-07",
        index="S&P 500",
        top_n=3,
    )
    write_qm_ranking_csv(qm, latest, limit=25)
    write_sell_check_csv(
        SellCheck.from_ranking(qm, {t: t for t in prices}), latest.with_name("sell_check.csv")
    )

    parsed = read_pre_ranked_qm_csv(latest, top_n=3, month="2026-07")
    assert parsed is not None
    assert [r.ticker for r in parsed.top_picks] == ["SNDK", "MU", "EBAY"]
    assert parsed.top_picks[0].score is not None

    res = runner.invoke(
        app,
        "run --use-public --universe us --month 2026-07 --contribution 600 --json",
    )
    assert res.exit_code == 0, res.stdout
    payload = json.loads(res.stdout)
    assert [a["ticker"] for a in payload["allocations"]] == ["SNDK", "MU", "EBAY"]


def test_rebuild_public_reports_with_fundamentals_switches_recommendations(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    global_dir = data_dir / "global"
    global_dir.mkdir(parents=True, exist_ok=True)
    months = [add_months("2022-01", i) for i in range(48)]  # 2022-01..2025-12 -> window 2026-01

    with (data_dir / "constituents.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh, fieldnames=["ticker", "name", "sector", "sub_industry", "date_added", "index"]
        )
        w.writeheader()
        for tk in ("HIGH3Y", "QM1", "QM2", "QM3"):
            w.writerow(
                {
                    "ticker": tk,
                    "name": f"{tk} Corp",
                    "sector": "Tech",
                    "sub_industry": "Tech",
                    "date_added": "2015-01-01",
                    "index": "S&P 500",
                }
            )

    # HIGH3Y boomed in 2022–2024 but is flat/volatile recently with low quality;
    # QM1..QM3 lead strongly over trailing 12-1m with smooth gains and strong quality.
    with (data_dir / "monthly_prices.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["date", "ticker", "close", "adj_close", "market"])
        w.writeheader()
        for i, m in enumerate(months):
            dt = f"{m}-01"
            p_map = {
                "HIGH3Y": (
                    100.0 * (1.09**i) if i < 34 else 100.0 * (1.09**33) * (0.98 ** (i - 33))
                ),
                "QM1": (100.0 if i < 34 else 100.0 * (1.07 ** (i - 33))),
                "QM2": (100.0 if i < 34 else 100.0 * (1.06 ** (i - 33))),
                "QM3": (100.0 if i < 34 else 100.0 * (1.05 ** (i - 33))),
            }
            for tk, px in p_map.items():
                w.writerow(
                    {
                        "date": dt,
                        "ticker": tk,
                        "close": f"{px:.4f}",
                        "adj_close": f"{px:.4f}",
                        "market": "us",
                    }
                )
            bp = 1000.0 * (1.007**i)
            w.writerow(
                {
                    "date": dt,
                    "ticker": "^SP500TR",
                    "close": f"{bp:.4f}",
                    "adj_close": f"{bp:.4f}",
                    "market": "benchmark",
                }
            )

    with (data_dir / "annual_accounts.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=["ticker", "period_end", "gross_margin", "gp_to_assets", "fetched_on"],
        )
        w.writeheader()
        for tk, gm, gpa in [
            ("HIGH3Y", "0.12", "0.08"),
            ("QM1", "0.82", "0.90"),
            ("QM2", "0.78", "0.75"),
            ("QM3", "0.70", "0.60"),
        ]:
            w.writerow(
                {
                    "period_end": "2025-06-30",
                    "fetched_on": "2026-01-01",
                    "ticker": tk,
                    "gross_margin": gm,
                    "gp_to_assets": gpa,
                }
            )

    # Global FTSE 100 + ACWI minimal fixture
    with (global_dir / "constituents.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh, fieldnames=["ticker", "name", "sector", "sub_industry", "date_added", "index"]
        )
        w.writeheader()
        for tk in ("UK1.L", "UK2.L", "UK3.L"):
            w.writerow(
                {
                    "ticker": tk,
                    "name": f"{tk} plc",
                    "sector": "Industrials",
                    "sub_industry": "",
                    "date_added": "",
                    "index": "FTSE 100",
                }
            )

    with (global_dir / "monthly_prices.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["date", "ticker", "close", "adj_close", "market"])
        w.writeheader()
        for i, m in enumerate(months):
            dt = f"{m}-01"
            for tk, r in [("UK1.L", 1.03), ("UK2.L", 1.02), ("UK3.L", 1.01)]:
                px = 100.0 * (r**i)
                w.writerow(
                    {
                        "date": dt,
                        "ticker": tk,
                        "close": f"{px:.4f}",
                        "adj_close": f"{px:.4f}",
                        "market": "uk",
                    }
                )
            bp = 1000.0 * (1.005**i)
            w.writerow(
                {
                    "date": dt,
                    "ticker": "ISF.L",
                    "close": f"{bp:.4f}",
                    "adj_close": f"{bp:.4f}",
                    "market": "benchmark_uk",
                }
            )

    acwi_consts = [
        AcwiConstituent(
            ticker="QM1",
            raw_ticker="QM1",
            name="QM1 Corp",
            sector="Tech",
            location="United States",
            exchange="NASDAQ",
            market_currency="USD",
            quote_currency="USD",
            weight_pct=2.0,
            market="us",
            uk_accessible=True,
            uk_access_note="UK ISA (US)",
        ),
        AcwiConstituent(
            ticker="QM2",
            raw_ticker="QM2",
            name="QM2 Corp",
            sector="Tech",
            location="United States",
            exchange="NASDAQ",
            market_currency="USD",
            quote_currency="USD",
            weight_pct=1.5,
            market="us",
            uk_accessible=True,
            uk_access_note="UK ISA (US)",
        ),
        AcwiConstituent(
            ticker="UK1.L",
            raw_ticker="UK1.",
            name="UK1 plc",
            sector="Industrials",
            location="United Kingdom",
            exchange="London Stock Exchange",
            market_currency="GBP",
            quote_currency="GBP",
            weight_pct=1.0,
            market="uk",
            uk_accessible=True,
            uk_access_note="UK ISA (UK LSE)",
        ),
    ]
    write_acwi_constituents_csv(acwi_consts, global_dir / "acwi_constituents.csv")

    with (global_dir / "fx_rates.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["date", "pair", "rate"])
        w.writeheader()
        for m in months:
            w.writerow({"date": f"{m}-01", "pair": "USDGBP=X", "rate": "0.8"})

    with (global_dir / "acwi_monthly_prices.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["date", "ticker", "close", "adj_close", "market"])
        w.writeheader()
        for i, m in enumerate(months):
            dt = f"{m}-01"
            p_uk = 100.0 * (1.03**i)
            w.writerow(
                {
                    "date": dt,
                    "ticker": "UK1.L",
                    "close": f"{p_uk:.4f}",
                    "adj_close": f"{p_uk:.4f}",
                    "market": "uk",
                }
            )
            bp = 100.0 * (1.006**i)
            w.writerow(
                {
                    "date": dt,
                    "ticker": "ACWI",
                    "close": f"{bp:.4f}",
                    "adj_close": f"{bp:.4f}",
                    "market": "benchmark_acwi",
                }
            )

    with (data_dir / "annual_accounts.csv").open("a", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=["ticker", "period_end", "gross_margin", "gp_to_assets", "fetched_on"],
        )
        for tk, gm, gpa in [
            ("UK1.L", "0.60", "0.55"),
            ("UK2.L", "0.50", "0.40"),
            ("UK3.L", "0.40", "0.30"),
        ]:
            w.writerow(
                {
                    "period_end": "2025-06-30",
                    "fetched_on": "2026-01-01",
                    "ticker": tk,
                    "gross_margin": gm,
                    "gp_to_assets": gpa,
                }
            )

    (tmp_path / "README.md").write_text(
        f"# Monthly Momentum\n\n{README_START_MARKER}\nOLD\n{README_END_MARKER}\n",
        encoding="utf-8",
    )
    buy = {"benchmark_amount": 100.0}
    (data_dir / "live").mkdir()
    (data_dir / "live" / "tracker.json").write_text(
        json.dumps(
            {
                "inception": "2025-07-01",
                "names": {"QM1": "QM1 Corp", "GONE": "Gone Corp", "LATE": "Late Corp"},
                "buys": [
                    {
                        **buy,
                        "window": "2025-07",
                        "date": "2025-07-01",
                        "amounts": {"QM1": 50.0, "GONE": 50.0},
                    },
                    {**buy, "window": "2025-12", "date": "2025-12-01", "amounts": {"LATE": 100.0}},
                ],
            }
        ),
        encoding="utf-8",
    )

    summary = rebuild_public_reports(root_dir=tmp_path, picks_updated_on=date(2026, 1, 2))
    assert summary.top3_tickers == ["QM1", "QM2", "QM3"]

    us_json = json.loads((data_dir / "summary.json").read_text(encoding="utf-8"))
    assert us_json["ranking_rule"] == QUALITY_MOMENTUM_RULE
    assert us_json["fundamentals_month"] == "2025-06"
    assert [p["ticker"] for p in us_json["top3_picks"]] == ["QM1", "QM2", "QM3"]

    gl_json = json.loads((global_dir / "summary.json").read_text(encoding="utf-8"))
    assert gl_json["acwi_uk_accessible"]["ranking_rule"] == QUALITY_MOMENTUM_RULE
    assert gl_json["ftse100"]["ranking_rule"] == QUALITY_MOMENTUM_RULE

    readme_text = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "| US S&P 500 | 2026-01 | **QM1**, **QM2**, **QM3** |" in readme_text
    assert "annual accounts for years ending by 2025-06" in readme_text
    assert "50% smooth 1-year momentum" in readme_text
    assert "- **Sell GONE** (Gone Corp): no longer on the list." in readme_text
    too_new = "no longer on the list, but can't be sold before July 2026"
    assert f"- **Hold LATE** (Late Corp): {too_new}." in readme_text
    assert "- Keep QM1." in readme_text
    assert "Rule 6" not in readme_text

    report_text = (tmp_path / "docs" / "report.md").read_text(encoding="utf-8")
    assert "12–1m Return" in report_text
    assert "| **GONE** | Gone Corp | — | — | **Sell**: no longer on the list |" in report_text
    assert f"| **LATE** | Late Corp | — | — | Hold: {too_new} |" in report_text
    for name in ("rankings/sell_check.csv", "global/rankings/sell_check_ftse100.csv"):
        assert (data_dir / name).exists()
    saved = read_sell_check_csv(global_dir / "rankings" / "sell_check_acwi_uk_accessible.csv")
    assert saved is not None and saved.month == "2026-01"
    assert set(saved.stocks) == {"QM1", "QM2", "UK1.L"}
    assert "GP / Assets" in report_text
    assert "Rule 6" not in report_text

    # Deterministic re-run produces identical output.
    rebuild_public_reports(root_dir=tmp_path)
    assert (tmp_path / "README.md").read_text(encoding="utf-8") == readme_text
    assert (tmp_path / "docs" / "report.md").read_text(encoding="utf-8") == report_text
