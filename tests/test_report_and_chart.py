"""Tests for deterministic public report, chart generation, README update, and refresh merge."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import pytest

from monthly_momentum.chart import benchmark_relative_series
from monthly_momentum.live import ConstituentRecord
from monthly_momentum.normalize import add_months
from monthly_momentum.refresh import merge_monthly_price_rows, update_constituent_snapshots
from monthly_momentum.report import (
    README_END_MARKER,
    README_START_MARKER,
    _load_new_rule_panels,
    _render_picks_overview,
    _render_sell_summary,
    rebuild_public_reports,
)


def test_benchmark_relative_series_matches_benchmarks_and_dates() -> None:
    early, start, middle, end, late = (date(2026, month, 1) for month in range(1, 6))
    strategies = {
        "FTSE": [(early, 1.5), (start, 2.0), (middle, 2.1), (end, 2.4), (late, 2.6)],
        "ACWI": [(start, 4.0), (middle, 4.1), (end, 4.0)],
        "Missing benchmark": [(start, 1.0), (end, 1.2)],
    }
    benchmarks = {
        "FTSE": [(early, 1.0), (start, 1.0), (middle, 1.05), (end, 1.1), (late, 1.2)],
        "ACWI": [(start, 2.0), (end, 2.5)],
    }

    relative = benchmark_relative_series(strategies, benchmarks)

    assert set(relative) == {"FTSE", "ACWI"}
    assert [day for day, _ in relative["FTSE"]] == [start, end]
    assert [day for day, _ in relative["ACWI"]] == [start, end]
    assert [value for _, value in relative["FTSE"]] == pytest.approx([0.0, 9.090909])
    assert [value for _, value in relative["ACWI"]] == pytest.approx([0.0, -20.0])


def _seed_public_repo(root: Path) -> None:
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    months = [add_months("2022-01", i) for i in range(48)]  # 48 months -> 12 windows

    with (data_dir / "constituents.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh, fieldnames=["ticker", "name", "sector", "sub_industry", "date_added", "index"]
        )
        w.writeheader()
        for t, s in [
            ("AAA", "Tech"),
            ("BBB", "Health Care"),
            ("CCC", "Industrials"),
            ("DDD", "Financials"),
        ]:
            w.writerow(
                {
                    "ticker": t,
                    "name": f"{t} Corp",
                    "sector": s,
                    "sub_industry": s,
                    "date_added": "2015-01-01",
                    "index": "S&P 500",
                }
            )

    with (data_dir / "monthly_prices.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["date", "ticker", "close", "adj_close", "market"])
        w.writeheader()
        rates = {"AAA": 1.04, "BBB": 1.03, "CCC": 1.02, "DDD": 1.01}
        for i, m in enumerate(months):
            dt = f"{m}-01"
            for t, r in rates.items():
                p = 100.0 * (r**i)
                w.writerow(
                    {
                        "date": dt,
                        "ticker": t,
                        "close": f"{p:.4f}",
                        "adj_close": f"{p:.4f}",
                        "market": "us",
                    }
                )
            bp = 1000.0 * (1.008**i)
            w.writerow(
                {
                    "date": dt,
                    "ticker": "^SP500TR",
                    "close": f"{bp:.4f}",
                    "adj_close": f"{bp:.4f}",
                    "market": "benchmark",
                }
            )

    (root / "README.md").write_text(
        f"# Monthly Momentum\n\n{README_START_MARKER}\nPLACEHOLDER_OLD_CONTENT\n"
        f"{README_END_MARKER}\n\n## Footer\nKeep me.\n",
        encoding="utf-8",
    )


def test_rebuild_public_reports_and_idempotency(tmp_path: Path) -> None:
    _seed_public_repo(tmp_path)
    summary = rebuild_public_reports(root_dir=tmp_path)
    assert "Last updated" not in summary.readme_path.read_text(encoding="utf-8")
    summary = rebuild_public_reports(root_dir=tmp_path, picks_updated_on=date(2026, 1, 2))

    assert summary.latest_signal_month == "2025-12"
    assert summary.latest_window == "2026-01"
    assert summary.top3_tickers == ["AAA", "BBB", "CCC"]
    assert summary.windows_count == 12

    assert summary.latest_ranking_path.exists()
    assert summary.history_ranking_path.exists()
    assert summary.model_holdings_path.exists()
    assert summary.performance_csv_path.exists()
    assert summary.summary_json_path.exists()
    assert summary.chart_path.exists()
    hero_path = tmp_path / "assets" / "hero_vs_sp500.png"
    assert hero_path.exists()
    assert hero_path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    # Check PNG magic header.
    assert summary.chart_path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    summary_data = json.loads(summary.summary_json_path.read_text(encoding="utf-8"))
    assert summary_data["latest_window"] == "2026-01"
    assert summary_data["picks_updated_on"] == "2026-01-02"
    assert [p["ticker"] for p in summary_data["top3_picks"]] == ["AAA", "BBB", "CCC"]
    assert "Balanced (Top 5)" in summary_data["variants"]

    readme_text = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert readme_text.index("## This month's picks") < readme_text.index("## Backtest")
    assert "**Last updated:** 2026-01-02 (UTC)." in readme_text
    assert "| US S&P 500 | 2026-01 | **AAA**, **BBB**, **CCC** |" in readme_text
    assert "## Rules" in readme_text
    assert "docs/report.md" in readme_text
    assert "Rule 6" not in readme_text
    report_text = (tmp_path / "docs" / "report.md").read_text(encoding="utf-8")
    assert "## Backtests" in report_text
    assert "](../assets/hero_vs_sp500.png)" in report_text
    assert "## Footer\nKeep me." in readme_text
    assert "PLACEHOLDER_OLD_CONTENT" not in readme_text
    # Detail lives in the generated docs/report.md, with paths relative to docs/.
    report_text = (tmp_path / "docs" / "report.md").read_text(encoding="utf-8")
    assert "## Latest pick details" in report_text
    assert "## Why the other approaches fell short" in report_text
    assert "Standard (Top 3 + staged exits)" in report_text
    assert "Balanced (Top 5)" in report_text
    assert "](../assets/performance.png)" in report_text
    assert "](assets/" not in report_text
    assert "Rule 6" not in report_text

    # Re-running offline report produces identical JSON and README text.
    rebuild_public_reports(root_dir=tmp_path)
    assert (tmp_path / "README.md").read_text(encoding="utf-8") == readme_text
    assert json.loads(summary.summary_json_path.read_text(encoding="utf-8")) == summary_data


def test_merge_prices_preserves_removed_tickers_and_snapshots(tmp_path: Path) -> None:
    prices_path = tmp_path / "monthly_prices.csv"
    prices_path.write_text(
        "date,ticker,close,adj_close,market\n"
        "2026-09-01,OLDCO,50.0000,50.0000,us\n"
        "2026-09-01,AAPL,200.0000,200.0000,us\n",
        encoding="utf-8",
    )
    merged = merge_monthly_price_rows(
        prices_path,
        [
            {
                "date": "2026-10-01",
                "ticker": "AAPL",
                "close": "210.0000",
                "adj_close": "210.0000",
                "market": "us",
            }
        ],
    )
    assert {(r["date"], r["ticker"]) for r in merged} == {
        ("2026-09-01", "AAPL"),
        ("2026-09-01", "OLDCO"),
        ("2026-10-01", "AAPL"),
    }

    snap_path = tmp_path / "constituent_snapshots.csv"
    update_constituent_snapshots(
        snap_path,
        "2026-11",
        [ConstituentRecord(ticker="AAPL", name="Apple", sector="Tech")],
    )
    update_constituent_snapshots(
        snap_path,
        "2026-12",
        [ConstituentRecord(ticker="MSFT", name="Microsoft", sector="Tech")],
    )
    content = snap_path.read_text(encoding="utf-8")
    assert "2026-11,AAPL" in content
    assert "2026-12,MSFT" in content


def test_stock_contribution_chart_renders(tmp_path: Path) -> None:
    from monthly_momentum.chart import generate_stock_contribution_chart

    dates = [date(2020, m, 1) for m in range(1, 13)]
    panel = {
        "label": "Test",
        "dates": dates,
        "cash": [100.0 * (i + 1) for i in range(12)],
        "bands": [("AAA", [50.0 * (i + 1) for i in range(12)]), ("BBB", [10.0] * 12)],
        "other": [40.0 * (i + 1) for i in range(12)],
        "names": {"AAA": "Alpha", "BBB": "Beta"},
    }
    out = generate_stock_contribution_chart(
        [panel], tmp_path / "c.png", title="t", subtitle="s", footer_note="f"
    )
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_picks_overview_lists_backups_after_top3() -> None:
    top10 = [
        {"ticker": f"T{i}", "name": f"Company {i}", "location": "Norway"} for i in range(1, 11)
    ]
    uk = {"latest_window": "2026-12", "top3": top10[:3], "top10": top10}
    summary = {"latest_window": "2026-12", "top3_picks": []}

    lines: list[str] = []
    _render_picks_overview(lines, summary, {"acwi_uk_accessible": uk})
    assert "| 3 | Company 3 | T3 | Norway | **Buy** |" in lines
    assert "| 4 | Company 4 | T4 | Norway | Backup 1 |" in lines
    assert "| 10 | Company 10 | T10 | Norway | Backup 7 |" in lines

    lines = []
    _render_picks_overview(lines, summary, None)
    assert not any("Backup" in line for line in lines)


def test_sell_summary_says_when_there_is_nothing_to_sell() -> None:
    good = {"ticker": "GOOD", "name": "Good Corp", "verdict": "keep", "reason": "", "sell_pct": 0.0}
    wait = "outside the top 20% on both scores, but can't be sold before July 2027"
    new = {**good, "ticker": "NEW", "name": "New Corp", "verdict": "hold", "reason": wait}
    lines: list[str] = []
    _render_sell_summary(lines, [good, new])
    text = "\n".join(lines)
    assert "**Nothing to sell this month.** I only sell in January and July" in text
    assert f"- **Hold NEW** (New Corp): {wait}." in text
    assert "- Keep GOOD." in text and "Sell first" not in text


def test_new_rule_chart_from_saved_study(tmp_path: Path) -> None:
    from monthly_momentum.chart import generate_new_rule_chart

    path = tmp_path / "study.csv"
    lines = ["month,rule_60y,old_rule_60y,tracker_60y,rule_20y,old_rule_20y,tracker_20y"]
    for i in range(24):
        flat = 100.0 * (i + 1)
        recent = f"{flat:.2f},{flat:.2f},{flat:.2f}" if i >= 12 else ",,"
        month = f"{2020 + i // 12}-{i % 12 + 1:02d}"
        lines.append(f"{month},{flat * 1.2:.2f},{flat * 1.1:.2f},{flat:.2f},{recent}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    long, short = _load_new_rule_panels(path)
    assert len(long["dates"]) == 24
    assert len(short["dates"]) == 12
    assert long["dates"][0] == date(2020, 1, 31)
    assert long["dates"][-1] == date(2021, 12, 31)
    assert long["tracker_irr_pct"] == pytest.approx(0.0, abs=0.01)
    assert long["rule_irr_pct"] > long["old_rule_irr_pct"] > 5.0

    # A dated last row is a part month, valued on that day rather than at month end.
    path.write_text("\n".join(lines).replace("2021-12,", "2021-12-18,") + "\n", encoding="utf-8")
    long, short = _load_new_rule_panels(path)
    assert long["dates"][-2:] == [date(2021, 11, 30), date(2021, 12, 18)]
    assert short["dates"][-1] == date(2021, 12, 18)

    out = generate_new_rule_chart([long, short], tmp_path / "chart.png")
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_strategy_holdings_chart(tmp_path: Path) -> None:
    from monthly_momentum.chart import generate_strategy_holdings_chart

    months = [date(2020 + i // 12, i % 12 + 1, 1) for i in range(24)]
    stock = {"name": "Alpha", "profit_pct": 60.0, "values": [50.0 * (i + 1) for i in range(24)]}
    strategy = {
        "label": "New rule",
        "total": [100.0 * (i + 1) for i in range(24)],
        "stocks": [stock],
        "other_count": 3,
    }
    out = generate_strategy_holdings_chart(months, [strategy], tmp_path / "holdings.png")
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    with pytest.raises(ValueError, match="without strategies"):
        generate_strategy_holdings_chart(months, [], tmp_path / "empty.png")
