"""Deterministic offline report, model holdings, chart, and README generator."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from monthly_momentum.backtest.crsp_study import (
    read_published,
    read_versions_csv,
    versions_table,
)
from monthly_momentum.backtest.data import BacktestDataset, load_backtest_dataset
from monthly_momentum.backtest.engine import (
    BacktestConfig,
    BacktestResult,
    SubperiodRow,
    build_funding_schedule_comparison,
    build_variants_allocation_payload,
    compare_variants,
    run_backtest,
    run_subperiod_summary,
)
from monthly_momentum.backtest.metrics import compute_xirr
from monthly_momentum.chart import (
    benchmark_relative_series,
    generate_allocation_chart,
    generate_benchmark_relative_chart,
    generate_funding_comparison_chart,
    generate_hero_vs_sp500_chart,
    generate_markets_comparison_chart,
    generate_new_rule_chart,
    generate_performance_chart,
    generate_stock_contribution_chart,
    generate_strategy_holdings_chart,
)
from monthly_momentum.holdings import (
    apply_monthly_run_to_holdings,
    evaluate_rule6,
    write_holdings_csv,
)
from monthly_momentum.models import (
    ACTIVE_STATUSES,
    Holding,
    HoldingStatus,
    RankedSecurity,
    Rule6ActionType,
)
from monthly_momentum.normalize import months_between, ticker_match_key
from monthly_momentum.quality_momentum import (
    ANNUAL_ACCOUNTS_FILE,
    LEGACY_MOMENTUM_RULE,
    QUALITY_MOMENTUM_RULE,
    QualityMomentumRanking,
    load_annual_accounts,
    rank_quality_momentum,
    write_qm_ranking_csv,
)
from monthly_momentum.ranking import read_ranking_csv, write_ranking_csv, write_ranking_history_csv
from monthly_momentum.sell_check import SellCheck, write_sell_check_csv

README_START_MARKER = "<!-- AUTO-GENERATED:START -->"
README_END_MARKER = "<!-- AUTO-GENERATED:END -->"
BENCHMARK_RELATIVE_CHART = "assets/performance_vs_benchmark.png"
NEW_RULE_CHART = "assets/new_rule_vs_market.png"
# Saved results of the licensed CRSP + Compustat study. ``monthly-momentum study`` checks the first
# against the raw files (except 2026, which came from Yahoo) and writes the second.
NEW_RULE_DATA = "data/research/quality_momentum_60y.csv"
RULE_VERSIONS_DATA = "data/research/rule_versions.csv"
STRATEGY_HOLDINGS_CHART = "assets/strategy_holdings.png"
STRATEGY_HOLDINGS_DATA = "data/research/strategy_holdings_20y.json"
NEW_RULE_DECADE_TABLE = [
    "| Return per year, starting fresh | New rule | Old rule | US tracker |",
    "| :--- | ---: | ---: | ---: |",
    "| Since 1966, to 18 Dec 2026 | **16.5%** | 11.7% | 11.1% |",
    "| Since 2006, to 18 Dec 2026 | **21.6%** | 18.2% | 13.0% |",
    "| 1966–1975 | -0.6% | -8.2% | **2.3%** |",
    "| 1976–1985 | **16.3%** | 13.4% | 15.9% |",
    "| 1986–1995 | **22.0%** | 15.7% | 14.5% |",
    "| 1996–2005 | **10.6%** | 2.5% | 5.4% |",
    "| 2006–2015 | **15.3%** | 15.0% | 10.1% |",
    "| 2016–2025 | 28.1% | **34.3%** | 15.5% |",
    "| 2026, to 18 Dec | -7.0% | -38.4% | **3.3%** |",
    "| Worst drop, 1966–2026 | -61% | -80% | **-50%** |",
]
NEW_RULE_SUMMARY_TABLE = [
    row
    for row in NEW_RULE_DECADE_TABLE
    if row.startswith(("| Return", "| :---", "| Since", "| 2026", "| Worst"))
]

_ORDERED_VARIANT_LABELS: tuple[str, ...] = (
    "Aggressive (Top 1)",
    "Standard (Top 3)",
    "Standard (Top 3 + Rule 6)",
    "Balanced (Top 5)",
    "Balanced (Top 5 + Rule 6)",
    "Cautious (Top 10)",
    "Cautious (Top 10 + Rule 6)",
)


@dataclass(slots=True)
class PublicReportSummary:
    """Paths and key figures produced by ``rebuild_public_reports``."""

    latest_window: str
    latest_signal_month: str
    top3_tickers: list[str]
    top1_ticker: str
    top10_tickers: list[str]
    windows_count: int
    latest_ranking_path: Path
    history_ranking_path: Path
    model_holdings_path: Path
    performance_csv_path: Path
    summary_json_path: Path
    chart_path: Path
    readme_path: Path


def _format_pct(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val:+.2f}%" if val != 0.0 else "0.00%"


def _format_plain_pct(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val:.2f}%"


def _format_score(val: float | None) -> str:
    return f"{val:.1f}" if val is not None else "—"


def _format_rank(val: int | None) -> str:
    return f"#{val}" if val is not None else "—"


def _display_variant_label(label: str) -> str:
    return label.replace(" + Rule 6", " + staged exits")


def build_model_holdings(
    standard_result: BacktestResult,
    rule6_result: BacktestResult,
) -> tuple[list[Holding], list[dict[str, Any]]]:
    """Mechanistically replay Top 3 buys + Rule 6 exits into canonical holdings."""
    holdings: list[Holding] = []
    latest_recommendations = []
    for idx, ranking in enumerate(standard_result.rankings_by_window):
        apply_sells = idx < len(standard_result.rankings_by_window) - 1 or (
            len(rule6_result.points[-1].rule6_sells) > 0
        )
        holdings, recs = apply_monthly_run_to_holdings(
            holdings,
            ranking=ranking,
            run_month=ranking.month,
            buy_date=f"{ranking.month}-01",
            apply_rule6_sells=apply_sells,
            rule6_enabled=True,
        )
        if idx == len(standard_result.rankings_by_window) - 1:
            latest_recommendations = recs

    if standard_result.rankings_by_window:
        latest_r = standard_result.rankings_by_window[-1]
        latest_recommendations = evaluate_rule6(
            holdings,
            run_month=latest_r.month,
            top10_tickers=latest_r.top10_tickers,
            enabled=True,
        )

    rec_dicts = [
        {
            "ticker": r.holding.ticker,
            "name": r.holding.name,
            "action": r.action.value,
            "months_out_of_top10": r.months_out_of_top10,
            "next_milestone_month": r.next_milestone_month,
            "status": r.holding.status.value,
            "message": r.message,
        }
        for r in latest_recommendations
    ]
    return holdings, rec_dicts


_build_model_holdings = build_model_holdings


def write_variants_performance_csv(
    variants: dict[str, BacktestResult],
    path: Path,
) -> list[dict[str, Any]]:
    """Serialize all 7 strategy variant monthly equity/NAV trajectories + benchmark."""
    path.parent.mkdir(parents=True, exist_ok=True)
    top1_pts = variants["Aggressive (Top 1)"].points
    top3_pts = variants["Standard (Top 3)"].points
    top3_r6_pts = variants["Standard (Top 3 + Rule 6)"].points
    top5_pts = variants["Balanced (Top 5)"].points
    top5_r6_pts = variants["Balanced (Top 5 + Rule 6)"].points
    top10_pts = variants["Cautious (Top 10)"].points
    top10_r6_pts = variants["Cautious (Top 10 + Rule 6)"].points

    fieldnames = [
        "window_month",
        "signal_month",
        "date",
        "contributed_cum",
        "top1_value",
        "top1_nav",
        "top3_value",
        "top3_nav",
        "top3_rule6_value",
        "top3_rule6_nav",
        "top5_value",
        "top5_nav",
        "top5_rule6_value",
        "top5_rule6_nav",
        "top10_value",
        "top10_nav",
        "top10_rule6_value",
        "top10_rule6_nav",
        "benchmark_value",
        "benchmark_nav",
    ]
    rows: list[dict[str, Any]] = []
    for p1, p3, p3r6, p5, p5r6, p10, p10r6 in zip(
        top1_pts,
        top3_pts,
        top3_r6_pts,
        top5_pts,
        top5_r6_pts,
        top10_pts,
        top10_r6_pts,
        strict=True,
    ):
        rows.append(
            {
                "window_month": p3.window_month,
                "signal_month": p3.signal_month,
                "date": p3.dt.isoformat(),
                "contributed_cum": f"{p3.contributed_cum:.2f}",
                "top1_value": f"{p1.portfolio_value:.2f}",
                "top1_nav": f"{p1.twr_nav:.6f}",
                "top3_value": f"{p3.portfolio_value:.2f}",
                "top3_nav": f"{p3.twr_nav:.6f}",
                "top3_rule6_value": f"{p3r6.portfolio_value:.2f}",
                "top3_rule6_nav": f"{p3r6.twr_nav:.6f}",
                "top5_value": f"{p5.portfolio_value:.2f}",
                "top5_nav": f"{p5.twr_nav:.6f}",
                "top5_rule6_value": f"{p5r6.portfolio_value:.2f}",
                "top5_rule6_nav": f"{p5r6.twr_nav:.6f}",
                "top10_value": f"{p10.portfolio_value:.2f}",
                "top10_nav": f"{p10.twr_nav:.6f}",
                "top10_rule6_value": f"{p10r6.portfolio_value:.2f}",
                "top10_rule6_nav": f"{p10r6.twr_nav:.6f}",
                "benchmark_value": (
                    f"{p3.benchmark_value:.2f}" if p3.benchmark_value is not None else ""
                ),
                "benchmark_nav": (
                    f"{p3.benchmark_nav:.6f}" if p3.benchmark_nav is not None else ""
                ),
            }
        )

    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    return rows


_write_performance_csv = write_variants_performance_csv


def _load_nav_series_from_perf_csv(
    path: Path,
    col: str = "top3_nav",
) -> list[tuple[date, float]]:
    if not path.exists():
        return []
    out: list[tuple[date, float]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            dt_s = (row.get("date") or "").strip()
            val_s = (row.get(col) or "").strip()
            if not dt_s or not val_s:
                continue
            try:
                out.append((date.fromisoformat(dt_s), float(val_s)))
            except ValueError:
                continue
    return out


def _group_history_by_window(
    history_path: Path,
) -> list[tuple[str, str, list[RankedSecurity]]]:
    """Read a history CSV and group Top 10 ranked items chronologically by window month."""
    if not history_path.exists():
        return []
    rows = read_ranking_csv(history_path)
    grouped: dict[str, list[RankedSecurity]] = {}
    for item in rows:
        grouped.setdefault(item.month, []).append(item)
    out: list[tuple[str, str, list[RankedSecurity]]] = []
    from monthly_momentum.normalize import add_months

    for win_m in sorted(grouped):
        ranks = sorted(grouped[win_m], key=lambda r: r.rank)
        out.append((win_m, add_months(win_m, -1), ranks))
    return out


def _compute_sensitivity_and_subperiods(
    dataset: BacktestDataset,
    base_cfg: BacktestConfig,
    start_window: str,
    end_window: str,
) -> tuple[dict[str, BacktestResult], list[SubperiodRow]]:
    sensitivity: dict[str, BacktestResult] = {}
    if "NVDA" in dataset.prices:
        for label, top_n, excl in [
            ("Standard (Top 3) — excl. NVDA", 3, ("NVDA",)),
            ("Cautious (Top 10) — excl. NVDA", 10, ("NVDA",)),
            ("Standard (Top 3) — excl. NVDA/AMD/AVGO", 3, ("NVDA", "AMD", "AVGO")),
        ]:
            cfg = BacktestConfig(
                start_month=base_cfg.start_month,
                end_month=base_cfg.end_month,
                monthly_contribution=base_cfg.monthly_contribution,
                top_n=top_n,
                rule6_enabled=False,
                fee_pct=base_cfg.fee_pct,
                sell_fee_pct=base_cfg.sell_fee_pct,
                benchmark_fee_pct=base_cfg.benchmark_fee_pct,
                risk_free_rate=base_cfg.risk_free_rate,
                signal_mode=base_cfg.signal_mode,
                exclude_tickers=excl,
            )
            sensitivity[label] = run_backtest(dataset, cfg, label=label)

    subperiods: list[SubperiodRow] = []
    if months_between(start_window, end_window) >= 120:
        candidate_periods: list[tuple[str, str | None, str | None]] = [
            ("First Decade (2006–2015)", "2006-01", "2015-12"),
            ("Financial Crisis Era (2007–2012)", "2007-01", "2012-12"),
            ("Recent Decade (2016–Latest)", "2016-01", None),
        ]
        valid_periods = [
            (lbl, s, e)
            for lbl, s, e in candidate_periods
            if (s is None or s >= start_window) and (e is None or e <= end_window)
        ]
        if valid_periods:
            subperiods = run_subperiod_summary(dataset, base_cfg, valid_periods)

    return sensitivity, subperiods


def _render_json_variant_table(
    lines: list[str],
    variants_dict: dict[str, Any],
    currency_sym: str,
    ending_key: str,
    bench_name: str,
    bench_ending: float | None,
    bench_xirr: float | None,
    bench_twr: float | None,
    bench_dd: float | None,
    win_col_label: str,
) -> None:
    lines.append(
        f"| Variant | Ending Value | XIRR | TWR CAGR | Max Drawdown | "
        f"Top Holding (%) | {win_col_label} |"
    )
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
    for label in _ORDERED_VARIANT_LABELS:
        v = variants_dict.get(label)
        if not v:
            continue
        end_val = v.get(ending_key, v.get("ending_value", 0.0))
        top_t = v.get("top_holding_ticker")
        top_w = v.get("top_holding_weight_pct")
        top_h = f"{top_t} ({top_w:.1f}%)" if top_t else "—"
        wr = v.get("rolling_5y_win_rate_pct")
        wc = v.get("rolling_5y_win_count")
        wn = v.get("rolling_5y_windows_count")
        win_str = f"{wr:.1f}% ({wc}/{wn})" if wr is not None and wc is not None else "—"
        lines.append(
            f"| {_display_variant_label(label)} | {currency_sym}{end_val:,.0f} | "
            f"{_format_plain_pct(v.get('xirr_pct'))} | "
            f"{_format_plain_pct(v.get('twr_cagr_pct'))} | {v.get('max_drawdown_pct', 0.0):.1f}% | "
            f"{top_h} | {win_str} |"
        )
    if bench_ending is not None or bench_xirr is not None:
        b_end_s = f"{currency_sym}{bench_ending:,.0f}" if bench_ending is not None else "—"
        b_dd_s = f"{bench_dd:.1f}%" if bench_dd is not None else "—"
        lines.append(
            f"| {bench_name} | {b_end_s} | {_format_plain_pct(bench_xirr)} | "
            f"{_format_plain_pct(bench_twr)} | {b_dd_s} | Cap-weighted | Baseline |"
        )


def _render_window_history_tables(
    lines: list[str],
    history: list[tuple[str, str, list[RankedSecurity]]],
    heading: str,
    full_label: str,
) -> None:
    if not history:
        return
    rev = list(reversed(history))
    lines.append(f"### {heading}")
    lines.append("")
    lines.append(
        "| Window | Signal Data | Top 3 (Standard Equal Split) | Top 1 (Aggressive) | Ranks 4–10 |"
    )
    lines.append("| :--- | :--- | :--- | :--- | :--- |")
    for win_m, sig_m, ranks in rev[:12]:
        top3_str = ", ".join(f"**{r.ticker}** ({r.return_3y_pct:+.0f}%)" for r in ranks[:3])
        top1_str = ranks[0].ticker if ranks else "—"
        rest_str = ", ".join(r.ticker for r in ranks[3:10]) if len(ranks) > 3 else "—"
        lines.append(f"| {win_m} | {sig_m} | {top3_str} | {top1_str} | {rest_str} |")
    lines.append("")

    if len(rev) > 12:
        lines.append("<details>")
        lines.append(
            f"<summary>{full_label} ({len(rev)} windows: "
            f"{history[0][0]} to {history[-1][0]})</summary>"
        )
        lines.append("")
        lines.append("| Window | Signal Data | Top 3 (Standard) | Top 1 | Ranks 4–10 |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for win_m, sig_m, ranks in rev:
            top3_str = ", ".join(r.ticker for r in ranks[:3])
            top1_str = ranks[0].ticker if ranks else "—"
            rest_str = ", ".join(r.ticker for r in ranks[3:10]) if len(ranks) > 3 else "—"
            lines.append(f"| {win_m} | {sig_m} | {top3_str} | {top1_str} | {rest_str} |")
        lines.append("")
        lines.append("</details>")
        lines.append("")


def _render_live_section(lines: list[str], *, has_live_chart: bool) -> None:
    if not has_live_chart:
        return
    lines.append("## Live portfolio")
    lines.append("")
    lines.append(
        "![Live: $100/month in the All World Top 3 since 25 Nov 2026, against the ACWI ETF]"
        "(assets/live_tracker.png)"
    )
    lines.append("")
    lines.append(
        "My real portfolio since 25 Nov 2026: `$100` a month across the All World — UK-accessible "
        "Top 3, against the same cash in the ACWI ETF. Updated after every US close. November and "
        "December 2026 were bought under the old rule; the current rule applies from `2027-01`."
    )
    lines.append("")


def _render_backtest_summary(lines: list[str], hero_stats: dict[str, Any] | None) -> None:
    stats = hero_stats or {}
    lines.extend(
        [
            "## Backtest",
            "",
            "`$100` a month in US shares, 1966 to 18 December 2026, including companies that later "
            "failed. **New rule** is nearly the one used here ([what differs]"
            "(docs/report.md#new-rule-us-shares-since-1966)), **old rule** bought the three best "
            "3-year returns and never sold, and the **tracker** holds the 500 largest US "
            "companies.",
            "",
        ]
    )
    if stats.get("has_new_rule_chart"):
        lines.extend(
            [
                "![New rule vs old rule vs US tracker: $100/month since 1966 and since 2006]"
                f"({NEW_RULE_CHART})",
                "",
                *NEW_RULE_SUMMARY_TABLE,
                "",
            ]
        )
    lines.extend(
        [
            "Up to 2025, the new rule beat the tracker in 76% of 3-year, 94% of 10-year and all "
            "20-year periods. In 2026 it lost money while the tracker rose.",
            "",
        ]
    )
    if stats.get("versions_table"):
        lines.extend(
            [
                "**Plan on the middle of the range, not on the chart.** January and July happened "
                "to be good months to sell in, so both the charted version and the live rule are "
                "near the top of it. Selling in other months, or counting different companies, "
                "often made much less "
                "([details](docs/research.md#8-how-much-the-result-depends-on-small-choices)):",
                "",
                *stats["versions_table"],
                "",
            ]
        )
    if stats.get("has_strategy_holdings_chart"):
        lines.extend(
            [
                "![What the new rule, old rule and US tracker held since 2006, and which stocks "
                f"made the profit]({STRATEGY_HOLDINGS_CHART})",
                "",
            ]
        )
    lines.extend(
        ["[Results by decade, and the old rule's UK and world tests](docs/report.md#backtests)", ""]
    )


def _render_backtest_detail(
    lines: list[str],
    *,
    summary: dict[str, Any],
    variants: dict[str, BacktestResult],
    global_summary: dict[str, Any] | None,
    us_alloc_std: dict[str, Any] | None,
    global_alloc: dict[str, Any] | None,
    hero_stats: dict[str, Any] | None,
) -> None:
    std_m = variants["Standard (Top 3)"].metrics
    contribution = float(summary.get("monthly_contribution_gbp") or 500.0)
    scale = (100.0 / contribution) if contribution > 0.0 else 1.0

    def _cell(value: float | None, xirr: float | None, symbol: str = "$") -> str:
        if not value:
            return "—"
        rate = f" ({xirr:.1f}%/yr)" if xirr is not None else ""
        return f"{symbol}{value:,.0f}{rate}"

    lines.extend(["## Backtests", ""])
    if (hero_stats or {}).get("has_new_rule_chart"):
        lines.extend(["### New rule, US shares since 1966", "", *NEW_RULE_DECADE_TABLE, ""])
        lines.append(
            "Prices and accounts come from CRSP and Compustat up to December 2025 (26,957 US "
            "stocks, including delisted ones) and from Yahoo Finance for 2026. In 2026, `$100` a "
            "month from January (`$1,200`) became `$1,157` (new rule), `$949` (old rule) and "
            "`$1,220` (tracker). The biggest drag on the new rule's 2006 portfolio was AppLovin, "
            "38% of it at the start of the year, which fell 27%. The live picks use the same "
            "formula and accounting delay, but choose from index lists (S&P 500, MSCI ACWI) "
            "rather than the 500 largest US companies, so they can still differ. Both sell only in "
            "January and July, but the live rule holds new shares for 6 months first, keeps the "
            "top 20% on each score instead of a fixed top 100, and skips a pick that would go "
            "above 25% instead of buying it and trimming later "
            "([what choices like these change]"
            "(research.md#8-how-much-the-result-depends-on-small-choices))."
        )
        lines.append("")
    lines.extend(
        [
            "### Old rule, by market",
            "",
            "The world and UK tests below use the old rule (best three 3-year returns, held "
            "without stop-losses), because past accounts for those markets aren't available. "
            "Outside the US they leave out companies that failed.",
            "",
        ]
    )

    c9 = (hero_stats or {}).get("common_9y") or {}
    gs = global_summary or {}
    au = gs.get("acwi_uk_accessible") or {}
    aa = gs.get("acwi_all") or {}
    ft = gs.get("ftse100") or {}
    au_s = au.get("variants", {}).get("Standard (Top 3)", {})
    aa_s = aa.get("variants", {}).get("Standard (Top 3)", {})
    ft_s = ft.get("variants", {}).get("Standard (Top 3)", {})
    span9 = (
        f"{c9['start_window'][:4]}–{c9['end_window'][:4]}"
        if c9.get("start_window") and c9.get("end_window")
        else "9 years"
    )
    first20 = str(summary.get("backtest_start_window") or "2006")[:4]
    last20 = str(summary.get("latest_window") or "")[:4]

    lines.append(f"| Universe | {span9} | {first20}–{last20} | Worst drop |")
    lines.append("| :--- | ---: | ---: | ---: |")
    if au:
        lines.append(
            f"| **All World — UK-accessible** ({au.get('universe_size', 0)} stocks) | "
            f"{_cell((au_s.get('ending_value') or 0.0) * scale, au_s.get('xirr_pct'))} | — | "
            f"{au_s.get('max_drawdown_pct', 0.0):.0f}% |"
        )
    us9 = c9.get("us_top3") or {}
    lines.append(
        f"| **US S&P 500** ({summary['priced_tickers_count']} stocks, incl. delisted) | "
        f"{_cell(us9.get('ending_value'), us9.get('xirr_pct'))} | "
        f"{_cell(std_m.ending_value * scale, std_m.xirr_pct)} | "
        f"{std_m.max_drawdown_pct:.0f}% |"
    )
    if aa:
        lines.append(
            f"| All World — full ACWI ({aa.get('universe_size', 0)} stocks) | "
            f"{_cell((aa_s.get('ending_value') or 0.0) * scale, aa_s.get('xirr_pct'))} | — | "
            f"{aa_s.get('max_drawdown_pct', 0.0):.0f}% |"
        )
    if ft:
        lines.append(
            f"| UK FTSE 100 ({ft.get('universe_size', 0)} stocks, GBP) | "
            f"{_cell((ft_s.get('ending_value_gbp') or 0.0) * scale, ft_s.get('xirr_pct'), '£')}"
            f" | — | {ft_s.get('max_drawdown_pct', 0.0):.0f}% |"
        )
    sp9 = c9.get("sp500") or {}
    ab9 = c9.get("acwi_bench") or {}
    sp20 = std_m.benchmark_ending_value
    lines.append(
        f"| *S&P 500 tracker* | {_cell(sp9.get('ending_value'), sp9.get('xirr_pct'))} | "
        f"{_cell(sp20 * scale if sp20 else None, std_m.benchmark_xirr_pct)} | — |"
    )
    if ab9:
        lines.append(
            f"| *ACWI ETF* | {_cell(ab9.get('ending_value'), ab9.get('xirr_pct'))} | — | — |"
        )
    lines.append("")
    lines.append("![$100/month: Top 3 vs S&P 500 and ACWI trackers](assets/hero_vs_sp500.png)")
    lines.append("")
    lines.append(
        "![Which shares the $100/month backtests ended up owning](assets/stock_contribution.png)"
    )
    lines.append("")

    us_top5 = us_alloc_std.get("final_top5_pct") if us_alloc_std else None
    uk_top5 = (
        (global_alloc or {})
        .get("acwi_uk_accessible", {})
        .get("Standard (Top 3)", {})
        .get("final_top5_pct")
    )
    if us_top5 is not None and uk_top5 is not None:
        lo, hi = sorted((uk_top5, us_top5))
        lines.append(
            f"Returns come from a few multi-baggers held through deep falls, so the five "
            f"largest holdings end up at {lo:.0f}–{hi:.0f}% of the portfolio."
        )
        lines.append("")


def _render_how_it_works(lines: list[str]) -> None:
    lines.append("## Rules")
    lines.append("")
    lines.extend(
        [
            "1. **Score** every share in the index out of 100: 50% smooth 1-year momentum (return "
            "over the year, skipping the latest month, divided by volatility), 25% gross margin "
            "and 25% gross profit to total assets. Each is ranked against the rest of the index.",
            "2. **Buy** the top 3 in equal amounts on the first trading day of each month, even if "
            "already held. Skip any your broker doesn't offer as a real share and take the next.",
            "3. **Never sell because the price fell.** Takeover cash goes into the next month's "
            "buys.",
            "4. **Sell only in January and July**, before buying, and never in a share's first 6 "
            "months. Sell a share when its 1-year **and** 3-year scores are both outside the top "
            "20%, and put the money into that month's buys.",
            "5. **After year 2**, also trim anything above 25% of the portfolio back to 25% in "
            "January and July. In any month, skip a pick that buying would take above 25%.",
            "",
            "More: [exact rules](docs/rules.md) · [research](docs/research.md) · "
            "[full report](docs/report.md)",
            "",
        ]
    )


def _render_rejected_alternatives(lines: list[str]) -> None:
    lines.append("## Why the other approaches fell short")
    lines.append("")
    lines.append(
        "The comparisons below draw on the historical backtests. The US, UK, and "
        "international results are collected in [docs/research.md](docs/research.md)."
    )
    lines.append("")
    lines.append(
        "- **A single winner.** The purest form of the idea bought only the top-ranked share "
        "each month. It delivered the highest annualized return among the buy-and-hold "
        "variants in the 20-year US study while at times placing more than half the portfolio "
        "in one share. Its worst fall reached −76%. The three-way split kept most of that upside "
        "with much less riding on one company."
    )
    lines.append(
        "- **Wider splits across five or ten names.** These were tested to spread each "
        "month's money more thinly. They reduced single-share concentration and gave up "
        "return along the way. The ten-name version trailed the index tracker in three of "
        "the eleven rolling ten-year US windows, and the three-name version trailed in "
        "none."
    )
    lines.append(
        "- **Tight and deep stops.** Stop-losses triggered by 8% and 10% falls, tested even "
        "with a five-day pause before acting, and exits that sold half or all of a holding "
        "after a 50% fall were both rejected. The eventual multi-baggers that drive "
        "long-run results sit through brutal interim falls (`NVDA` fell −85% after its 2008 "
        "purchase, `AMD` −96%, and `NFLX` −82%). The stop-losses sold future winners "
        "during those declines and reduced returns."
    )
    lines.append(
        "- **Early and scheduled laggard exits.** Hard exits after four years or less, and "
        "staged versions starting at four years, were tested as ways to free cash from "
        "faded names. Most individual sales did move cash into stronger replacements, yet "
        "a meaningful minority sold sleeping giants mid-plateau. Apple, Amazon, Alphabet, "
        "and Broadcom each went on to multiply six-fold or more after such a sale, and "
        "once Nvidia was excluded both four-year exit approaches trailed simple holding "
        "in the three-stock portfolio."
    )
    lines.append(
        "- **The later staged exit.** Delaying the trims to six, seven, and eight years "
        "outside the top ten produced the one exit that sometimes helped. The longer wait "
        "spared names like Amazon and Broadcom while still freeing cash from genuinely "
        "faded names, and it slightly lifted the three-stock portfolio even with Nvidia "
        "excluded. Results stayed mixed across the wider variants and other markets, so it "
        "remains optional. A day-one lump sum concentrates heavily into the first month's "
        "three names. Staged exits can gradually reduce exposure to those first picks "
        "when they fall out of the rankings."
    )
    lines.append("")


def _render_sell_summary(lines: list[str], checks: list[dict[str, Any]] | None) -> None:
    """Say which live holdings to sell this month, and which to keep."""
    if not checks:
        return
    lines.extend(["", "### Sell check (my live portfolio)", ""])
    sales = [row for row in checks if row["sell_pct"] > 0.0]
    if not sales:
        lines.extend(
            [
                "**Nothing to sell this month.** I only sell in January and July, and never in a "
                "share's first 6 months.",
                "",
            ]
        )
    for row in sales:
        amount = "" if row["sell_pct"] >= 100.0 else f" {row['sell_pct']:.0f}% of"
        lines.append(f"- **Sell{amount} {row['ticker']}** ({row['name']}): {row['reason']}.")
    for verdict, action in (("review", "Look at"), ("hold", "Hold")):
        lines.extend(
            f"- **{action} {row['ticker']}** ({row['name']}): {row['reason']}."
            for row in checks
            if row["verdict"] == verdict
        )
    kept = [row["ticker"] for row in checks if row["verdict"] == "keep" and row not in sales]
    if kept:
        lines.append(f"- Keep {', '.join(kept)}.")
    if sales:
        lines.extend(
            ["", "Sell first, then split that money and the month's deposit across the three buys."]
        )


def _render_picks_overview(
    lines: list[str],
    summary: dict[str, Any],
    global_summary: dict[str, Any] | None,
) -> None:
    lines.extend(["## This month's picks", ""])
    status = [f"**Buying month:** {summary['latest_window']}."]
    if updated_on := summary.get("picks_updated_on"):
        status.append(f"**Last updated:** {updated_on} (UTC).")
    if summary.get("ranking_rule") == QUALITY_MOMENTUM_RULE and summary.get("fundamentals_month"):
        status.append(f"Uses annual accounts for years ending by {summary['fundamentals_month']}.")
    lines.append(" ".join(status))
    lines.extend(["", "| Universe | Window | Top 3 |", "| :--- | :--- | :--- |"])

    markets = global_summary or {}
    rows = [
        ("All World — UK-accessible", markets.get("acwi_uk_accessible"), "top3"),
        ("US S&P 500", summary, "top3_picks"),
        ("UK FTSE 100", markets.get("ftse100"), "top5"),
        ("All World — Full ACWI", markets.get("acwi_all"), "top3"),
    ]
    for label, market, picks_key in rows:
        if market is None:
            continue
        tickers = ", ".join(f"**{pick['ticker']}**" for pick in market[picks_key][:3])
        lines.append(f"| {label} | {market['latest_window']} | {tickers or '—'} |")

    uk_top10 = (markets.get("acwi_uk_accessible") or {}).get("top10") or []
    if len(uk_top10) > 3:
        lines.extend(
            [
                "",
                "### Buy list with backups (All World — UK-accessible)",
                "",
                "Buy the first three you can hold as real shares in your ISA. Search by company "
                "name, because a broker may list a share under another ticker or exchange.",
                "",
                "| Rank | Company | Ticker | Home exchange country | Role |",
                "| :---: | :--- | :--- | :--- | :--- |",
            ]
        )
        for pos, pick in enumerate(uk_top10[:10], start=1):
            role = "**Buy**" if pos <= 3 else f"Backup {pos - 3}"
            lines.append(
                f"| {pos} | {pick.get('name') or pick['ticker']} | {pick['ticker']} | "
                f"{pick.get('location') or '—'} | {role} |"
            )

    _render_sell_summary(lines, (markets.get("acwi_uk_accessible") or {}).get("live_sell_check"))

    lines.extend(
        [
            "",
            "[Scores and returns](docs/report.md#latest-pick-details) · **Email alerts:** click "
            "**Watch → Custom → Releases** at the top of the repo page, or follow "
            "[releases.atom](https://github.com/alastairherd/monthly-momentum/releases.atom).",
            "",
        ]
    )


def _render_latest_picks_section(
    lines: list[str],
    *,
    summary: dict[str, Any],
    latest_ranking: list[RankedSecurity],
    global_summary: dict[str, Any] | None,
) -> None:
    latest_window = summary["latest_window"]
    signal_month = summary["latest_signal_month"]

    lines.append("## Latest pick details")
    lines.append("")
    lines.append(
        f"Computed deterministically from completed data through **{signal_month}**. "
        "Split this month's deposit equally across your chosen universe's **Top 3**."
    )
    lines.append("")

    if global_summary and global_summary.get("acwi_uk_accessible"):
        au = global_summary["acwi_uk_accessible"]
        au_win = au["latest_window"]
        au_elig = au.get("latest_eligible_count", 0)
        au_is_qm = au.get("ranking_rule") == QUALITY_MOMENTUM_RULE
        top10_uk = au.get("top10", [])
        if au_is_qm:
            au_fund_m = au.get("fundamentals_month") or au_win
            lines.append(
                f"### All World — UK-Accessible Top 3 (`{au_elig}` eligible · {au_win} · "
                f"Accounts to {au_fund_m})"
            )
            lines.append("")
            lines.append(
                "| Rank | Ticker | Company | Exchange | Score | 12–1m Return | 12m Vol | "
                "Gross Margin | GP / Assets | 3Y Q+M Rank | UK Access |"
            )
            lines.append(
                "| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | "
                ":---: | :--- |"
            )
            for item in au.get("top3", []):
                lines.append(
                    f"| #{item['rank']} | **{item['ticker']}** | {item['name']} | "
                    f"{item['exchange']} | {_format_score(item.get('score'))} | "
                    f"{_format_pct(item.get('return_12_1m_usd_pct'))} | "
                    f"{_format_plain_pct(item.get('volatility_12m_pct'))} | "
                    f"{_format_plain_pct(item.get('gross_margin_pct'))} | "
                    f"{_format_plain_pct(item.get('gp_to_assets_pct'))} | "
                    f"{_format_rank(item.get('rank_3y_qm'))} | {item['uk_access_note']} |"
                )
        else:
            lines.append(f"### All World — UK-Accessible Top 3 (`{au_elig}` eligible · {au_win})")
            lines.append("")
            lines.append(
                "| Rank | Ticker | Company | Exchange | 3Y Return (USD) | "
                "3M Return (USD) | UK Access |"
            )
            lines.append("| :---: | :--- | :--- | :--- | :---: | :---: | :--- |")
            for item in au.get("top3", []):
                r3y = _format_pct(item["return_3y_usd_pct"])
                r3m = _format_pct(item["return_3m_usd_pct"])
                lines.append(
                    f"| #{item['rank']} | **{item['ticker']}** | {item['name']} | "
                    f"{item['exchange']} | {r3y} | {r3m} | {item['uk_access_note']} |"
                )
        lines.append("")

        if len(top10_uk) >= 5:
            uk_t5_s = ", ".join(f"**{r['ticker']}**" for r in top10_uk[:5])
            lines.append(
                f"- **Top 1 (Aggressive):** **{top10_uk[0]['ticker']}** · "
                f"**Balanced (Top 5):** {uk_t5_s}"
            )
            lines.append("")

        flagged = au.get("flagged_skipped", [])
        if flagged:
            if au_is_qm:
                flag_parts = [
                    f"#{f['rank']} `{f['ticker']}` ({f['name']}, {f['location']} — "
                    f"{f['exchange']}, score `{f['score']:.1f}`, "
                    f"12–1m `{f['return_12_1m_usd_pct']:+.1f}%`)"
                    for f in flagged[:5]
                ]
            else:
                flag_parts = [
                    f"#{f['rank']} `{f['ticker']}` ({f['name']}, {f['location']} — "
                    f"{f['exchange']}, `{f['return_3y_usd_pct']:+.1f}%`)"
                    for f in flagged[:5]
                ]
            lines.append(
                "> **Flagged Global Winners Outside UK Retail ISAs (Skipped Here):** "
                + ", ".join(flag_parts)
            )
        else:
            lines.append(
                "> **UK Accessibility Check:** Every stock in the Full ACWI Top 15 this month "
                "trades on a UK-ISA exchange."
            )
        lines.append("")

        if top10_uk:
            lines.append("<details>")
            lines.append(f"<summary>Full All World (UK-Accessible) Top 10 for {au_win}</summary>")
            lines.append("")
            if au_is_qm:
                lines.append(
                    "| Rank | Ticker | Company | Sector | Exchange | Score | "
                    "12–1m Return | Gross Margin | GP / Assets | 3Y Q+M Rank | Top 3 |"
                )
                lines.append(
                    "| :---: | :--- | :--- | :--- | :--- | :---: | :---: | :---: | "
                    ":---: | :---: | :---: |"
                )
                for item in top10_uk:
                    sec = item.get("sector") or "—"
                    buy_flag = "Yes" if item["rank"] <= 3 else "No"
                    lines.append(
                        f"| #{item['rank']} | {item['ticker']} | {item['name']} | {sec} | "
                        f"{item['exchange']} | {_format_score(item.get('score'))} | "
                        f"{_format_pct(item.get('return_12_1m_usd_pct'))} | "
                        f"{_format_plain_pct(item.get('gross_margin_pct'))} | "
                        f"{_format_plain_pct(item.get('gp_to_assets_pct'))} | "
                        f"{_format_rank(item.get('rank_3y_qm'))} | {buy_flag} |"
                    )
                if au.get("retention_cutoff_1y"):
                    lines.append("")
                    lines.append(
                        f"Retention zone (Top 20%): 1-Yr Q+M rank <= `{au['retention_cutoff_1y']}` "
                        f"or 3-Yr Q+M rank <= `{au['retention_cutoff_3y']}`."
                    )
            else:
                lines.append(
                    "| Rank | Ticker | Company | Sector | Exchange | "
                    "3Y Return (USD) | 3M Return (USD) | Top 3 |"
                )
                lines.append("| :---: | :--- | :--- | :--- | :--- | :---: | :---: | :---: |")
                for item in top10_uk:
                    sec = item.get("sector") or "—"
                    r3y = _format_pct(item["return_3y_usd_pct"])
                    r3m = _format_pct(item["return_3m_usd_pct"])
                    buy_flag = "Yes" if item["rank"] <= 3 else "No"
                    lines.append(
                        f"| #{item['rank']} | {item['ticker']} | {item['name']} | {sec} | "
                        f"{item['exchange']} | {r3y} | {r3m} | {buy_flag} |"
                    )
            lines.append("")
            lines.append("</details>")
            lines.append("")

        if sell_rows := au.get("live_sell_check"):
            lines.append("#### Live portfolio: this month's sell check")
            lines.append("")
            lines.append(
                f"A holding stays while it ranks in the top {sell_rows[0]['cutoff_1y']} on the "
                f"1-year score or the top {sell_rows[0]['cutoff_3y']} on the 3-year score (the top "
                "20% of each)."
            )
            lines.append("")
            lines.append("| Holding | Company | 1-year rank | 3-year rank | Action |")
            lines.append("| :--- | :--- | :---: | :---: | :--- |")
            for row in sell_rows:
                if row["sell_pct"] >= 100.0:
                    action = "**Sell**"
                elif row["sell_pct"] > 0.0:
                    action = f"**Sell {row['sell_pct']:.0f}%**"
                else:
                    action = {"keep": "Keep", "hold": "Hold"}.get(
                        row["verdict"], "**Look at by hand**"
                    )
                lines.append(
                    f"| **{row['ticker']}** | {row['name']} | "
                    f"{_format_rank(row.get('rank_1y_qm'))} | "
                    f"{_format_rank(row.get('rank_3y_qm'))} | {action}: {row['reason']} |"
                )
            lines.append("")

    us_elig = summary["latest_eligible_count"]
    us_cnt = summary["constituents_count"]
    us_is_qm = summary.get("ranking_rule") == QUALITY_MOMENTUM_RULE
    if us_is_qm:
        us_fund_m = summary.get("fundamentals_month") or latest_window
        lines.append(
            f"### US S&P 500 — Top 3 (`{us_elig}` eligible of {us_cnt} · {latest_window} · "
            f"Accounts to {us_fund_m})"
        )
        lines.append("")
        lines.append(
            "| Rank | Ticker | Company | Sector | Score | 12–1m Return | 12m Vol | "
            "Gross Margin | GP / Assets | 3Y Q+M Rank |"
        )
        lines.append(
            "| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |"
        )
        for item in summary.get("top3_picks", [])[:3]:
            lines.append(
                f"| #{item['rank']} | **{item['ticker']}** | {item['name']} | "
                f"{item.get('sector') or '—'} | {_format_score(item.get('score'))} | "
                f"{_format_pct(item.get('return_12_1m_pct'))} | "
                f"{_format_plain_pct(item.get('volatility_12m_pct'))} | "
                f"{_format_plain_pct(item.get('gross_margin_pct'))} | "
                f"{_format_plain_pct(item.get('gp_to_assets_pct'))} | "
                f"{_format_rank(item.get('rank_3y_qm'))} |"
            )
        lines.append("")
        us_t10 = summary.get("top10", [])
        if len(us_t10) >= 5:
            us_t5_s = ", ".join(f"**{r['ticker']}**" for r in us_t10[:5])
            lines.append(
                f"- **Aggressive (Top 1):** **{us_t10[0]['ticker']}** · "
                f"**Balanced (Top 5):** {us_t5_s}."
            )
            lines.append("")
        if us_t10:
            lines.append("<details>")
            lines.append(
                f"<summary>Full US S&amp;P 500 Top 10 for {latest_window} "
                "(Top 10 and sell-check cutoffs)</summary>"
            )
            lines.append("")
            lines.append(
                "| Rank | Ticker | Company | Sector | Score | 12–1m Return | 12m Vol | "
                "Gross Margin | GP / Assets | 3Y Q+M Rank | Top 3 Buy |"
            )
            lines.append(
                "| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | "
                ":---: | :---: |"
            )
            for item in us_t10[:10]:
                lines.append(
                    f"| #{item['rank']} | {item['ticker']} | {item['name']} | "
                    f"{item.get('sector') or '—'} | {_format_score(item.get('score'))} | "
                    f"{_format_pct(item.get('return_12_1m_pct'))} | "
                    f"{_format_plain_pct(item.get('volatility_12m_pct'))} | "
                    f"{_format_plain_pct(item.get('gross_margin_pct'))} | "
                    f"{_format_plain_pct(item.get('gp_to_assets_pct'))} | "
                    f"{_format_rank(item.get('rank_3y_qm'))} | "
                    f"{'Yes' if item['rank'] <= 3 else 'No'} |"
                )
            if summary.get("retention_cutoff_1y"):
                c1y = summary["retention_cutoff_1y"]
                c3y = summary["retention_cutoff_3y"]
                lines.append("")
                lines.append(
                    f"Retention zone (Top 20%): 1-Yr Q+M rank <= `{c1y}` "
                    f"or 3-Yr Q+M rank <= `{c3y}`."
                )
            lines.append("")
            lines.append("</details>")
            lines.append("")
    else:
        lines.append(f"### US S&P 500 — Top 3 (`{us_elig}` eligible of {us_cnt} · {latest_window})")
        lines.append("")
        lines.append("| Rank | Ticker | Company | Sector | 3Y Total Return | 3M Price Return |")
        lines.append("| :---: | :--- | :--- | :--- | :---: | :---: |")
        for item in latest_ranking[:3]:
            lines.append(
                f"| #{item.rank} | **{item.ticker}** | {item.name} | {item.sector or '—'} | "
                f"{_format_pct(item.return_3y_pct)} | {_format_pct(item.return_3m_pct)} |"
            )
        lines.append("")
        if latest_ranking and len(latest_ranking) >= 5:
            lines.append(
                f"- **Aggressive (Top 1):** **{latest_ranking[0].ticker}** · "
                f"**Balanced (Top 5):** {', '.join(f'**{r.ticker}**' for r in latest_ranking[:5])} "
                "*(Top 1 historically saw drawdowns up to −76%)*."
            )
            lines.append("")

        lines.append("<details>")
        lines.append(
            f"<summary>Full US S&amp;P 500 Top 10 for {latest_window} "
            "(Top 10 Variant and Staged Exit Watchlist)</summary>"
        )
        lines.append("")
        lines.append(
            "| Rank | Ticker | Company | Sector | 3Y Total Return | 3M Price Return | Top 3 Buy |"
        )
        lines.append("| :---: | :--- | :--- | :--- | :---: | :---: | :---: |")
        for item in latest_ranking[:10]:
            lines.append(
                f"| #{item.rank} | {item.ticker} | {item.name} | {item.sector or '—'} | "
                f"{_format_pct(item.return_3y_pct)} | {_format_pct(item.return_3m_pct)} | "
                f"{'Yes' if item.rank <= 3 else 'No'} |"
            )
        lines.append("")
        lines.append("</details>")
        lines.append("")

    if global_summary and global_summary.get("ftse100", {}).get("top5"):
        ftse = global_summary["ftse100"]
        ft_top5 = ftse["top5"]
        if ftse.get("ranking_rule") == QUALITY_MOMENTUM_RULE:
            ft_parts = [
                f"**{r['ticker']}** ({r['name']}, score `{r['score']:.1f}`, "
                f"12–1m `{_format_pct(r.get('return_12_1m_pct'))}`)"
                for r in ft_top5[:3]
            ]
        else:
            ft_parts = [
                f"**{r['ticker']}** ({r['name']}, `{_format_pct(r['return_3y_pct'])}` 3Y)"
                for r in ft_top5[:3]
            ]
        lines.append(
            f"- **UK FTSE 100 Top 3 ({ftse.get('latest_window', latest_window)}):** "
            + ", ".join(ft_parts)
            + " — see Deep Dive 3 below."
        )
        lines.append("")


def _render_deep_dive_sections(
    lines: list[str],
    *,
    summary: dict[str, Any],
    variants: dict[str, BacktestResult],
    sensitivity: dict[str, BacktestResult],
    subperiods: list[SubperiodRow],
    latest_ranking: list[RankedSecurity],
    history_by_window: list[tuple[str, str, int, list[RankedSecurity]]],
    holdings: list[Holding],
    rule6_recs: list[dict[str, Any]],
    global_summary: dict[str, Any] | None,
    has_comparison_chart: bool,
    has_benchmark_relative_chart: bool,
    ftse_history: list[tuple[str, str, list[RankedSecurity]]] | None,
    acwi_uk_history: list[tuple[str, str, list[RankedSecurity]]] | None,
    us_alloc_std: dict[str, Any] | None,
    global_alloc: dict[str, Any] | None,
    funding_comparison: dict[str, Any] | None,
) -> None:
    latest_window = summary["latest_window"]
    contribution = summary["monthly_contribution_gbp"]
    fee_pct = summary["fee_pct"]

    lines.append("## Guide to the Charts & Deep-Dive Reports")
    lines.append("")
    lines.append("| Chart File | What It Answers |")
    lines.append("| :--- | :--- |")
    lines.append(
        "| [`assets/hero_vs_sp500.png`](assets/hero_vs_sp500.png) | "
        "**The big picture:** how much `$100/mo` grows to vs. S&P 500 & ACWI trackers |"
    )
    if has_benchmark_relative_chart:
        lines.append(
            f"| [`{BENCHMARK_RELATIVE_CHART}`]({BENCHMARK_RELATIVE_CHART}) | "
            "How far each Top 3 strategy finished ahead of or behind its own benchmark |"
        )
    if has_comparison_chart:
        lines.append(
            "| [`assets/performance_markets_comparison.png`]"
            "(assets/performance_markets_comparison.png) | "
            "**Head-to-head markets:** US, All World UK ISA, Full ACWI & UK FTSE 100 since 2017 |"
        )
    lines.append(
        "| [`assets/performance*.png`](assets/performance.png) | "
        "Returns and drawdowns for Top 1, Top 3, Top 5, Top 10, and the staged exit variant |"
    )
    if us_alloc_std is not None:
        lines.append(
            "| [`assets/allocation_*.png`](assets/allocation_sp500.png) | "
            "**What you end up owning:** how portfolio `%` weights concentrate over time |"
        )
    if funding_comparison:
        lines.append(
            "| [`assets/funding_comparison_sp500.png`](assets/funding_comparison_sp500.png) | "
            "**DCA vs. Lump Sum:** why dropping `$10k` on Day 1 concentrates holdings far more |"
        )
    lines.append("")

    if has_benchmark_relative_chart:
        lines.append(f"![Top 3 strategies vs. their own benchmarks]({BENCHMARK_RELATIVE_CHART})")
        lines.append("")
        lines.append(
            "All lines use the same months. The chart divides each portfolio's cumulative "
            "growth factor by its benchmark's, using time-weighted returns. "
            "For example, a strategy up 20% against a benchmark up 10% sits at +9.1% "
            "(1.20 ÷ 1.10 − 1)."
        )
        lines.append("")

    if has_comparison_chart and global_summary:
        acwi_uk = global_summary.get("acwi_uk_accessible", {})
        acwi_all = global_summary.get("acwi_all", {})
        ftse = global_summary.get("ftse100", {})
        us_std = variants["Standard (Top 3)"].metrics

        lines.append(
            "![Cross-Market Performance Comparison](assets/performance_markets_comparison.png)"
        )
        lines.append("")
        lines.append(
            f"| Universe | Top 3 Picks (`{latest_window}`) | Window | "
            "Top 3 XIRR | Top 3 TWR CAGR | Max Drawdown |"
        )
        lines.append("| :--- | :--- | :---: | :---: | :---: | :---: |")
        us_p = ", ".join(
            f"**{r['ticker']}**" for r in summary.get("top3_picks", [])[:3]
        ) or ", ".join(f"**{r.ticker}**" for r in latest_ranking[:3])
        lines.append(
            f"| US S&P 500 (`{summary['priced_tickers_count']}` stocks) | {us_p} | "
            f"{summary['backtest_start_window']}..{latest_window} | "
            f"{_format_plain_pct(us_std.xirr_pct)} | {_format_plain_pct(us_std.twr_cagr_pct)} | "
            f"{us_std.max_drawdown_pct:.1f}% |"
        )
        if acwi_uk:
            au_p = ", ".join(f"**{r['ticker']}**" for r in acwi_uk.get("top3", []))
            au_s = acwi_uk.get("variants", {}).get("Standard (Top 3)", {})
            au_x = _format_plain_pct(au_s.get("xirr_pct"))
            au_twr = _format_plain_pct(au_s.get("twr_cagr_pct"))
            lines.append(
                f"| All World — UK-Accessible ACWI (`{acwi_uk.get('universe_size', 0)}`) | "
                f"{au_p} | {acwi_uk.get('start_window')}..{acwi_uk.get('latest_window')} | "
                f"{au_x} | {au_twr} | {au_s.get('max_drawdown_pct', 0.0):.1f}% |"
            )
        if acwi_all:
            aa_p = ", ".join(f"**{r['ticker']}**" for r in acwi_all.get("top3", []))
            aa_s = acwi_all.get("variants", {}).get("Standard (Top 3)", {})
            aa_x = _format_plain_pct(aa_s.get("xirr_pct"))
            aa_twr = _format_plain_pct(aa_s.get("twr_cagr_pct"))
            lines.append(
                f"| All World — Full ACWI (`{acwi_all.get('universe_size', 0)}`) | "
                f"{aa_p} | {acwi_all.get('start_window')}..{acwi_all.get('latest_window')} | "
                f"{aa_x} | {aa_twr} | {aa_s.get('max_drawdown_pct', 0.0):.1f}% |"
            )
        if ftse:
            f_p = ", ".join(f"**{r['ticker']}**" for r in ftse.get("top5", [])[:3])
            f_s = ftse.get("variants", {}).get("Standard (Top 3)", {})
            f_x = _format_plain_pct(f_s.get("xirr_pct"))
            f_twr = _format_plain_pct(f_s.get("twr_cagr_pct"))
            lines.append(
                f"| UK FTSE 100 (`{ftse.get('universe_size', 0)}`) | "
                f"{f_p} | {ftse.get('start_window')}..{ftse.get('latest_window')} | "
                f"{f_x} | {f_twr} | {f_s.get('max_drawdown_pct', 0.0):.1f}% |"
            )
        lines.append("")

    # Deep Dive 1: US S&P 500
    lines.append("<details>")
    lines.append(
        "<summary>Deep Dive 1 — US S&amp;P 500 (20-Year Survivorship-Aware Backtest, "
        f"{summary['backtest_start_window']}..{latest_window})</summary>"
    )
    lines.append("")
    lines.append("![Monthly Momentum Performance](assets/performance.png)")
    lines.append("")
    lines.append(
        f"Monthly £{contribution:,.0f} DCA simulation across **{summary['windows_count']}** "
        f"windows (**{summary['backtest_start_window']}** to **{latest_window}**, "
        f"`£{summary['total_contributed_gbp']:,.0f}` invested, `{fee_pct:.2f}%` US FX fee vs "
        "`0.00%` `^SP500TR`):"
    )
    lines.append("")
    lines.append(
        "| Variant | Ending Value | XIRR | TWR CAGR | Max Drawdown | "
        "Top Holding (%) | 5Y Rolling Win vs S&P 500 TR |"
    )
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
    for name in _ORDERED_VARIANT_LABELS:
        m = variants[name].metrics
        win_str = (
            f"{m.rolling_5y.win_rate_pct:.1f}% "
            f"({m.rolling_5y.win_count}/{m.rolling_5y.windows_count})"
            if m.rolling_5y
            else "—"
        )
        top_h = (
            f"{m.top_holding_ticker} ({m.top_holding_weight_pct:.1f}%)"
            if m.top_holding_ticker
            else "—"
        )
        lines.append(
            f"| {_display_variant_label(name)} | £{m.ending_value:,.0f} | "
            f"{_format_plain_pct(m.xirr_pct)} | "
            f"{_format_plain_pct(m.twr_cagr_pct)} | {m.max_drawdown_pct:.1f}% | "
            f"{top_h} | {win_str} |"
        )
    for s_name, s_res in sensitivity.items():
        m = s_res.metrics
        win_str = (
            f"{m.rolling_5y.win_rate_pct:.1f}% "
            f"({m.rolling_5y.win_count}/{m.rolling_5y.windows_count})"
            if m.rolling_5y
            else "—"
        )
        top_h = (
            f"{m.top_holding_ticker} ({m.top_holding_weight_pct:.1f}%)"
            if m.top_holding_ticker
            else "—"
        )
        lines.append(
            f"| *{s_name}* | £{m.ending_value:,.0f} | {_format_plain_pct(m.xirr_pct)} | "
            f"{_format_plain_pct(m.twr_cagr_pct)} | {m.max_drawdown_pct:.1f}% | "
            f"{top_h} | {win_str} |"
        )
    std_m = variants["Standard (Top 3)"].metrics
    if std_m.benchmark_ending_value is not None:
        bench_dd = (
            f"{std_m.benchmark_max_drawdown_pct:.1f}%"
            if std_m.benchmark_max_drawdown_pct is not None
            else "—"
        )
        lines.append(
            f"| S&P 500 Total Return (`^SP500TR`) | £{std_m.benchmark_ending_value:,.0f} | "
            f"{_format_plain_pct(std_m.benchmark_xirr_pct)} | "
            f"{_format_plain_pct(std_m.benchmark_twr_cagr_pct)} | "
            f"{bench_dd} | Cap-weighted | Baseline |"
        )
    lines.append("")

    if summary.get("survivorship_warning"):
        lines.append(
            "> **Survivorship-Bias Note:** Constituents lack historical exit dates; pre-snapshot "
            "periods carry survivorship bias."
        )
    else:
        lines.append(
            "> **Historical Dataset Coverage:** Built from point-in-time S&P 500 membership "
            "(`fja05680/sp500` back to 1996 + live Wikipedia updates) and US stock price "
            f"histories (`weib08/Stocks-Daily-Price` + Yahoo Finance, "
            f"`{summary['priced_tickers_count']}` active and delisted tickers; OTC bankruptcy "
            "tickers such as `LEHMQ`, `BSC`, `SIVB`, and `FRC` are absent). See "
            "[docs/research.md](docs/research.md)."
        )
    lines.append("")

    if subperiods:
        lines.append("### Historical Sub-Period Breakdown (XIRR % / Year)")
        lines.append("")
        lines.append("| Period | Top 1 | Top 3 | Top 5 | Top 10 | S&P 500 TR |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: |")
        for sp in subperiods:
            lines.append(
                f"| {sp.period_label} ({sp.start_month}..{sp.end_month}) | "
                f"{_format_plain_pct(sp.top1_xirr_pct)} | {_format_plain_pct(sp.top3_xirr_pct)} | "
                f"{_format_plain_pct(sp.top5_xirr_pct)} | {_format_plain_pct(sp.top10_xirr_pct)} | "
                f"{_format_plain_pct(sp.benchmark_xirr_pct)} |"
            )
        lines.append("")

    active_holdings = [h for h in holdings if h.status in ACTIVE_STATUSES]
    actionable_r6 = [
        r
        for r in rule6_recs
        if r["action"]
        in {
            Rule6ActionType.SELL_THIRD.value,
            Rule6ActionType.SELL_HALF.value,
            Rule6ActionType.SELL_REMAINING.value,
            Rule6ActionType.RESET_TOP10.value,
        }
    ]
    lines.append("### US Model Portfolio and Staged Exits")
    lines.append("")
    lines.append(
        f"- **Active model positions (Top 3 with staged exits)** · `{len(active_holdings)}` "
        "([`data/model_holdings.csv`](data/model_holdings.csv))."
    )
    if actionable_r6:
        for rec in actionable_r6:
            message = rec["message"].replace("stop Rule 6 selling", "pause staged exits")
            lines.append(f"- **{rec['ticker']}** · {message}")
    else:
        lines.append("- No staged exit signals this month.")

    sorted_out = sorted(rule6_recs, key=lambda r: int(r["months_out_of_top10"]), reverse=True)[:5]
    if sorted_out:
        lines.append("")
        status_labels = {
            HoldingStatus.HOLDING.value: "Holding",
            HoldingStatus.RULE6_STAGE1_SOLD.value: "First trim completed",
            HoldingStatus.RULE6_STAGE2_SOLD.value: "Second trim completed",
        }
        lines.append("| Ticker | Company | Months Out of Top 10 | Status | Next Exit Check |")
        lines.append("| :--- | :--- | :---: | :--- | :---: |")
        for rec in sorted_out:
            lines.append(
                f"| {rec['ticker']} | {rec['name']} | {rec['months_out_of_top10']}m | "
                f"{status_labels.get(rec['status'], rec['status'])} | "
                f"{rec['next_milestone_month'] or '—'} |"
            )
    lines.append("")

    lines.append("### US S&P 500 — Latest 12 Monthly Windows")
    lines.append("")
    lines.append(
        "| Window | Signal Data | Top 3 (Standard Equal Split) | Top 1 | Ranks 4–10 | Eligible |"
    )
    lines.append("| :--- | :--- | :--- | :--- | :--- | :---: |")
    rev_windows = list(reversed(history_by_window))
    for win_m, sig_m, elig_cnt, ranks in rev_windows[:12]:
        top3_str = ", ".join(f"**{r.ticker}** ({r.return_3y_pct:+.0f}%)" for r in ranks[:3])
        top1_str = f"{ranks[0].ticker}" if ranks else "—"
        rest_str = ", ".join(r.ticker for r in ranks[3:10]) if len(ranks) > 3 else "—"
        lines.append(f"| {win_m} | {sig_m} | {top3_str} | {top1_str} | {rest_str} | {elig_cnt} |")
    lines.append("")

    if len(rev_windows) > 12:
        lines.append("<details>")
        lines.append(
            f"<summary>Full US S&amp;P 500 Pick History ({len(rev_windows)} windows: "
            f"{history_by_window[0][0]} to {history_by_window[-1][0]})</summary>"
        )
        lines.append("")
        lines.append("| Window | Signal Data | Top 3 (Standard) | Top 1 | Ranks 4–10 | Eligible |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :---: |")
        for win_m, sig_m, elig_cnt, ranks in rev_windows:
            top3_str = ", ".join(r.ticker for r in ranks[:3])
            top1_str = ranks[0].ticker if ranks else "—"
            rest_str = ", ".join(r.ticker for r in ranks[3:10]) if len(ranks) > 3 else "—"
            lines.append(
                f"| {win_m} | {sig_m} | {top3_str} | {top1_str} | {rest_str} | {elig_cnt} |"
            )
        lines.append("")
        lines.append("</details>")
        lines.append("")

    lines.append("</details>")
    lines.append("")

    # Deep Dive 2: All World (MSCI ACWI)
    if global_summary and global_summary.get("acwi_uk_accessible"):
        acwi_uk = global_summary["acwi_uk_accessible"]
        acwi_all = global_summary.get("acwi_all", {})
        uk_cnt = acwi_uk.get("universe_size", 0)
        all_cnt = acwi_all.get("universe_size", 0)
        lines.append("<details>")
        lines.append(
            "<summary>Deep Dive 2 — All World (iShares MSCI ACWI: "
            f"UK ISA `{uk_cnt}` vs Full `{all_cnt}`)</summary>"
        )
        lines.append("")
        lines.append(
            f"Built from **iShares MSCI ACWI ETF** holdings (`{all_cnt}` global "
            f"equities converted to USD). `{uk_cnt}` stocks trade on UK retail "
            "Stocks & Shares ISA exchanges (US, UK, Canada, Western Europe/Nordics)."
        )
        lines.append("")
        lines.append(
            "![All World UK-Accessible Performance](assets/performance_acwi_uk_accessible.png)"
        )
        lines.append("")
        _render_json_variant_table(
            lines,
            acwi_uk.get("variants", {}),
            currency_sym="$",
            ending_key="ending_value",
            bench_name="iShares MSCI ACWI ETF (`ACWI`)",
            bench_ending=acwi_uk.get("benchmark_acwi_ending_value"),
            bench_xirr=acwi_uk.get("benchmark_acwi_xirr_pct"),
            bench_twr=acwi_uk.get("benchmark_acwi_twr_cagr_pct"),
            bench_dd=acwi_uk.get("benchmark_acwi_max_drawdown_pct"),
            win_col_label="5Y Rolling Win vs ACWI ETF",
        )
        lines.append("")

        if acwi_uk_history:
            _render_window_history_tables(
                lines,
                acwi_uk_history,
                heading="All World (UK-Accessible) — Latest 12 Monthly Windows",
                full_label="Full UK-Accessible ACWI Monthly Pick History",
            )

        if acwi_all:
            lines.append(
                f"### All World — Full Unfiltered ACWI ({acwi_all['latest_window']} · "
                f"`{all_cnt}` equities)"
            )
            lines.append("")
            lines.append("![All World Full ACWI Performance](assets/performance_acwi.png)")
            lines.append("")
            _render_json_variant_table(
                lines,
                acwi_all.get("variants", {}),
                currency_sym="$",
                ending_key="ending_value",
                bench_name="iShares MSCI ACWI ETF (`ACWI`)",
                bench_ending=acwi_all.get("benchmark_acwi_ending_value"),
                bench_xirr=acwi_all.get("benchmark_acwi_xirr_pct"),
                bench_twr=acwi_all.get("benchmark_acwi_twr_cagr_pct"),
                bench_dd=acwi_all.get("benchmark_acwi_max_drawdown_pct"),
                win_col_label="5Y Rolling Win vs ACWI ETF",
            )
            lines.append("")
            lines.append(
                "| Rank | Ticker | Company | Location | Exchange | "
                "3Y Return (USD) | 3M Return (USD) | UK ISA Accessible |"
            )
            lines.append("| :---: | :--- | :--- | :--- | :--- | :---: | :---: | :--- |")
            for item in acwi_all.get("top15", []):
                acc_badge = "Yes" if item["uk_accessible"] else f"**No** — {item['uk_access_note']}"
                lines.append(
                    f"| #{item['rank']} | {item['ticker']} | {item['name']} | {item['location']} | "
                    f"{item['exchange']} | {_format_pct(item['return_3y_usd_pct'])} | "
                    f"{_format_pct(item['return_3m_usd_pct'])} | {acc_badge} |"
                )
            lines.append("")

        lines.append("</details>")
        lines.append("")

    # Deep Dive 3: UK FTSE 100
    if global_summary and global_summary.get("ftse100", {}).get("top5"):
        ftse = global_summary["ftse100"]
        f_win = ftse.get("latest_window", latest_window)
        lines.append("<details>")
        lines.append(
            f"<summary>Deep Dive 3 — UK Market (FTSE 100 · GBP with 0.50% Stamp Duty, "
            f"{f_win})</summary>"
        )
        lines.append("")
        lines.append(
            f"Evaluated across `{ftse.get('universe_size', 0)}` FTSE 100 constituents "
            f"(`{ftse.get('latest_eligible_count', 0)}` eligible in {f_win}, `0.50%` stamp duty "
            "on buys / `0%` on sells)."
        )
        lines.append("")
        lines.append("![UK FTSE 100 Performance](assets/performance_ftse100.png)")
        lines.append("")
        _render_json_variant_table(
            lines,
            ftse.get("variants", {}),
            currency_sym="£",
            ending_key="ending_value_gbp",
            bench_name="FTSE 100 TR ETF (`ISF.L`)",
            bench_ending=ftse.get("benchmark_ftse_tr_etf_ending_value"),
            bench_xirr=ftse.get("benchmark_ftse_tr_etf_xirr_pct"),
            bench_twr=ftse.get("benchmark_ftse_tr_etf_twr_cagr_pct"),
            bench_dd=ftse.get("benchmark_ftse_tr_etf_max_drawdown_pct"),
            win_col_label="5Y Rolling Win vs ISF.L",
        )
        lines.append("")
        ftse_top10 = ftse.get("top10", ftse["top5"])
        lines.append(f"### FTSE 100 Top 10 ({f_win})")
        lines.append("")
        if ftse.get("ranking_rule") == QUALITY_MOMENTUM_RULE:
            lines.append(
                "| Rank | Ticker | Company | Sector | Score | 12–1m Return | 12m Vol | "
                "Gross Margin | GP / Assets | 3Y Q+M Rank | Top 3 Buy |"
            )
            lines.append(
                "| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | "
                ":---: | :---: |"
            )
            for item in ftse_top10[:10]:
                sec = item.get("sector") or "—"
                buy_flag = "Yes" if item["rank"] <= 3 else "No"
                lines.append(
                    f"| #{item['rank']} | {item['ticker']} | {item['name']} | {sec} | "
                    f"{_format_score(item.get('score'))} | "
                    f"{_format_pct(item.get('return_12_1m_pct'))} | "
                    f"{_format_plain_pct(item.get('volatility_12m_pct'))} | "
                    f"{_format_plain_pct(item.get('gross_margin_pct'))} | "
                    f"{_format_plain_pct(item.get('gp_to_assets_pct'))} | "
                    f"{_format_rank(item.get('rank_3y_qm'))} | {buy_flag} |"
                )
        else:
            lines.append(
                "| Rank | Ticker | Company | Sector | 3Y Total Return | "
                "3M Price Return | Top 3 Buy |"
            )
            lines.append("| :---: | :--- | :--- | :--- | :---: | :---: | :---: |")
            for item in ftse_top10[:10]:
                sec = item.get("sector") or "—"
                r3y = _format_pct(item["return_3y_pct"])
                r3m = _format_pct(item["return_3m_pct"])
                buy_flag = "Yes" if item["rank"] <= 3 else "No"
                lines.append(
                    f"| #{item['rank']} | {item['ticker']} | {item['name']} | {sec} | "
                    f"{r3y} | {r3m} | {buy_flag} |"
                )
        lines.append("")
        if ftse_history:
            _render_window_history_tables(
                lines,
                ftse_history,
                heading="UK FTSE 100 — Latest 12 Monthly Windows",
                full_label="Full FTSE 100 Monthly Pick History",
            )
        lines.append("</details>")
        lines.append("")

    # Deep Dive 4: Portfolio Composition & Concentration
    if us_alloc_std is not None:
        lines.append("<details>")
        lines.append(
            "<summary>Deep Dive 4 — Portfolio Composition Over Time "
            "(% Weights &amp; Concentration)</summary>"
        )
        lines.append("")
        lines.append(
            "Because each month buys the current Top 3 and holds previous winners, early "
            "compounding leaders naturally swell into concentrated weights before later "
            "winners join the portfolio."
        )
        lines.append("")
        lines.append(
            "| Universe | Active Stocks | Largest Holding | Top 5 Combined | "
            "Top 10 Combined | Effective N | Top 3 Portfolio Weights Today |"
        )
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :--- |")

        alloc_rows: list[tuple[str, dict[str, Any]]] = [("US S&P 500 (20y)", us_alloc_std)]
        if global_alloc:
            for key, lbl in (
                ("acwi_uk_accessible", "All World — UK-Accessible ACWI"),
                ("acwi_all", "All World — Full ACWI"),
                ("ftse100", "UK FTSE 100"),
            ):
                blk = global_alloc.get(key, {}).get("Standard (Top 3)")
                if blk:
                    alloc_rows.append((lbl, blk))

        for lbl, alloc in alloc_rows:
            top3_w = ", ".join(
                f"**{item['ticker']}** ({item['weight_pct']:.1f}%)"
                for item in alloc.get("final_top10", [])[:3]
            )
            lines.append(
                f"| {lbl} | {alloc['final_holdings_count']} | "
                f"**{alloc['final_top1_ticker']}** ({alloc['final_top1_pct']:.1f}%) | "
                f"{alloc['final_top5_pct']:.1f}% | {alloc['final_top10_pct']:.1f}% | "
                f"{alloc['final_effective_n']:.1f} | {top3_w} |"
            )
        lines.append("")
        lines.append("![US S&P 500 Portfolio Allocation Over Time](assets/allocation_sp500.png)")
        lines.append("")
        if global_alloc and global_alloc.get("acwi_uk_accessible"):
            lines.append(
                "![All World UK-Accessible Portfolio Allocation]"
                "(assets/allocation_acwi_uk_accessible.png)"
            )
            lines.append("")
        if global_alloc and global_alloc.get("acwi_all"):
            lines.append("![Full ACWI Portfolio Allocation](assets/allocation_acwi.png)")
            lines.append("")
        if global_alloc and global_alloc.get("ftse100"):
            lines.append("![UK FTSE 100 Portfolio Allocation](assets/allocation_ftse100.png)")
            lines.append("")
        lines.append("</details>")
        lines.append("")

    # Deep Dive 5: Funding Schedule Impact
    if funding_comparison:
        lines.append("<details>")
        lines.append(
            "<summary>Deep Dive 5 — Funding Schedule Impact: Monthly DCA ($100/mo) "
            "vs. Day-1 Lump Sum ($10,000)</summary>"
        )
        lines.append("")
        lines.append(
            "- **Monthly DCA is scale-invariant in percentage terms:** Investing `$100/mo` vs "
            "`£500/mo` produces the exact same monthly `%` portfolio weights, XIRR, and TWR CAGR "
            "(totals scale `5x`)."
        )
        lines.append(
            "- **Day-1 lump sums reshape portfolio concentration:** Starting with `$10,000` "
            "(or `£10,000`) invests `100x` a monthly tranche into Month 1's Top 3 and holds "
            "those early winners unless staged exits trim them."
        )
        lines.append(
            "- **Rebased TWR Index vs. Lump Sum:** Variant charts plot the **rebased TWR index** "
            "(`start = 10,000`) of the monthly DCA portfolio rather than a Day-1 lump-sum account."
        )
        lines.append("")
        lines.append(
            "![Funding Schedule Portfolio Comparison](assets/funding_comparison_sp500.png)"
        )
        lines.append("")
        lines.append(
            "| Universe | Schedule | Invested | Ending Value | XIRR | Max DD | "
            "Active N | Eff N | #1 Holding |"
        )
        lines.append("| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |")

        schedule_rows: tuple[tuple[str, str], ...] = (
            ("dca_100", "Pure DCA (100/mo)"),
            ("lump_10k_dca_100", "Lump 10k + 100/mo"),
            ("lump_10k_dca_100_r6", "Lump 10k + 100/mo + staged exits"),
            ("lump_10k_only", "Pure Lump 10k (0/mo)"),
            ("lump_10k_only_r6", "Pure Lump 10k + staged exits"),
        )
        market_specs: tuple[tuple[str, str, str], ...] = (
            ("sp500", "US S&P 500", "$"),
            ("acwi_uk_accessible", "All World (UK ISA)", "$"),
            ("acwi_all", "All World (Full ACWI)", "$"),
            ("ftse100", "UK FTSE 100", "£"),
        )
        for m_key, m_label, sym in market_specs:
            blk = funding_comparison.get(m_key)
            if not isinstance(blk, dict):
                continue
            for s_key, s_label in schedule_rows:
                sc = blk.get(s_key)
                if not isinstance(sc, dict):
                    continue
                alloc = sc.get("allocation") or {}
                top1_t = alloc.get("final_top1_ticker") or "—"
                top1_w = float(alloc.get("final_top1_pct") or 0.0)
                eff_n = float(alloc.get("final_effective_n") or 0.0)
                n_act = int(alloc.get("final_holdings_count") or 0)
                lines.append(
                    f"| {m_label} | {s_label} | {sym}{sc['total_contributed']:,.0f} | "
                    f"{sym}{sc['ending_value']:,.0f} | {_format_plain_pct(sc.get('xirr_pct'))} | "
                    f"{float(sc['max_drawdown_pct']):.1f}% | {n_act} | {eff_n:.1f} | "
                    f"**{top1_t}** ({top1_w:.1f}%) |"
                )
        lines.append("")
        lines.append("</details>")
        lines.append("")


def _render_readme_block(
    summary: dict[str, Any],
    global_summary: dict[str, Any] | None = None,
    hero_stats: dict[str, Any] | None = None,
    has_live_chart: bool = False,
) -> str:
    lines: list[str] = []
    _render_picks_overview(lines, summary, global_summary)
    _render_live_section(lines, has_live_chart=has_live_chart)
    _render_backtest_summary(lines, hero_stats)
    _render_how_it_works(lines)
    return "\n".join(lines)


def _render_full_report(
    summary: dict[str, Any],
    variants: dict[str, BacktestResult],
    sensitivity: dict[str, BacktestResult],
    subperiods: list[SubperiodRow],
    latest_ranking: list[RankedSecurity],
    history_by_window: list[tuple[str, str, int, list[RankedSecurity]]],
    holdings: list[Holding],
    rule6_recs: list[dict[str, Any]],
    global_summary: dict[str, Any] | None = None,
    has_comparison_chart: bool = False,
    has_benchmark_relative_chart: bool = False,
    ftse_history: list[tuple[str, str, list[RankedSecurity]]] | None = None,
    acwi_uk_history: list[tuple[str, str, list[RankedSecurity]]] | None = None,
    us_alloc_std: dict[str, Any] | None = None,
    global_alloc: dict[str, Any] | None = None,
    funding_comparison: dict[str, Any] | None = None,
    hero_stats: dict[str, Any] | None = None,
) -> str:
    """Render ``docs/report.md``: the detailed rankings, variants, and history tables."""
    lines: list[str] = [
        "# Monthly Momentum — full report",
        "",
        "Generated by `monthly-momentum report`; edits are overwritten. "
        "Back to the [README](../README.md).",
        "",
    ]
    _render_latest_picks_section(
        lines,
        summary=summary,
        latest_ranking=latest_ranking,
        global_summary=global_summary,
    )
    _render_backtest_detail(
        lines,
        summary=summary,
        variants=variants,
        global_summary=global_summary,
        us_alloc_std=us_alloc_std,
        global_alloc=global_alloc,
        hero_stats=hero_stats,
    )
    _render_rejected_alternatives(lines)
    _render_deep_dive_sections(
        lines,
        summary=summary,
        variants=variants,
        sensitivity=sensitivity,
        subperiods=subperiods,
        latest_ranking=latest_ranking,
        history_by_window=history_by_window,
        holdings=holdings,
        rule6_recs=rule6_recs,
        global_summary=global_summary,
        has_comparison_chart=has_comparison_chart,
        has_benchmark_relative_chart=has_benchmark_relative_chart,
        ftse_history=ftse_history,
        acwi_uk_history=acwi_uk_history,
        us_alloc_std=us_alloc_std,
        global_alloc=global_alloc,
        funding_comparison=funding_comparison,
    )
    text = "\n".join(lines).rstrip() + "\n"
    # Paths in the shared renderers are relative to the repo root; this file lives in docs/.
    text = re.sub(r"\]\(docs/", "](", text)
    text = re.sub(r"\]\((assets|data|templates|src|tests)/", r"](../\1/", text)
    return text


def _update_readme_file(readme_path: Path, generated_block: str) -> None:
    replacement = f"{README_START_MARKER}\n\n{generated_block.strip()}\n\n{README_END_MARKER}"
    if readme_path.exists():
        content = readme_path.read_text(encoding="utf-8")
        pattern = re.compile(
            re.escape(README_START_MARKER) + r".*?" + re.escape(README_END_MARKER),
            flags=re.DOTALL,
        )
        if pattern.search(content):
            updated = pattern.sub(lambda _m: replacement, content, count=1)
        else:
            updated = content.rstrip() + "\n\n" + replacement + "\n"
    else:
        updated = "# Monthly Momentum\n\n" + replacement + "\n"
    readme_path.write_text(updated, encoding="utf-8")


def _stock_value_panel(
    result: BacktestResult, *, label: str, scale: float, top_k: int = 6
) -> dict[str, Any]:
    """Split each month's portfolio value into its biggest final holdings plus the rest."""
    pts = result.points
    values = [
        {
            tk: w / 100.0 * pt.portfolio_value * scale
            for tk, w in pt.holdings_weights.items()
            if tk != "CASH" and w > 0.0
        }
        for pt in pts
    ]
    final = values[-1]
    top = sorted(final, key=lambda t: final[t], reverse=True)[:top_k]
    names: dict[str, str] = {}
    for rec in result.final_holdings:
        if rec.get("ticker") and rec.get("name"):
            names[rec["ticker"]] = rec["name"]
    for r_res in result.rankings_by_window:
        for item in r_res.ranked:
            if item.name:
                names.setdefault(item.ticker, item.name)
    # Cash paid in per stock: each month's new deposit split equally across that month's
    # picks (recycled takeover proceeds are not new money, so they are not counted).
    invested: dict[str, float] = {}
    prev_cum = 0.0
    for pt in pts:
        deposit = pt.contributed_cum - prev_cum
        prev_cum = pt.contributed_cum
        if deposit > 0.0 and pt.top_picks:
            for tk in pt.top_picks:
                invested[tk] = invested.get(tk, 0.0) + deposit * scale / len(pt.top_picks)
    invested_other = sum(v for tk, v in invested.items() if tk not in top)
    return {
        "label": label,
        "invested": {**{tk: invested.get(tk, 0.0) for tk in top}, "Other": invested_other},
        "dates": [pt.dt for pt in pts],
        "cash": [pt.contributed_cum * scale for pt in pts],
        "bands": [(tk, [v.get(tk, 0.0) for v in values]) for tk in top],
        "other": [sum(x for tk, x in v.items() if tk not in top) for v in values],
        "names": names,
    }


def _study_month(label: str) -> date:
    """First day of the month for a ``YYYY-MM`` or part-month ``YYYY-MM-DD`` label."""
    return date(int(label[:4]), int(label[5:7]), 1)


def _load_new_rule_panels(path: Path) -> list[dict[str, Any]]:
    """Read the saved study values into chart panels with money-weighted returns."""
    with path.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    panels: list[dict[str, Any]] = []
    for window, show_events in (("60y", False), ("20y", True)):
        used = [r for r in rows if r[f"rule_{window}"]]
        months = [_study_month(r["month"]) for r in used]
        panel: dict[str, Any] = {
            # Deposits go in at the start of each month; values are month-end.
            "dates": [date(d.year + d.month // 12, d.month % 12 + 1, 1) for d in months],
            "show_events": show_events,
        }
        panel["dates"] = [d - timedelta(days=1) for d in panel["dates"]]
        if len(used[-1]["month"]) == 10:  # part month, valued on that day
            panel["dates"][-1] = date.fromisoformat(used[-1]["month"])
        for name in ("rule", "old_rule", "tracker"):
            values = [float(r[f"{name}_{window}"]) for r in used]
            flows = [(d, -100.0) for d in months]
            panel[name] = values
            panel[f"{name}_irr_pct"] = compute_xirr([*flows, (panel["dates"][-1], values[-1])])
        panels.append(panel)
    return panels


def rebuild_public_reports(
    root_dir: Path = Path("."),
    contribution: float = 500.0,
    fee_pct: float = 0.15,
    *,
    picks_updated_on: date | None = None,
) -> PublicReportSummary:
    """Deterministically build rankings, model holdings, charts, and README offline."""
    data_dir = root_dir / "data"
    history_const_path = data_dir / "constituents_history.csv"
    active_const_path = data_dir / "constituents.csv"
    constituents_path = history_const_path if history_const_path.exists() else active_const_path
    prices_path = data_dir / "monthly_prices.csv"
    snapshots_path = data_dir / "constituent_snapshots.csv"
    events_path = data_dir / "events.csv"
    summary_json_path = data_dir / "summary.json"

    if not constituents_path.exists() or not prices_path.exists():
        raise FileNotFoundError(
            f"Expected {constituents_path} and {prices_path}. Run `monthly-momentum refresh` first."
        )

    dataset = load_backtest_dataset(
        prices_path=prices_path,
        constituents_path=constituents_path,
        events_path=events_path if events_path.exists() else None,
        benchmark_ticker="^SP500TR",
        snapshots_path=snapshots_path if snapshots_path.exists() else None,
    )

    from monthly_momentum.normalize import add_months as _add_months

    first_equity_months = [min(tmap.keys()) for tmap in dataset.prices.values() if tmap]
    auto_start_month: str | None = None
    if first_equity_months:
        earliest_stock_month = min(first_equity_months)
        auto_start_month = _add_months(earliest_stock_month, 37)

    base_cfg = BacktestConfig(
        start_month=auto_start_month,
        monthly_contribution=contribution,
        top_n=3,
        rule6_enabled=False,
        fee_pct=fee_pct,
        sell_fee_pct=fee_pct,
        benchmark_fee_pct=0.0,
        signal_mode="next_month",
    )
    variant_list = compare_variants(dataset, base_cfg)
    variants = {v.label: v.result for v in variant_list}
    std_res = variants["Standard (Top 3)"]
    std_r6_res = variants["Standard (Top 3 + Rule 6)"]

    latest_pt = std_res.points[-1]
    std_metrics = std_res.metrics

    sensitivity, subperiods = _compute_sensitivity_and_subperiods(
        dataset=dataset,
        base_cfg=base_cfg,
        start_window=std_res.points[0].window_month,
        end_window=latest_pt.window_month,
    )

    latest_ranking_result = std_res.rankings_by_window[-1]
    latest_ranking_path = data_dir / "rankings" / "latest.csv"

    us_fund_month, us_fund = load_annual_accounts(
        data_dir / ANNUAL_ACCOUNTS_FILE, latest_pt.signal_month
    )
    us_qm: QualityMomentumRanking | None = None
    if us_fund:
        active_us_tickers = set(dataset.snapshots_by_month.get(latest_pt.window_month) or ())
        if not active_us_tickers:
            sig_dt = dataset.month_dates.get(latest_pt.signal_month)
            if sig_dt is not None:
                active_us_tickers = {
                    c.ticker
                    for c in dataset.constituents
                    if c.start_date <= sig_dt and (c.end_date is None or sig_dt <= c.end_date)
                }
            if not active_us_tickers:
                active_us_tickers = {c.ticker for c in dataset.constituents if c.end_date is None}
            if not active_us_tickers:
                active_us_tickers = {c.ticker for c in dataset.constituents}
        us_meta_lookup = {
            tk: (iv.name, iv.sector, iv.index) for tk, iv in dataset.constituent_meta.items()
        }
        cand_us_qm = rank_quality_momentum(
            dataset.prices,
            window_month=latest_pt.window_month,
            signal_month=latest_pt.signal_month,
            fundamentals=us_fund,
            fundamentals_month=us_fund_month,
            active_tickers=active_us_tickers,
            meta_by_ticker=us_meta_lookup,
            index="S&P 500",
            top_n=3,
        )
        if cand_us_qm.ranked:
            us_qm = cand_us_qm

    if us_qm is not None:
        write_qm_ranking_csv(us_qm, latest_ranking_path, limit=25)
        write_sell_check_csv(
            SellCheck.from_ranking(
                us_qm, {t: us_meta_lookup.get(t, (t, "", ""))[0] for t in active_us_tickers}
            ),
            data_dir / "rankings" / "sell_check.csv",
        )
    else:
        write_ranking_csv(latest_ranking_result, latest_ranking_path, limit=10)

    history_rows: list[RankedSecurity] = []
    history_by_window: list[tuple[str, str, int, list[RankedSecurity]]] = []
    for pt, r_res in zip(std_res.points, std_res.rankings_by_window, strict=True):
        top10 = r_res.top10
        history_rows.extend(top10)
        history_by_window.append((pt.window_month, pt.signal_month, pt.eligible_count, top10))

    history_ranking_path = data_dir / "rankings" / "history.csv"
    write_ranking_history_csv(history_rows, history_ranking_path)

    model_holdings, rule6_recs = build_model_holdings(std_res, std_r6_res)
    model_holdings_path = data_dir / "model_holdings.csv"
    write_holdings_csv(model_holdings, model_holdings_path)

    performance_csv_path = data_dir / "performance.csv"
    perf_rows = write_variants_performance_csv(variants, performance_csv_path)

    variant_summary_json: dict[str, Any] = {}
    for name, res in list(variants.items()) + list(sensitivity.items()):
        m = res.metrics
        variant_summary_json[name] = {
            "ending_value_gbp": round(m.ending_value, 2),
            "xirr_pct": round(m.xirr_pct, 2) if m.xirr_pct is not None else None,
            "twr_cagr_pct": round(m.twr_cagr_pct, 2) if m.twr_cagr_pct is not None else None,
            "max_drawdown_pct": round(m.max_drawdown_pct, 2),
            "top_holding_ticker": m.top_holding_ticker,
            "top_holding_weight_pct": round(m.top_holding_weight_pct, 2),
            "max_single_holding_weight_pct": round(m.max_single_holding_weight_pct, 2),
            "rolling_5y_win_rate_pct": (
                round(m.rolling_5y.win_rate_pct, 2) if m.rolling_5y else None
            ),
            "rule6_exits_count": m.rule6_exits_count,
            "delistings_liquidated_count": m.delistings_liquidated_count,
        }
    if std_metrics.benchmark_ending_value is not None:
        variant_summary_json["S&P 500 TR (^SP500TR)"] = {
            "ending_value_gbp": round(std_metrics.benchmark_ending_value, 2),
            "xirr_pct": (
                round(std_metrics.benchmark_xirr_pct, 2)
                if std_metrics.benchmark_xirr_pct is not None
                else None
            ),
            "twr_cagr_pct": (
                round(std_metrics.benchmark_twr_cagr_pct, 2)
                if std_metrics.benchmark_twr_cagr_pct is not None
                else None
            ),
            "max_drawdown_pct": (
                round(std_metrics.benchmark_max_drawdown_pct, 2)
                if std_metrics.benchmark_max_drawdown_pct is not None
                else None
            ),
        }

    active_constituents_count = len(
        {ticker_match_key(c.ticker) for c in dataset.constituents if c.end_date is None}
    )
    if active_constituents_count == 0:
        active_constituents_count = len({ticker_match_key(c.ticker) for c in dataset.constituents})

    if us_qm is not None:
        us_top10_payload = [
            {
                "rank": r.rank,
                "ticker": r.ticker,
                "name": r.name,
                "sector": r.sector,
                "score": round(r.score, 2),
                "return_12_1m_pct": round(r.return_12_1m_pct, 2),
                "volatility_12m_pct": round(r.volatility_12m_pct, 2),
                "gross_margin_pct": round(r.gross_margin_pct, 2),
                "gp_to_assets_pct": round(r.gp_to_assets_pct, 2),
                "rank_3y_qm": r.rank_3y_qm,
                "return_3y_pct": round(r.return_3y_pct, 4) if r.return_3y_pct is not None else None,
                "return_3m_pct": round(r.return_3m_pct, 4) if r.return_3m_pct is not None else None,
            }
            for r in us_qm.top10
        ]
        us_rule = QUALITY_MOMENTUM_RULE
        us_elig_cnt = us_qm.eligible_1y_count
    else:
        us_top10_payload = [
            {
                "rank": r.rank,
                "ticker": r.ticker,
                "name": r.name,
                "sector": r.sector,
                "return_3y_pct": round(r.return_3y_pct, 4),
                "return_3m_pct": round(r.return_3m_pct, 4),
            }
            for r in latest_ranking_result.top10
        ]
        us_rule = LEGACY_MOMENTUM_RULE
        us_elig_cnt = latest_pt.eligible_count

    summary_payload: dict[str, Any] = {
        "latest_window": latest_pt.window_month,
        "latest_signal_month": latest_pt.signal_month,
        "ranking_rule": us_rule,
        "fundamentals_month": us_fund_month if us_qm is not None else None,
        "retention_pct": us_qm.retention_pct if us_qm is not None else None,
        "retention_cutoff_1y": us_qm.retention_cutoff_1y if us_qm is not None else None,
        "retention_cutoff_3y": us_qm.retention_cutoff_3y if us_qm is not None else None,
        "backtest_start_window": std_res.points[0].window_month,
        "windows_count": len(std_res.points),
        "months_invested": std_metrics.months_invested,
        "monthly_contribution_gbp": contribution,
        "total_contributed_gbp": round(std_metrics.total_contributed, 2),
        "fee_pct": fee_pct,
        "constituents_count": active_constituents_count,
        "historical_constituent_intervals": len(dataset.constituents),
        "priced_tickers_count": len(dataset.prices),
        "latest_eligible_count": us_elig_cnt,
        "top3_picks": us_top10_payload[:3],
        "top10": us_top10_payload,
        "variants": variant_summary_json,
        "subperiods": [
            {
                "label": sp.period_label,
                "start_month": sp.start_month,
                "end_month": sp.end_month,
                "top1_xirr_pct": (
                    round(sp.top1_xirr_pct, 2) if sp.top1_xirr_pct is not None else None
                ),
                "top3_xirr_pct": (
                    round(sp.top3_xirr_pct, 2) if sp.top3_xirr_pct is not None else None
                ),
                "top5_xirr_pct": (
                    round(sp.top5_xirr_pct, 2) if sp.top5_xirr_pct is not None else None
                ),
                "top10_xirr_pct": (
                    round(sp.top10_xirr_pct, 2) if sp.top10_xirr_pct is not None else None
                ),
                "benchmark_xirr_pct": (
                    round(sp.benchmark_xirr_pct, 2) if sp.benchmark_xirr_pct is not None else None
                ),
            }
            for sp in subperiods
        ],
        "survivorship_warning": dataset.survivorship_warning,
        "rule6_signals": [r for r in rule6_recs if r["action"] != Rule6ActionType.HOLD.value],
    }

    if picks_updated_on is not None:
        summary_payload["picks_updated_on"] = picks_updated_on.isoformat()
    elif summary_json_path.exists():
        # An offline rebuild keeps the recorded date for the same picks window.
        try:
            previous = json.loads(summary_json_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            previous = None
        if (
            isinstance(previous, dict)
            and previous.get("latest_window") == latest_pt.window_month
            and previous.get("picks_updated_on")
        ):
            summary_payload["picks_updated_on"] = previous["picks_updated_on"]

    chart_path = root_dir / "assets" / "performance.png"
    generate_performance_chart(perf_rows, summary_payload, chart_path)

    us_alloc_payload = build_variants_allocation_payload(variants)
    (data_dir / "allocation_summary.json").write_text(
        json.dumps(us_alloc_payload, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    us_alloc_std = us_alloc_payload["Standard (Top 3)"]
    generate_allocation_chart(
        us_alloc_std,
        root_dir / "assets" / "allocation_sp500.png",
        title="How a 20-year US momentum portfolio concentrates into mega-winners",
        subtitle=(
            f"Monthly % weights across held S&P 500 equities (Top 3 Standard · "
            f"{std_res.points[0].window_month} to {latest_pt.window_month}, GBP)"
        ),
        footer_note=(
            "Source: fja05680 S&P 500 membership, weib08 & Yahoo Finance (reinvested dividends). "
            "Weights marked after each month's buys."
        ),
    )

    us_funding = build_funding_schedule_comparison(
        dataset,
        base_cfg,
        lump_sum=10_000.0,
        monthly_dca=100.0,
        top_n=3,
    )
    generate_funding_comparison_chart(
        us_funding,
        root_dir / "assets" / "funding_comparison_sp500.png",
        title="Starting with a $10k lump sum concentrates US holdings far more than $100/mo DCA",
        subtitle=(
            f"Portfolio weight % across S&P 500 Top 3 strategies ({std_res.points[0].window_month} "
            f"to {latest_pt.window_month}, USD)"
        ),
        currency_symbol="$",
        footer_note=(
            "Source: fja05680 S&P 500 membership, weib08 & Yahoo Finance (reinvested dividends, "
            "0.15% FX fee). Pure DCA ($100/mo) and £500/mo share identical % weights."
        ),
    )
    funding_comparison_payload: dict[str, Any] = {"sp500": us_funding}

    global_summary_dict: dict[str, Any] | None = None
    global_alloc_dict: dict[str, Any] | None = None
    g_res: Any = None
    global_const = data_dir / "global" / "constituents.csv"
    global_prices = data_dir / "global" / "monthly_prices.csv"
    has_comparison_chart = False
    has_benchmark_relative_chart = False
    ftse_history: list[tuple[str, str, list[RankedSecurity]]] | None = None
    acwi_uk_history: list[tuple[str, str, list[RankedSecurity]]] | None = None

    if global_const.exists() and global_prices.exists():
        from monthly_momentum.markets import build_global_reports

        g_res = build_global_reports(root_dir=root_dir, contribution=contribution)
        global_summary_dict = json.loads(g_res.summary_json_path.read_text(encoding="utf-8"))

        global_dir = data_dir / "global"
        market_sources = (
            ("US S&P 500 (Top 3)", performance_csv_path, "S&P 500 TR (^SP500TR)"),
            (
                "All World — UK-Accessible ACWI (Top 3)",
                global_dir / "performance_acwi_uk_accessible.csv",
                "MSCI ACWI ETF (ACWI)",
            ),
            (
                "All World — Full ACWI (Top 3)",
                global_dir / "performance_acwi.csv",
                "MSCI ACWI ETF (ACWI)",
            ),
            (
                "UK FTSE 100 (Top 3)",
                global_dir / "performance_ftse100.csv",
                "FTSE 100 TR (ISF.L)",
            ),
        )
        strategy_series: dict[str, list[tuple[date, float]]] = {}
        benchmarks_by_market: dict[str, list[tuple[date, float]]] = {}
        bench_series: dict[str, list[tuple[date, float]]] = {}
        for market, path, benchmark in market_sources:
            if points := _load_nav_series_from_perf_csv(path):
                strategy_series[market] = points
            if points := _load_nav_series_from_perf_csv(path, "benchmark_nav"):
                benchmarks_by_market[market] = points
                bench_series[benchmark] = points

        if len(strategy_series) >= 2:
            generate_markets_comparison_chart(
                strategy_series,
                bench_series,
                root_dir / "assets" / "performance_markets_comparison.png",
            )
            has_comparison_chart = True

        relative_series = benchmark_relative_series(strategy_series, benchmarks_by_market)
        if len(relative_series) >= 2:
            generate_benchmark_relative_chart(relative_series, root_dir / BENCHMARK_RELATIVE_CHART)
            has_benchmark_relative_chart = True

        ftse_history = _group_history_by_window(global_dir / "rankings" / "history_ftse100.csv")
        acwi_uk_history = _group_history_by_window(
            global_dir / "rankings" / "history_acwi_uk_accessible.csv"
        )
        global_alloc_path = global_dir / "allocation_summary.json"
        if global_alloc_path.exists():
            global_alloc_dict = json.loads(global_alloc_path.read_text(encoding="utf-8"))
        global_funding_path = global_dir / "funding_comparison.json"
        if global_funding_path.exists():
            global_funding_data = json.loads(global_funding_path.read_text(encoding="utf-8"))
            for key in ("acwi_uk_accessible", "acwi_all", "ftse100"):
                if key in global_funding_data:
                    funding_comparison_payload[key] = global_funding_data[key]

    (data_dir / "funding_comparison.json").write_text(
        json.dumps(funding_comparison_payload, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )

    scale_to_100 = (100.0 / contribution) if contribution > 0.0 else 1.0
    us_full_points: list[dict[str, Any]] = [
        {
            "d": pt.dt,
            "window_month": pt.window_month,
            "cash": pt.contributed_cum * scale_to_100,
            "strategy": pt.portfolio_value * scale_to_100,
            "sp500": (
                pt.benchmark_value * scale_to_100 if pt.benchmark_value is not None else None
            ),
        }
        for pt in std_res.points
    ]

    common_9y_chart: dict[str, Any] | None = None
    common_9y_stats: dict[str, Any] | None = None
    if global_summary_dict and global_summary_dict.get("acwi_uk_accessible") and g_res is not None:
        acwi_uk_std = g_res.global_variants.get("Standard (Top 3)")
        if acwi_uk_std and acwi_uk_std.points:
            uk_pts = acwi_uk_std.points
            acwi_start_win = uk_pts[0].window_month
            acwi_end_win = uk_pts[-1].window_month
            uk_dates = [pt.dt for pt in uk_pts]
            uk_vals = [pt.portfolio_value * scale_to_100 for pt in uk_pts]
            uk_cash = [pt.contributed_cum * scale_to_100 for pt in uk_pts]
            uk_xirr = acwi_uk_std.metrics.xirr_pct

            common_9y_chart = {
                "start_window": acwi_start_win,
                "end_window": acwi_end_win,
                "acwi_uk": {
                    "dates": uk_dates,
                    "values": uk_vals,
                    "cash": uk_cash,
                    "xirr_pct": uk_xirr,
                },
            }
            common_9y_stats = {
                "start_window": acwi_start_win,
                "end_window": acwi_end_win,
                "acwi_uk": {
                    "ending_value": uk_vals[-1],
                    "xirr_pct": uk_xirr or 0.0,
                },
            }

            acwi_bench_pts = [
                (pt.dt, pt.benchmark_value * scale_to_100)
                for pt in uk_pts
                if pt.benchmark_value is not None
            ]
            if acwi_bench_pts:
                ab_xirr = acwi_uk_std.metrics.benchmark_xirr_pct
                common_9y_chart["acwi_bench"] = {
                    "dates": [d for d, _ in acwi_bench_pts],
                    "values": [v for _, v in acwi_bench_pts],
                    "xirr_pct": ab_xirr,
                }
                common_9y_stats["acwi_bench"] = {
                    "ending_value": acwi_bench_pts[-1][1],
                    "xirr_pct": ab_xirr or 0.0,
                }

            try:
                us_common_res = run_backtest(
                    dataset,
                    BacktestConfig(
                        start_month=acwi_start_win,
                        end_month=acwi_end_win,
                        monthly_contribution=100.0,
                        top_n=3,
                        rule6_enabled=False,
                        fee_pct=fee_pct,
                        sell_fee_pct=fee_pct,
                        benchmark_fee_pct=0.0,
                        signal_mode="next_month",
                    ),
                )
            except ValueError:
                us_common_res = None

            if us_common_res is not None and us_common_res.points:
                u9_pts = us_common_res.points
                u9_xirr = us_common_res.metrics.xirr_pct
                common_9y_chart["us_top3"] = {
                    "dates": [pt.dt for pt in u9_pts],
                    "values": [pt.portfolio_value for pt in u9_pts],
                    "xirr_pct": u9_xirr,
                }
                common_9y_stats["us_top3"] = {
                    "ending_value": u9_pts[-1].portfolio_value,
                    "xirr_pct": u9_xirr or 0.0,
                }
                sp9_pts = [
                    (pt.dt, pt.benchmark_value) for pt in u9_pts if pt.benchmark_value is not None
                ]
                if sp9_pts:
                    sp9_xirr = us_common_res.metrics.benchmark_xirr_pct
                    common_9y_chart["sp500"] = {
                        "dates": [d for d, _ in sp9_pts],
                        "values": [v for _, v in sp9_pts],
                        "xirr_pct": sp9_xirr,
                    }
                    common_9y_stats["sp500"] = {
                        "ending_value": sp9_pts[-1][1],
                        "xirr_pct": sp9_xirr or 0.0,
                    }

    generate_hero_vs_sp500_chart(
        us_full_points,
        root_dir / "assets" / "hero_vs_sp500.png",
        us_full_xirr_pct=std_metrics.xirr_pct,
        sp500_full_xirr_pct=std_metrics.benchmark_xirr_pct,
        common_9y=common_9y_chart,
        monthly_amount=100.0,
        currency_symbol="$",
    )
    new_rule_csv = root_dir / NEW_RULE_DATA
    if new_rule_csv.exists():
        generate_new_rule_chart(_load_new_rule_panels(new_rule_csv), root_dir / NEW_RULE_CHART)
    holdings_json = root_dir / STRATEGY_HOLDINGS_DATA
    if holdings_json.exists():
        study = json.loads(holdings_json.read_text(encoding="utf-8"))
        generate_strategy_holdings_chart(
            [_study_month(m) for m in study["months"]],
            study["strategies"],
            root_dir / STRATEGY_HOLDINGS_CHART,
        )
    versions_csv = root_dir / RULE_VERSIONS_DATA
    hero_stats_payload: dict[str, Any] = {
        "versions_table": (
            versions_table(read_versions_csv(versions_csv), read_published(new_rule_csv))
            if versions_csv.exists() and new_rule_csv.exists()
            else None
        ),
        "has_strategy_holdings_chart": holdings_json.exists(),
        "common_9y": common_9y_stats,
        "has_new_rule_chart": new_rule_csv.exists(),
    }

    contribution_panels = [
        _stock_value_panel(
            std_res,
            label=(
                f"US S&P 500, {std_res.points[0].window_month[:4]}–"
                f"{std_res.points[-1].window_month[:4]}"
            ),
            scale=scale_to_100,
        )
    ]
    uk_res = g_res.global_variants.get("Standard (Top 3)") if g_res is not None else None
    if uk_res is not None and uk_res.points:
        contribution_panels.append(
            _stock_value_panel(
                uk_res,
                label=(
                    f"All World — UK-accessible, {uk_res.points[0].window_month[:4]}–"
                    f"{uk_res.points[-1].window_month[:4]}"
                ),
                scale=scale_to_100,
            )
        )
    generate_stock_contribution_chart(
        contribution_panels,
        root_dir / "assets" / "stock_contribution.png",
        title="A handful of shares made most of the money",
        subtitle=(
            "Value of each holding in the $100/month Top 3 backtests, largest six named · "
            "labels show cash paid in → final value · grey = every other holding · "
            "dotted = total cash put in"
        ),
        footer_note=(
            "Source: survivorship-aware S&P 500 membership, iShares ACWI & Yahoo Finance; "
            "dividends reinvested. Backtest, not a live record. Not financial advice."
        ),
    )

    readme_path = root_dir / "README.md"
    readme_block = _render_readme_block(
        summary=summary_payload,
        global_summary=global_summary_dict,
        hero_stats=hero_stats_payload,
        has_live_chart=(root_dir / "assets" / "live_tracker.png").exists(),
    )
    _update_readme_file(readme_path, readme_block)
    report_md_path = root_dir / "docs" / "report.md"
    report_md_path.parent.mkdir(parents=True, exist_ok=True)
    report_md_path.write_text(
        _render_full_report(
            summary=summary_payload,
            variants=variants,
            sensitivity=sensitivity,
            subperiods=subperiods,
            latest_ranking=latest_ranking_result.top10,
            history_by_window=history_by_window,
            holdings=model_holdings,
            rule6_recs=rule6_recs,
            global_summary=global_summary_dict,
            has_comparison_chart=has_comparison_chart,
            has_benchmark_relative_chart=has_benchmark_relative_chart,
            ftse_history=ftse_history,
            acwi_uk_history=acwi_uk_history,
            us_alloc_std=us_alloc_std,
            global_alloc=global_alloc_dict,
            funding_comparison=funding_comparison_payload,
            hero_stats=hero_stats_payload,
        ),
        encoding="utf-8",
    )
    summary_json_path.write_text(json.dumps(summary_payload, indent=2) + "\n", encoding="utf-8")

    if us_qm is not None:
        rep_top3 = [r.ticker for r in us_qm.top_picks]
        rep_top1 = us_qm.top_picks[0].ticker
        rep_top10 = [r.ticker for r in us_qm.top10]
    else:
        rep_top3 = [r.ticker for r in latest_ranking_result.top_picks]
        rep_top1 = (
            latest_ranking_result.top_picks[0].ticker if latest_ranking_result.top_picks else ""
        )
        rep_top10 = [r.ticker for r in latest_ranking_result.top10]

    return PublicReportSummary(
        latest_window=latest_pt.window_month,
        latest_signal_month=latest_pt.signal_month,
        top3_tickers=rep_top3,
        top1_ticker=rep_top1,
        top10_tickers=rep_top10,
        windows_count=len(std_res.points),
        latest_ranking_path=latest_ranking_path,
        history_ranking_path=history_ranking_path,
        model_holdings_path=model_holdings_path,
        performance_csv_path=performance_csv_path,
        summary_json_path=summary_json_path,
        chart_path=chart_path,
        readme_path=readme_path,
    )
