"""Typer CLI entry point for Monthly Momentum."""

from __future__ import annotations

import csv
import json
from dataclasses import asdict
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from monthly_momentum.acwi import NOT_ON_TRADING_212, refresh_acwi_market
from monthly_momentum.backtest.crsp_study import (
    build_panel,
    compare_with_published,
    read_published,
    run_versions,
    versions_table,
    write_versions_csv,
)
from monthly_momentum.backtest.data import load_backtest_dataset
from monthly_momentum.backtest.engine import BacktestConfig, compare_variants, run_backtest
from monthly_momentum.fundamentals import refresh_fundamentals_snapshots
from monthly_momentum.holdings import (
    HOLDINGS_COLUMNS,
    apply_monthly_run_to_holdings,
    evaluate_rule6,
    merge_holdings,
    read_holdings_csv,
    read_pie_csv,
    record_manual_exit,
    record_takeover,
    write_holdings_csv,
)
from monthly_momentum.live import (
    fetch_live_metrics,
    fetch_sp500_constituents,
    load_constituents_csv,
    write_raw_metrics_csv,
)
from monthly_momentum.markets import refresh_global_markets
from monthly_momentum.models import (
    ACTIVE_STATUSES,
    Holding,
    HoldingStatus,
    RankingResult,
    Rule6ActionType,
    Rule6Recommendation,
    StrategyVariant,
)
from monthly_momentum.normalize import (
    add_months,
    months_between,
    normalize_month,
    normalize_ticker,
)
from monthly_momentum.parsers import ColumnOverrides, load_screener_csv
from monthly_momentum.planner import (
    apply_plan_to_holdings,
    build_monthly_plan,
    plan_holding_sales,
)
from monthly_momentum.quality_momentum import read_pre_ranked_qm_csv
from monthly_momentum.ranking import rank_securities, read_ranking_csv, write_ranking_csv
from monthly_momentum.refresh import run_public_refresh
from monthly_momentum.report import NEW_RULE_DATA, RULE_VERSIONS_DATA, rebuild_public_reports
from monthly_momentum.sell_check import (
    HoldingCheck,
    Sale,
    SellCheck,
    Verdict,
    read_sell_check_csv,
)
from monthly_momentum.tracker import (
    LIVE_DIR,
    LIVE_SELL_CHECK,
    TRACKER_JSON,
    load_tracker,
    run_live_tracker,
)
from monthly_momentum.us20 import build_us20_dataset

app = typer.Typer(
    name="monthly-momentum",
    help="Monthly index-constituent momentum strategy CLI, tracker, and backtester.",
    no_args_is_help=True,
)
holdings_app = typer.Typer(
    name="holdings",
    help="Manage portfolio holdings and check what to sell.",
    no_args_is_help=True,
)
app.add_typer(holdings_app, name="holdings")

console = Console()


class Universe(StrEnum):
    """The published lists ``run --use-public`` can plan from."""

    UK_ISA = "uk-isa"
    US = "us"
    FTSE100 = "ftse100"
    WORLD = "world"


# Label, this month's picks, and the full ranks the sell check needs.
_RANKINGS = Path("data") / "global" / "rankings"
UNIVERSE_FILES: dict[Universe, tuple[str, Path, Path]] = {
    Universe.UK_ISA: (
        "All World (UK-accessible)",
        _RANKINGS / "latest_acwi_uk_accessible.csv",
        LIVE_SELL_CHECK,
    ),
    Universe.US: (
        "S&P 500",
        Path("data/rankings/latest.csv"),
        Path("data/rankings/sell_check.csv"),
    ),
    Universe.FTSE100: (
        "FTSE 100",
        _RANKINGS / "latest_ftse100.csv",
        _RANKINGS / "sell_check_ftse100.csv",
    ),
    Universe.WORLD: (
        "All World (full)",
        _RANKINGS / "latest_acwi_all.csv",
        _RANKINGS / "sell_check_acwi_all.csv",
    ),
}


def _current_month() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def _current_date() -> str:
    return datetime.now(UTC).date().isoformat()


def _resolve_top_n(variant: StrategyVariant, top_n: int | None) -> int:
    if top_n is not None:
        if top_n < 1:
            raise typer.BadParameter("--top-n must be >= 1.")
        return top_n
    return variant.top_n


def _print_ranking_table(
    result: RankingResult, limit: int = 10, eligible: int | None = None
) -> None:
    if result.ranked and result.ranked[0].score is not None:
        table = Table(
            title=(
                f"{result.index} Quality + 1Y Smooth Momentum ({result.month}) · "
                f"source={result.source}"
            )
        )
        table.add_column("Rank", justify="right", style="cyan")
        table.add_column("Ticker", style="bold")
        table.add_column("Company")
        table.add_column("Score", justify="right")
        table.add_column("12-1m Ret", justify="right")
        table.add_column("12m Vol", justify="right")
        table.add_column("Gross Margin", justify="right")
        table.add_column("GP/Assets", justify="right")
        table.add_column("3Y Q+M Rank", justify="right")
        table.add_column("Buy?", justify="center")

        for item in result.ranked[:limit]:
            buy_badge = "[green]YES[/green]" if item.selected_for_buy else "—"
            score_s = f"{item.score:.1f}" if item.score is not None else "—"
            r1y_s = f"{item.return_12_1m_pct:+.1f}%" if item.return_12_1m_pct is not None else "—"
            vol_s = (
                f"{item.volatility_12m_pct:.1f}%" if item.volatility_12m_pct is not None else "—"
            )
            gm_s = f"{item.gross_margin_pct:.1f}%" if item.gross_margin_pct is not None else "—"
            gpa_s = f"{item.gp_to_assets_pct:.1f}%" if item.gp_to_assets_pct is not None else "—"
            rk3_s = f"#{item.rank_3y_qm}" if item.rank_3y_qm is not None else "—"
            table.add_row(
                f"#{item.rank}",
                item.ticker,
                item.name,
                score_s,
                r1y_s,
                vol_s,
                gm_s,
                gpa_s,
                rk3_s,
                buy_badge,
            )
        console.print(table)
        console.print(f"Eligible: [bold]{eligible or len(result.ranked)}[/bold]")
        return

    table = Table(
        title=(
            f"{result.index} Momentum Ranking ({result.month}) · "
            f"source={result.source} ({result.return_type})"
        )
    )
    table.add_column("Rank", justify="right", style="cyan")
    table.add_column("Ticker", style="bold")
    table.add_column("Company")
    table.add_column("3Y Return", justify="right")
    table.add_column("3M Return", justify="right")
    table.add_column("Buy?", justify="center")

    for item in result.ranked[:limit]:
        buy_badge = "[green]YES[/green]" if item.selected_for_buy else "—"
        table.add_row(
            f"#{item.rank}",
            item.ticker,
            item.name,
            f"{item.return_3y_pct:+.2f}%",
            f"{item.return_3m_pct:+.2f}%",
            buy_badge,
        )
    console.print(table)
    console.print(
        f"Eligible: [bold]{len(result.ranked)}[/bold] | "
        f"Excluded: [bold]{len(result.excluded)}[/bold]"
    )


def _load_sell_check(universe: Universe, month: str) -> SellCheck:
    """Load a list's sell check, refusing one from another month."""
    label, _, path = UNIVERSE_FILES[universe]
    check = read_sell_check_csv(path)
    if check is None:
        raise typer.BadParameter(f"{path} is missing. Run `monthly-momentum report` to build it.")
    if check.month != month:
        raise typer.BadParameter(
            f"The saved {label} data is for {check.month}, not {month}. Run `git pull` to get this "
            f"month's (it updates on the 1st), or pass --month {check.month}."
        )
    return check


def _load_holdings(
    holdings_path: Path, pies: list[Path] | None, check: SellCheck | None
) -> tuple[list[Holding], str]:
    """Load your holdings, and the date of your first buy ("" if nothing says).

    Pie exports have no dates, so those come from the live portfolio's record.
    """
    holdings = (
        merge_holdings([h for path in pies for h in read_pie_csv(path)])
        if pies
        else read_holdings_csv(holdings_path)
    )
    first = min((h.first_bought_date for h in holdings if h.first_bought_date), default="")
    tracker_path = LIVE_DIR / TRACKER_JSON
    if not first and tracker_path.exists():
        tracker = load_tracker(tracker_path)
        first = tracker.inception.isoformat()
        if check is not None:
            # It may have made this month's sales already, so look at what it held before them.
            bought = tracker.first_bought(before=check.month)
            for h in holdings:
                listed = check.find(h.ticker, h.name)
                h.first_bought_date = bought.get(listed.ticker if listed else h.ticker, "")
    return holdings, first


def _months_invested(first_buy: str, month: str) -> int | None:
    return months_between(normalize_month(first_buy), month) if first_buy else None


def _sell_check_rows(
    holdings: list[Holding], checks: list[HoldingCheck], sold: list[Sale]
) -> list[dict[str, object]]:
    values = {h.ticker: h.value for h in holdings}
    sales = {s.ticker: s for s in sold}
    rows: list[dict[str, object]] = []
    for c in checks:
        sale = sales.get(c.ticker)
        rows.append(
            {
                "ticker": c.ticker,
                "name": c.name,
                "value": values[c.ticker],
                "rank_1y": c.rank_1y,
                "rank_3y": c.rank_3y,
                "verdict": c.verdict.value,
                "sell_fraction": sale.fraction if sale else 0.0,
                "reason": sale.reason if sale else c.reason,
            }
        )
    return rows


def _print_sell_check(
    holdings: list[Holding], checks: list[HoldingCheck], sold: list[Sale], check: SellCheck
) -> None:
    table = Table(
        title=(
            f"Sell check ({check.month}) · keep while in the top {check.cutoff_1y} (1-year) "
            f"or top {check.cutoff_3y} (3-year)"
        )
    )
    table.add_column("Ticker", style="bold")
    table.add_column("Company")
    table.add_column("Value", justify="right")
    table.add_column("1-year", justify="right")
    table.add_column("3-year", justify="right")
    table.add_column("Action")
    table.add_column("Why")
    sales = {s.ticker: s for s in sold}
    values = {h.ticker: h.value for h in holdings}
    for c in checks:
        value = values[c.ticker]
        if sale := sales.get(c.ticker):
            part = "all" if sale.fraction >= 1.0 else f"{sale.fraction:.0%}"
            action, reason = f"[red]SELL {part}[/red]", sale.reason
        elif c.verdict is Verdict.REVIEW:
            action, reason = "[yellow]LOOK[/yellow]", c.reason
        elif c.verdict is Verdict.HOLD:
            action, reason = "[yellow]Hold[/yellow]", c.reason
        else:
            action, reason = "Keep", c.reason
        table.add_row(
            c.ticker,
            c.name,
            f"{value:,.2f}" if value is not None else "—",
            f"#{c.rank_1y}" if c.rank_1y else "—",
            f"#{c.rank_3y}" if c.rank_3y else "—",
            action,
            reason,
        )
    console.print(table)


def _print_rule6_actions(recommendations: list[Rule6Recommendation]) -> None:
    """Show what the old rule's staged exits call for."""
    actionable = [r for r in recommendations if r.action != Rule6ActionType.HOLD]
    if not actionable:
        console.print("[dim]Rule 6 check: no exits triggered.[/dim]")
        return
    table = Table(title="Rule 6 Exit / Reset Recommendations")
    table.add_column("Ticker", style="bold")
    table.add_column("Months Out", justify="right")
    table.add_column("Action")
    table.add_column("Detail")
    for r in actionable:
        table.add_row(r.holding.ticker, str(r.months_out_of_top10), r.action.value, r.message)
    console.print(table)


@app.command()
def init(
    holdings_path: Annotated[
        Path,
        typer.Option("--holdings", help="Path to initialize personal holdings CSV."),
    ] = Path("data/private/holdings.csv"),
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite existing holdings file.")
    ] = False,
) -> None:
    """Initialize local gitignored personal folders and empty holdings CSV."""
    Path("data/private").mkdir(parents=True, exist_ok=True)
    Path("data/raw").mkdir(parents=True, exist_ok=True)
    if holdings_path.exists() and not force:
        console.print(f"[yellow]Already exists:[/yellow] {holdings_path}")
        return
    holdings_path.parent.mkdir(parents=True, exist_ok=True)
    with holdings_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=HOLDINGS_COLUMNS)
        writer.writeheader()
    console.print(f"[green]Initialized holdings sheet:[/green] {holdings_path}")


@app.command("build-us20")
def build_us20(
    root: Annotated[Path, typer.Option("--root", help="Repository root directory.")] = Path("."),
    cache_dir: Annotated[
        Path | None, typer.Option("--cache-dir", help="Local gitignored HF parquet cache.")
    ] = None,
    as_of: Annotated[
        str | None, typer.Option("--as-of", help="Override as-of date (YYYY-MM-DD).")
    ] = None,
    contribution: Annotated[
        float, typer.Option("--contribution", help="Monthly DCA amount for performance stats.")
    ] = 500.0,
    fee_pct: Annotated[
        float, typer.Option("--fee-pct", help="Transaction fee % (Rule 8 default 0.15%).")
    ] = 0.15,
    batch_size: Annotated[int, typer.Option("--batch-size")] = 100,
) -> None:
    """Build 20-year survivorship-aware US S&P 500 dataset (fja05680 + weib08 + Yahoo)."""
    as_of_dt = date.fromisoformat(as_of) if as_of else None
    result = build_us20_dataset(
        root_dir=root,
        cache_dir=cache_dir,
        as_of=as_of_dt,
        contribution=contribution,
        fee_pct=fee_pct,
        batch_size=batch_size,
    )
    console.print(
        f"[green]Built 20y US dataset:[/green] {result.history_rows_count} membership intervals, "
        f"{result.hf_tickers_matched} HF tickers, {result.yahoo_tickers_matched} Yahoo tickers, "
        f"{result.price_rows_count} monthly price rows."
    )
    console.print(
        f"Windows [bold]{result.report.windows_count}[/bold] up to "
        f"[bold]{result.report.latest_window}[/bold]: "
        f"Top 3 = [bold cyan]{', '.join(result.report.top3_tickers)}[/bold cyan]"
    )


@app.command("acwi-refresh")
def acwi_refresh(
    root: Annotated[Path, typer.Option("--root", help="Repository root directory.")] = Path("."),
    years: Annotated[int, typer.Option("--years", help="Years of monthly data to fetch.")] = 12,
    as_of: Annotated[
        str | None, typer.Option("--as-of", help="Override as-of date (YYYY-MM-DD).")
    ] = None,
    contribution: Annotated[
        float, typer.Option("--contribution", help="Monthly DCA amount for reports.")
    ] = 500.0,
    workers: Annotated[int, typer.Option("--workers", help="Concurrent Yahoo fetch threads.")] = 6,
) -> None:
    """Fetch iShares MSCI ACWI All-World holdings, prices, FX rates, and rebuild charts."""
    as_of_dt = date.fromisoformat(as_of) if as_of else None
    res = refresh_acwi_market(
        root_dir=root,
        years=years,
        as_of=as_of_dt,
        max_workers=workers,
    )
    console.print(
        f"[green]Refreshed iShares MSCI ACWI ({res.as_of_label or 'latest'}):[/green] "
        f"{res.mapped_constituents}/{res.total_csv_equities} mapped equities "
        f"({res.priced_tickers} priced, {res.uk_accessible_count} UK-ISA accessible), "
        f"{res.price_rows_count} ACWI price rows, {res.fx_rows_count} FX rows."
    )
    if (root / "data" / "monthly_prices.csv").exists():
        summary = rebuild_public_reports(
            root_dir=root, contribution=contribution, picks_updated_on=datetime.now(UTC).date()
        )
        console.print(f"Updated {summary.readme_path}, charts, and data/global/summary.json.")


@app.command("global-refresh")
def global_refresh(
    root: Annotated[Path, typer.Option("--root", help="Repository root directory.")] = Path("."),
    years: Annotated[int, typer.Option("--years", help="Years of monthly data to fetch.")] = 12,
    as_of: Annotated[
        str | None, typer.Option("--as-of", help="Override as-of date (YYYY-MM-DD).")
    ] = None,
    contribution: Annotated[
        float, typer.Option("--contribution", help="Monthly DCA amount for reports.")
    ] = 500.0,
    batch_size: Annotated[int, typer.Option("--batch-size")] = 80,
) -> None:
    """Fetch FTSE 100, S&P/TSX 60, EURO STOXX 50, MSCI ACWI, and FX rates, then rebuild reports."""
    as_of_dt = date.fromisoformat(as_of) if as_of else None
    res = refresh_global_markets(
        root_dir=root,
        years=years,
        as_of=as_of_dt,
        batch_size=batch_size,
    )
    console.print(
        f"[green]Refreshed international pools:[/green] {res.constituents_count} constituents, "
        f"{res.price_rows_count} price rows, {res.fx_rows_count} FX rows."
    )
    if (root / "data" / "monthly_prices.csv").exists():
        summary = rebuild_public_reports(
            root_dir=root, contribution=contribution, picks_updated_on=datetime.now(UTC).date()
        )
        console.print(f"Updated {summary.readme_path}, charts, and data/global/summary.json.")


@app.command()
def refresh(
    root: Annotated[Path, typer.Option("--root", help="Repository root directory.")] = Path("."),
    years: Annotated[
        int | None,
        typer.Option("--years", help="Years of monthly prices to fetch (auto: 4 if 20y exists)."),
    ] = None,
    as_of: Annotated[
        str | None, typer.Option("--as-of", help="Override as-of date (YYYY-MM-DD).")
    ] = None,
    include_mtd: Annotated[
        bool, typer.Option("--include-mtd", help="Include current in-progress calendar month.")
    ] = False,
    with_global: Annotated[
        bool | None,
        typer.Option(
            "--with-global/--no-with-global",
            help="Also refresh FTSE 100, TSX 60, EURO STOXX 50, and FX rates.",
        ),
    ] = None,
    contribution: Annotated[
        float, typer.Option("--contribution", help="Monthly DCA amount for performance stats.")
    ] = 500.0,
    fee_pct: Annotated[
        float, typer.Option("--fee-pct", help="Transaction fee % (Rule 8 default 0.15%).")
    ] = 0.15,
    batch_size: Annotated[
        int, typer.Option("--batch-size", help="Yahoo Finance ticker download batch size.")
    ] = 100,
) -> None:
    """Fetch public S&P 500 (and optional global) data and regenerate committed reports."""
    as_of_dt = date.fromisoformat(as_of) if as_of else None
    result = run_public_refresh(
        root_dir=root,
        years=years,
        as_of=as_of_dt,
        include_mtd=include_mtd,
        contribution=contribution,
        fee_pct=fee_pct,
        batch_size=batch_size,
        with_global=with_global,
    )
    console.print(
        f"[green]Refreshed public dataset:[/green] {result.constituents_count} constituents, "
        f"{result.price_rows_count} monthly price rows."
    )
    console.print(
        f"Latest window [bold]{result.report.latest_window}[/bold] "
        f"(signal {result.report.latest_signal_month}): "
        f"Top 3 = [bold cyan]{', '.join(result.report.top3_tickers)}[/bold cyan]"
    )
    console.print(f"Chart written to [bold]{result.report.chart_path}[/bold]")


@app.command()
def fundamentals(
    root: Annotated[Path, typer.Option("--root", help="Repository root directory.")] = Path("."),
    snapshot_month: Annotated[
        str | None,
        typer.Option("--snapshot-month", help="Snapshot month (YYYY-MM). Defaults to latest."),
    ] = None,
    as_of: Annotated[
        str | None, typer.Option("--as-of", help="Override fetch date (YYYY-MM-DD).")
    ] = None,
    with_global: Annotated[
        bool | None,
        typer.Option(
            "--with-global/--no-with-global",
            help="Also capture ACWI and international index constituent fundamentals.",
        ),
    ] = None,
    max_workers: Annotated[
        int,
        typer.Option("--max-workers", help="Concurrent Yahoo Finance worker threads."),
    ] = 6,
    min_us_coverage: Annotated[
        float,
        typer.Option(
            "--min-us-coverage",
            help="Minimum US S&P 500 capture % required before writing snapshots.",
        ),
    ] = 50.0,
) -> None:
    """Capture monthly point-in-time US and global accounting fundamentals snapshots."""
    as_of_dt = date.fromisoformat(as_of) if as_of else None
    result = refresh_fundamentals_snapshots(
        root_dir=root,
        snapshot_month=snapshot_month,
        as_of=as_of_dt,
        with_global=with_global,
        max_workers=max_workers,
        min_us_coverage_pct=min_us_coverage,
    )
    console.print(
        f"[green]Captured fundamentals ({result.snapshot_month}, "
        f"fetched {result.fetched_on}):[/green] "
        f"US {result.us_captured}/{result.us_requested} -> {result.us_path}"
    )
    console.print(
        f"[green]Annual accounts used for ranking:[/green] "
        f"US {result.us_annual}/{result.us_requested} -> {result.annual_path}"
    )
    if result.global_path is not None:
        console.print(
            f"[green]Global fundamentals:[/green] "
            f"{result.global_captured}/{result.global_requested} -> {result.global_path}"
        )


@app.command()
def report(
    root: Annotated[Path, typer.Option("--root", help="Repository root directory.")] = Path("."),
    contribution: Annotated[
        float, typer.Option("--contribution", help="Monthly DCA amount for performance stats.")
    ] = 500.0,
    fee_pct: Annotated[
        float, typer.Option("--fee-pct", help="Transaction fee % (Rule 8 default 0.15%).")
    ] = 0.15,
    updated_on: Annotated[
        str | None, typer.Option("--updated-on", help="Override picks updated date (YYYY-MM-DD).")
    ] = None,
) -> None:
    """Rebuild committed rankings, model holdings, performance chart, and README offline."""
    updated_dt = date.fromisoformat(updated_on) if updated_on else None
    summary = rebuild_public_reports(
        root_dir=root,
        contribution=contribution,
        fee_pct=fee_pct,
        picks_updated_on=updated_dt,
    )
    console.print(
        f"[green]Rebuilt public reports offline[/green] for window "
        f"[bold]{summary.latest_window}[/bold] ({summary.windows_count} windows total)."
    )
    console.print(f"Top 3: [bold cyan]{', '.join(summary.top3_tickers)}[/bold cyan]")
    console.print(f"Updated {summary.chart_path} and {summary.readme_path}")


@app.command()
def track(
    root: Annotated[Path, typer.Option("--root", help="Repository root directory.")] = Path("."),
    as_of: Annotated[
        str | None, typer.Option("--as-of", help="Override today's date (YYYY-MM-DD).")
    ] = None,
) -> None:
    """Update the live forward-tracked portfolio (daily closes) and redraw its chart."""
    today = date.fromisoformat(as_of) if as_of else datetime.now(UTC).date()
    res = run_live_tracker(root, today=today)
    for sale in res.sold:
        part = "" if sale.fraction >= 1.0 else f" {sale.fraction:.0%} of"
        console.print(
            f"[green]Sold{part} {sale.ticker}[/green] for ${sale.proceeds:,.2f} "
            f"({sale.return_pct:+.1f}%): {sale.reason}."
        )
    if not res.had_sell_check:
        console.print(
            "[yellow]No sell check for this window, so nothing was sold on rank.[/yellow]"
        )
    if res.bought_window:
        console.print(f"[green]Bought window {res.bought_window}[/green] into the live tracker.")
    if res.missing:
        console.print(f"[yellow]No daily data for: {', '.join(res.missing)}[/yellow]")
    if res.series is None:
        console.print("[yellow]No settled buys yet; nothing to chart.[/yellow]")
        return
    latest = res.series.latest
    n = len(res.series.points)
    console.print(
        f"Live tracker at the {latest.date} close: portfolio ${latest.total:,.2f} vs "
        f"{res.tracker.benchmark_label} ${latest.benchmark:,.2f} on ${latest.cash:,.0f} in "
        f"({n} session{'s' if n != 1 else ''}). Chart: {res.chart_path}"
    )


@app.command()
def rank(
    csv_path: Annotated[Path, typer.Argument(help="Finviz, Market Chameleon, or canonical CSV.")],
    month: Annotated[str | None, typer.Option("--month", help="Target month (YYYY-MM).")] = None,
    source: Annotated[
        str, typer.Option("--source", help="auto, finviz, market_chameleon, or canonical.")
    ] = "auto",
    index: Annotated[str, typer.Option("--index", help="Index label.")] = "S&P 500",
    index_filter: Annotated[
        str | None, typer.Option("--index-filter", help="Filter rows matching this index column.")
    ] = None,
    variant: Annotated[
        StrategyVariant, typer.Option("--variant", help="aggressive | standard | cautious.")
    ] = StrategyVariant.STANDARD,
    top_n: Annotated[
        int | None, typer.Option("--top-n", help="Override number of stocks to select.")
    ] = None,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write ranking CSV snapshot.")
    ] = None,
    save_all: Annotated[
        bool, typer.Option("--save-all", help="Write all ranked rows instead of top 10.")
    ] = False,
    col_ticker: Annotated[str | None, typer.Option("--col-ticker")] = None,
    col_name: Annotated[str | None, typer.Option("--col-name")] = None,
    col_3y: Annotated[str | None, typer.Option("--col-3y")] = None,
    col_3m: Annotated[str | None, typer.Option("--col-3m")] = None,
    json_out: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
) -> None:
    """Rank an exported screener CSV using Rules 1-4."""
    eff_month = normalize_month(month or _current_month())
    eff_top_n = _resolve_top_n(variant, top_n)
    metrics = load_screener_csv(
        csv_path,
        source=source,
        default_index=index,
        index_filter=index_filter,
        col_overrides=ColumnOverrides(
            ticker=col_ticker,
            name=col_name,
            return_3y=col_3y,
            return_3m=col_3m,
        ),
    )
    result = rank_securities(metrics, month=eff_month, top_n=eff_top_n, index=index)
    if output is not None:
        write_ranking_csv(result, output, limit=None if save_all else max(10, eff_top_n))

    if json_out:
        typer.echo(
            json.dumps(
                {
                    "month": result.month,
                    "index": result.index,
                    "top_n": result.top_n,
                    "eligible_count": len(result.ranked),
                    "excluded_count": len(result.excluded),
                    "top_picks": [asdict(r) for r in result.top_picks],
                    "top10": [asdict(r) for r in result.top10],
                },
                indent=2,
            )
        )
        return

    _print_ranking_table(result, limit=max(10, eff_top_n))
    if output is not None:
        console.print(f"[green]Saved ranking CSV:[/green] {output}")


@app.command()
def fetch(
    as_of: Annotated[str | None, typer.Option("--as-of", help="As-of date (YYYY-MM-DD).")] = None,
    index: Annotated[str, typer.Option("--index", help="Index label.")] = "S&P 500",
    constituents_file: Annotated[
        Path | None, typer.Option("--constituents-file", help="Custom constituents CSV.")
    ] = None,
    raw_output: Annotated[
        Path | None, typer.Option("--raw-output", help="Save raw metrics CSV.")
    ] = None,
    rank_results: Annotated[
        bool, typer.Option("--rank/--no-rank", help="Rank immediately after fetch.")
    ] = True,
    month: Annotated[str | None, typer.Option("--month", help="Target month (YYYY-MM).")] = None,
    variant: Annotated[StrategyVariant, typer.Option("--variant")] = StrategyVariant.STANDARD,
    top_n: Annotated[int | None, typer.Option("--top-n")] = None,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write ranked snapshot CSV.")
    ] = None,
    batch_size: Annotated[int, typer.Option("--batch-size")] = 100,
    json_out: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Fetch live S&P 500 returns (Wikipedia + Yahoo Finance) and optionally rank."""
    as_of_dt = date.fromisoformat(as_of) if as_of else datetime.now(UTC).date()
    eff_month = normalize_month(month or as_of_dt.strftime("%Y-%m"))
    constituents = (
        load_constituents_csv(constituents_file, default_index=index)
        if constituents_file
        else fetch_sp500_constituents()
    )
    metrics = fetch_live_metrics(constituents, index=index, as_of=as_of_dt, batch_size=batch_size)
    if raw_output is not None:
        write_raw_metrics_csv(metrics, raw_output, month=eff_month)

    if not rank_results:
        if json_out:
            typer.echo(json.dumps([asdict(m) for m in metrics], indent=2))
        else:
            console.print(f"[green]Fetched {len(metrics)} metrics.[/green]")
        return

    eff_top_n = _resolve_top_n(variant, top_n)
    result = rank_securities(metrics, month=eff_month, top_n=eff_top_n, index=index)
    if output is not None:
        write_ranking_csv(result, output, limit=max(10, eff_top_n))

    if json_out:
        typer.echo(
            json.dumps(
                {
                    "month": result.month,
                    "top_picks": [asdict(r) for r in result.top_picks],
                    "top10": [asdict(r) for r in result.top10],
                },
                indent=2,
            )
        )
        return

    _print_ranking_table(result, limit=max(10, eff_top_n))


@app.command()
def run(
    input_csv: Annotated[
        Path | None, typer.Option("--input", "-i", help="Screener or ranking CSV.")
    ] = None,
    live: Annotated[
        bool, typer.Option("--live", help="Fetch live S&P 500 returns instead of CSV.")
    ] = False,
    use_public: Annotated[
        bool,
        typer.Option("--use-public", help="Use this repo's published list (see --universe)."),
    ] = False,
    universe: Annotated[
        Universe, typer.Option("--universe", help="Which published list --use-public plans from.")
    ] = Universe.UK_ISA,
    holdings_path: Annotated[
        Path, typer.Option("--holdings", help="Holdings tracking CSV.")
    ] = Path("data/private/holdings.csv"),
    pies: Annotated[
        list[Path] | None,
        typer.Option(
            "--pie", help="Trading 212 pie export to check instead of --holdings. Repeatable."
        ),
    ] = None,
    skip: Annotated[
        list[str] | None,
        typer.Option(
            "--skip", help="Another ticker your broker doesn't offer (Orion is known). Repeatable."
        ),
    ] = None,
    started: Annotated[
        str | None,
        typer.Option("--started", help="Month you first bought (YYYY-MM), for the 25% cap."),
    ] = None,
    month: Annotated[str | None, typer.Option("--month", help="Target YYYY-MM.")] = None,
    source: Annotated[str, typer.Option("--source")] = "auto",
    index: Annotated[str, typer.Option("--index")] = "S&P 500",
    variant: Annotated[StrategyVariant, typer.Option("--variant")] = StrategyVariant.STANDARD,
    top_n: Annotated[int | None, typer.Option("--top-n")] = None,
    contribution: Annotated[
        float, typer.Option("--contribution", help="New monthly investment amount.")
    ] = 500.0,
    sale_cash: Annotated[
        float,
        typer.Option("--sale-cash", "--rule6-cash", help="Cash from sales you've already made."),
    ] = 0.0,
    takeover_cash: Annotated[
        float, typer.Option("--takeover-cash", help="Cash proceeds from Rule 7 takeovers.")
    ] = 0.0,
    currency: Annotated[str, typer.Option("--currency")] = "GBP",
    market: Annotated[
        str, typer.Option("--market", help="us (0.15% FX), uk (0.5% stamp), or other.")
    ] = "us",
    fee_pct: Annotated[float | None, typer.Option("--fee-pct")] = None,
    rule6: Annotated[
        bool,
        typer.Option("--rule6/--no-rule6", help="Old rule only: evaluate the staged exits."),
    ] = True,
    apply_changes: Annotated[
        bool, typer.Option("--apply", help="Save this month's buys to --holdings.")
    ] = False,
    apply_sells: Annotated[
        bool,
        typer.Option("--apply-sells", "--apply-rule6", help="With --apply, also save the sales."),
    ] = False,
    ranking_output: Annotated[
        Path | None, typer.Option("--ranking-output", help="Optional ranking snapshot path.")
    ] = None,
    json_out: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Plan the month: what to sell, then what to buy with the deposit and sale money.

    Uses the current rule for this repo's lists, which only sells in January and July. A screener
    export without quality scores falls back to the old 3-year rule and its staged exits.
    """
    eff_top_n = _resolve_top_n(variant, top_n)
    eff_month = normalize_month(month or _current_month())
    if apply_changes and pies:
        raise typer.BadParameter("--apply saves to --holdings, so it can't be used with --pie.")
    sell_check: SellCheck | None = None

    if live:
        constituents = fetch_sp500_constituents()
        metrics = fetch_live_metrics(constituents, index=index)
        ranking = rank_securities(metrics, month=eff_month, top_n=eff_top_n, index=index)
    else:
        resolved_input = input_csv
        if resolved_input is None and use_public:
            label, resolved_input, _ = UNIVERSE_FILES[universe]
            sell_check = _load_sell_check(universe, eff_month)
            index = label
        if resolved_input is None:
            raise typer.BadParameter("Provide --input <csv>, --use-public, or --live.")
        pre_ranked = read_pre_ranked_qm_csv(resolved_input, top_n=eff_top_n, month=eff_month)
        if pre_ranked is not None:
            ranking = pre_ranked
            if sell_check is not None:
                ranking.index = index
        else:
            metrics = load_screener_csv(resolved_input, source=source, default_index=index)
            ranking = rank_securities(metrics, month=eff_month, top_n=eff_top_n, index=index)

    if ranking_output is not None:
        write_ranking_csv(ranking, ranking_output, limit=max(10, eff_top_n))

    holdings, first_buy = _load_holdings(holdings_path, pies, sell_check)
    plan = build_monthly_plan(
        ranking=ranking,
        holdings=holdings,
        contribution=contribution,
        rule6_cash=sale_cash,
        takeover_cash=takeover_cash,
        currency=currency,
        market=market,
        fee_pct=fee_pct,
        rule6_enabled=rule6,
        sell_check=sell_check,
        months_invested=_months_invested(started or first_buy, eff_month),
        skip={*(skip or ()), *NOT_ON_TRADING_212},
    )

    if apply_changes:
        if sell_check is not None:
            updated_holdings = apply_plan_to_holdings(
                holdings, plan, _current_date(), apply_sells=apply_sells
            )
        else:
            updated_holdings, _ = apply_monthly_run_to_holdings(
                holdings=holdings,
                ranking=ranking,
                run_month=eff_month,
                buy_date=_current_date(),
                apply_rule6_sells=apply_sells,
                rule6_enabled=rule6,
            )
        write_holdings_csv(updated_holdings, holdings_path)

    if json_out:
        typer.echo(
            json.dumps(
                {
                    "month": plan.month,
                    "currency": plan.currency,
                    "total_investable": plan.total_investable,
                    "fee_pct": plan.fee_pct,
                    "sale_proceeds": plan.sale_proceeds,
                    "sell_check": _sell_check_rows(holdings, plan.checks, plan.sales),
                    "allocations": [asdict(a) for a in plan.allocations],
                    "rule6": [
                        {
                            "ticker": r.holding.ticker,
                            "action": r.action.value,
                            "sell_fraction": r.sell_fraction,
                            "months_out_of_top10": r.months_out_of_top10,
                            "message": r.message,
                        }
                        for r in plan.rule6_recommendations
                    ],
                    "warnings": plan.warnings,
                    "applied": apply_changes,
                },
                indent=2,
            )
        )
        return

    if plan.allocations:  # skipped picks aren't buys
        buying = {a.ticker for a in plan.allocations}
        for row in plan.ranking.ranked:
            row.selected_for_buy = row.ticker in buying
    # The published lists only carry the top 25, so count from the full ranks.
    scored = sum(s.rank_1y is not None for s in sell_check.stocks.values()) if sell_check else None
    _print_ranking_table(plan.ranking, limit=max(10, eff_top_n), eligible=scored)
    if sell_check is not None and plan.checks:
        _print_sell_check(holdings, plan.checks, plan.sales, sell_check)
    elif sell_check is not None:
        console.print(
            "[dim]No holdings to check. Pass --pie or --holdings to see what to sell.[/dim]"
        )

    buy_table = Table(
        title=(
            f"Monthly Buy Plan ({plan.month}) · Total {plan.currency} {plan.total_investable:,.2f} "
            f"(fee {plan.fee_pct:.2f}%)"
        )
    )
    buy_table.add_column("Rank", justify="right")
    buy_table.add_column("Ticker", style="bold")
    buy_table.add_column("Company")
    buy_table.add_column("Gross", justify="right")
    buy_table.add_column("Est. Fee", justify="right")
    buy_table.add_column("Net", justify="right")
    buy_table.add_column("Already Held?", justify="center")
    for a in plan.allocations:
        buy_table.add_row(
            f"#{a.rank}",
            a.ticker,
            a.name,
            f"{plan.currency} {a.gross_amount:,.2f}",
            f"{plan.currency} {a.estimated_fee:,.2f}",
            f"{plan.currency} {a.net_amount:,.2f}",
            "Yes (add)" if a.already_held else "New",
        )
    console.print(buy_table)
    if plan.sale_proceeds:
        console.print(
            f"Includes about {plan.currency} {plan.sale_proceeds:,.2f} from this month's sales. "
            "Sell first, then buy."
        )

    if sell_check is None:
        _print_rule6_actions(plan.rule6_recommendations)

    for warn in plan.warnings:
        console.print(f"[yellow]Note:[/yellow] {warn}")
    if apply_changes:
        console.print(f"[green]Updated holdings saved to {holdings_path}[/green]")
    else:
        console.print("[dim]Dry run — pass --apply to persist changes to holdings.[/dim]")


@holdings_app.command("list")
def holdings_list(
    holdings_path: Annotated[Path, typer.Option("--holdings")] = Path("data/private/holdings.csv"),
    as_of_month: Annotated[str | None, typer.Option("--as-of-month")] = None,
    show_all: Annotated[
        bool, typer.Option("--all", help="Include sold and taken-over rows.")
    ] = False,
    json_out: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List portfolio holdings and time elapsed outside Top 10."""
    holdings = read_holdings_csv(holdings_path)
    eff_month = normalize_month(as_of_month or _current_month())
    recs = evaluate_rule6(holdings, run_month=eff_month, top10_tickers=set(), enabled=True)
    rec_by_id = {id(r.holding): r for r in recs}

    visible = holdings if show_all else [h for h in holdings if h.status in ACTIVE_STATUSES]
    if json_out:
        typer.echo(
            json.dumps(
                [
                    {
                        "ticker": h.ticker,
                        "name": h.name,
                        "index": h.index,
                        "first_bought_date": h.first_bought_date,
                        "last_top10_month": h.last_top10_month,
                        "status": h.status.value,
                        "months_out_of_top10": (
                            rec_by_id[id(h)].months_out_of_top10 if id(h) in rec_by_id else None
                        ),
                        "notes": h.notes,
                    }
                    for h in visible
                ],
                indent=2,
            )
        )
        return

    table = Table(title=f"Holdings ({holdings_path}) as of {eff_month}")
    table.add_column("Ticker", style="bold")
    table.add_column("Name")
    table.add_column("First Bought")
    table.add_column("Last Top 10")
    table.add_column("Months Out", justify="right")
    table.add_column("Status")
    table.add_column("Notes")
    for h in visible:
        rec = rec_by_id.get(id(h))
        m_out = str(rec.months_out_of_top10) if rec else "—"
        table.add_row(
            h.ticker,
            h.name,
            h.first_bought_date,
            h.last_top10_month,
            m_out,
            h.status.value,
            h.notes,
        )
    console.print(table)


@holdings_app.command("check")
def holdings_check(
    holdings_path: Annotated[Path, typer.Option("--holdings")] = Path("data/private/holdings.csv"),
    pies: Annotated[
        list[Path] | None,
        typer.Option("--pie", help="Trading 212 pie export to check instead. Repeatable."),
    ] = None,
    universe: Annotated[
        Universe, typer.Option("--universe", help="Which published list to check against.")
    ] = Universe.UK_ISA,
    started: Annotated[
        str | None,
        typer.Option("--started", help="Month you first bought (YYYY-MM), for the 25% cap."),
    ] = None,
    month: Annotated[str | None, typer.Option("--month")] = None,
    old_rule: Annotated[
        bool, typer.Option("--rule6", help="Use the old rule's staged exits instead.")
    ] = False,
    ranking_path: Annotated[
        Path | None, typer.Option("--ranking", help="With --rule6: ranking CSV for the top 10.")
    ] = None,
    json_out: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Check which holdings to sell this month."""
    eff_month = normalize_month(month or _current_month())
    check = None if old_rule else _load_sell_check(universe, eff_month)
    holdings, first_buy = _load_holdings(holdings_path, pies, check)
    if check is not None:
        selling = plan_holding_sales(
            holdings, check, _months_invested(started or first_buy, eff_month)
        )
        if json_out:
            checked = _sell_check_rows(holdings, selling.checks, selling.sales)
            typer.echo(json.dumps(checked, indent=2))
            return
        _print_sell_check(holdings, selling.checks, selling.sales, check)
        for note in selling.notes:
            console.print(f"[yellow]Note:[/yellow] {note}")
        return

    top10: set[str] = set()
    if ranking_path is not None:
        rows = read_ranking_csv(ranking_path)
        top10 = {r.ticker for r in rows if r.in_top10}
    recs = evaluate_rule6(holdings, run_month=eff_month, top10_tickers=top10)

    if json_out:
        typer.echo(
            json.dumps(
                [
                    {
                        "ticker": r.holding.ticker,
                        "action": r.action.value,
                        "sell_fraction": r.sell_fraction,
                        "months_out_of_top10": r.months_out_of_top10,
                        "next_status": r.next_status.value,
                        "next_milestone_month": r.next_milestone_month,
                        "message": r.message,
                    }
                    for r in recs
                ],
                indent=2,
            )
        )
        return

    table = Table(title=f"Rule 6 Check ({eff_month})")
    table.add_column("Ticker", style="bold")
    table.add_column("Status")
    table.add_column("Months Out", justify="right")
    table.add_column("Action")
    table.add_column("Next Check")
    table.add_column("Message")
    for r in recs:
        table.add_row(
            r.holding.ticker,
            r.holding.status.value,
            str(r.months_out_of_top10),
            r.action.value,
            r.next_milestone_month or "—",
            r.message,
        )
    console.print(table)


@holdings_app.command("add")
def holdings_add(
    ticker: Annotated[str, typer.Option("--ticker")],
    name: Annotated[str, typer.Option("--name")] = "",
    index: Annotated[str, typer.Option("--index")] = "S&P 500",
    first_bought: Annotated[str | None, typer.Option("--first-bought")] = None,
    last_top10: Annotated[str | None, typer.Option("--last-top10")] = None,
    notes: Annotated[str, typer.Option("--notes")] = "",
    holdings_path: Annotated[Path, typer.Option("--holdings")] = Path("data/private/holdings.csv"),
) -> None:
    """Add a new active holding row."""
    holdings = read_holdings_csv(holdings_path)
    norm_t = normalize_ticker(ticker)
    bought_dt = first_bought or _current_date()
    top10_m = normalize_month(last_top10 or bought_dt)
    holdings.append(
        Holding(
            ticker=norm_t,
            name=name or norm_t,
            index=index,
            first_bought_date=bought_dt,
            last_top10_month=top10_m,
            status=HoldingStatus.HOLDING,
            notes=notes,
        )
    )
    write_holdings_csv(holdings, holdings_path)
    console.print(f"[green]Added {norm_t} to {holdings_path}[/green]")


@holdings_app.command("record-exit")
def holdings_record_exit(
    ticker: Annotated[str, typer.Option("--ticker")],
    stage: Annotated[int | None, typer.Option("--stage", help="Rule 6 stage: 1, 2, or 3.")] = None,
    sold: Annotated[bool, typer.Option("--sold", help="Mark full position sold.")] = False,
    exit_date: Annotated[str | None, typer.Option("--date")] = None,
    notes: Annotated[str, typer.Option("--notes")] = "",
    holdings_path: Annotated[Path, typer.Option("--holdings")] = Path("data/private/holdings.csv"),
) -> None:
    """Record a manual Rule 6 stage sale or full exit."""
    holdings = read_holdings_csv(holdings_path)
    updated = record_manual_exit(
        holdings,
        ticker=ticker,
        stage=stage,
        full_sale=sold,
        date_str=exit_date or _current_date(),
        note=notes,
    )
    write_holdings_csv(holdings, holdings_path)
    console.print(f"[green]Updated {updated.ticker}[/green] -> status={updated.status.value}")


@holdings_app.command("record-takeover")
def holdings_record_takeover(
    ticker: Annotated[str, typer.Option("--ticker")],
    takeover_date: Annotated[str | None, typer.Option("--date")] = None,
    cash: Annotated[float | None, typer.Option("--cash")] = None,
    currency: Annotated[str, typer.Option("--currency")] = "GBP",
    notes: Annotated[str, typer.Option("--notes")] = "",
    holdings_path: Annotated[Path, typer.Option("--holdings")] = Path("data/private/holdings.csv"),
) -> None:
    """Record a corporate takeover on an active holding (Rule 7)."""
    holdings = read_holdings_csv(holdings_path)
    dt_str = takeover_date or _current_date()
    updated = record_takeover(
        holdings,
        ticker=ticker,
        date_str=dt_str,
        cash_amount=cash,
        currency=currency,
        note=notes,
    )
    write_holdings_csv(holdings, holdings_path)
    next_m = add_months(normalize_month(dt_str), 1)
    console.print(
        f"[green]Recorded takeover for {updated.ticker}.[/green] "
        f"Reinvest proceeds in {next_m} via --takeover-cash."
    )


def _default_constituents_path(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    hist = Path("data/constituents_history.csv")
    return hist if hist.exists() else Path("data/constituents.csv")


def _parse_exclude_tickers(exclude: str | None) -> tuple[str, ...]:
    if not exclude:
        return ()
    return tuple(normalize_ticker(part) for part in exclude.split(",") if normalize_ticker(part))


@app.command()
def backtest(
    prices: Annotated[Path, typer.Option("--prices", help="Historical prices CSV.")] = Path(
        "data/monthly_prices.csv"
    ),
    constituents: Annotated[
        Path | None,
        typer.Option("--constituents", help="Constituent intervals CSV."),
    ] = None,
    events: Annotated[
        Path | None, typer.Option("--events", help="Optional takeovers/delistings CSV.")
    ] = None,
    snapshots: Annotated[
        Path | None, typer.Option("--snapshots", help="Optional point-in-time snapshots CSV.")
    ] = None,
    benchmark_csv: Annotated[Path | None, typer.Option("--benchmark-csv")] = None,
    benchmark_ticker: Annotated[str, typer.Option("--benchmark-ticker")] = "^SP500TR",
    start: Annotated[str | None, typer.Option("--start", help="Start YYYY-MM.")] = None,
    end: Annotated[str | None, typer.Option("--end", help="End YYYY-MM.")] = None,
    contribution: Annotated[float, typer.Option("--contribution")] = 500.0,
    lump_sum: Annotated[
        float, typer.Option("--lump-sum", help="Optional Day-1 lump-sum investment.")
    ] = 0.0,
    variant: Annotated[StrategyVariant, typer.Option("--variant")] = StrategyVariant.STANDARD,
    top_n: Annotated[int | None, typer.Option("--top-n")] = None,
    rule6: Annotated[bool, typer.Option("--rule6/--no-rule6")] = False,
    fee_pct: Annotated[float, typer.Option("--fee-pct")] = 0.15,
    sell_fee_pct: Annotated[float, typer.Option("--sell-fee-pct")] = 0.15,
    signal_mode: Annotated[
        str, typer.Option("--signal-mode", help="same_month or next_month.")
    ] = "same_month",
    exclude: Annotated[
        str | None,
        typer.Option("--exclude", help="Comma-separated tickers to exclude (e.g. NVDA,AMD)."),
    ] = None,
    equity_out: Annotated[Path | None, typer.Option("--equity-out")] = None,
    json_out: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Run a survivorship-bias-free monthly DCA backtest."""
    eff_top_n = _resolve_top_n(variant, top_n)
    eff_constituents = _default_constituents_path(constituents)
    excluded_tuple = _parse_exclude_tickers(exclude)
    dataset = load_backtest_dataset(
        prices_path=prices,
        constituents_path=eff_constituents,
        events_path=events,
        benchmark_path=benchmark_csv,
        benchmark_ticker=benchmark_ticker,
        snapshots_path=snapshots,
    )
    res = run_backtest(
        dataset,
        BacktestConfig(
            start_month=start,
            end_month=end,
            monthly_contribution=contribution,
            initial_lump_sum=lump_sum,
            top_n=eff_top_n,
            rule6_enabled=rule6,
            fee_pct=fee_pct,
            sell_fee_pct=sell_fee_pct,
            signal_mode=signal_mode,
            exclude_tickers=excluded_tuple,
        ),
    )

    if equity_out is not None:
        equity_out.parent.mkdir(parents=True, exist_ok=True)
        with equity_out.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(
                fh,
                fieldnames=[
                    "window_month",
                    "signal_month",
                    "date",
                    "contributed_cum",
                    "portfolio_value",
                    "twr_nav",
                    "benchmark_value",
                    "benchmark_nav",
                    "top_picks",
                ],
            )
            writer.writeheader()
            for pt in res.points:
                writer.writerow(
                    {
                        "window_month": pt.window_month,
                        "signal_month": pt.signal_month,
                        "date": pt.dt.isoformat(),
                        "contributed_cum": f"{pt.contributed_cum:.2f}",
                        "portfolio_value": f"{pt.portfolio_value:.2f}",
                        "twr_nav": f"{pt.twr_nav:.6f}",
                        "benchmark_value": (
                            f"{pt.benchmark_value:.2f}" if pt.benchmark_value is not None else ""
                        ),
                        "benchmark_nav": (
                            f"{pt.benchmark_nav:.6f}" if pt.benchmark_nav is not None else ""
                        ),
                        "top_picks": ";".join(pt.top_picks),
                    }
                )

    m = res.metrics
    if json_out:
        typer.echo(
            json.dumps(
                {
                    "label": res.label,
                    "start_month": m.start_month,
                    "end_month": m.end_month,
                    "months_invested": m.months_invested,
                    "total_contributed": round(m.total_contributed, 2),
                    "ending_value": round(m.ending_value, 2),
                    "xirr_pct": round(m.xirr_pct, 2) if m.xirr_pct is not None else None,
                    "twr_cagr_pct": (
                        round(m.twr_cagr_pct, 2) if m.twr_cagr_pct is not None else None
                    ),
                    "max_drawdown_pct": round(m.max_drawdown_pct, 2),
                    "top_holding_ticker": m.top_holding_ticker,
                    "top_holding_weight_pct": round(m.top_holding_weight_pct, 2),
                    "max_single_holding_weight_pct": round(m.max_single_holding_weight_pct, 2),
                    "top5_holdings_weight_pct": round(m.top5_holdings_weight_pct, 2),
                    "total_fees_paid": round(m.total_fees_paid, 2),
                    "rule6_exits_count": m.rule6_exits_count,
                    "takeover_events_count": m.takeover_events_count,
                    "delistings_liquidated_count": m.delistings_liquidated_count,
                    "warnings": res.warnings,
                },
                indent=2,
            )
        )
        return

    table = Table(title=f"Backtest Results — {res.label} ({m.start_month} .. {m.end_month})")
    table.add_column("Metric", style="bold")
    table.add_column("Strategy", justify="right")
    table.add_column("Benchmark", justify="right")
    table.add_row("Total Contributed", f"{m.total_contributed:,.2f}", f"{m.total_contributed:,.2f}")
    table.add_row(
        "Ending Value",
        f"{m.ending_value:,.2f}",
        f"{m.benchmark_ending_value:,.2f}" if m.benchmark_ending_value is not None else "—",
    )
    table.add_row(
        "XIRR (Annualized)",
        f"{m.xirr_pct:.2f}%" if m.xirr_pct is not None else "—",
        f"{m.benchmark_xirr_pct:.2f}%" if m.benchmark_xirr_pct is not None else "—",
    )
    table.add_row(
        "TWR CAGR",
        f"{m.twr_cagr_pct:.2f}%" if m.twr_cagr_pct is not None else "—",
        f"{m.benchmark_twr_cagr_pct:.2f}%" if m.benchmark_twr_cagr_pct is not None else "—",
    )
    table.add_row(
        "Max Drawdown (TWR)",
        f"{m.max_drawdown_pct:.2f}%",
        f"{m.benchmark_max_drawdown_pct:.2f}%" if m.benchmark_max_drawdown_pct is not None else "—",
    )
    table.add_row(
        "Top Holding Weight",
        (
            f"{m.top_holding_ticker} ({m.top_holding_weight_pct:.1f}%)"
            if m.top_holding_ticker
            else "—"
        ),
        "—",
    )
    table.add_row("Peak Single Weight", f"{m.max_single_holding_weight_pct:.1f}%", "—")
    table.add_row("Fees Paid", f"{m.total_fees_paid:,.2f}", "0.00")
    table.add_row(
        "Rule 6 / Takeovers / Delists",
        f"{m.rule6_exits_count} / {m.takeover_events_count} / {m.delistings_liquidated_count}",
        "—",
    )
    console.print(table)
    for w in res.warnings:
        console.print(f"[yellow]Warning:[/yellow] {w}")


@app.command()
def study(
    archive: Annotated[
        Path, typer.Option("--archive", help="Tar of the raw CRSP and Compustat files.")
    ] = Path("CRSP/data_2026-11-16.tar"),
    versions: Annotated[
        bool,
        typer.Option("--versions/--no-versions", help="Also run and save every version."),
    ] = True,
) -> None:
    """Rebuild the 60-year US backtest from the licensed CRSP and Compustat files.

    Checks it against the saved results, then shows how far the answer moves when small choices
    in the rule change. Takes about two minutes and 2 GB of memory.
    """
    if not archive.exists():
        raise typer.BadParameter(
            f"{archive} not found. These files are licensed, so they aren't in the repo."
        )
    published = read_published(Path(NEW_RULE_DATA))
    panel = build_panel(archive)
    table = Table(title="Rebuilt against the saved results, to December 2025")
    table.add_column("Strategy", style="bold")
    for heading in ("Since", "Rebuilt", "Saved", "Worst fall", "Same from the start for"):
        table.add_column(heading, justify="right")
    for row in compare_with_published(panel, published):
        table.add_row(
            row.strategy.replace("_", " "),
            str(row.start // 100),
            f"{row.rebuilt:.2%}",
            f"{row.published:.2%}",
            f"{row.worst_fall:.0%}",
            f"{row.months_matched} of {row.months} months",
        )
    console.print(table)
    if versions:
        rows = list(run_versions(panel))
        write_versions_csv(rows, Path(RULE_VERSIONS_DATA))
        typer.echo("\n".join(["", *versions_table(rows, published)]))
        typer.echo(f"\nSaved every version to {RULE_VERSIONS_DATA}")


@app.command()
def compare(
    prices: Annotated[Path, typer.Option("--prices")] = Path("data/monthly_prices.csv"),
    constituents: Annotated[Path | None, typer.Option("--constituents")] = None,
    events: Annotated[Path | None, typer.Option("--events")] = None,
    snapshots: Annotated[Path | None, typer.Option("--snapshots")] = None,
    benchmark_csv: Annotated[Path | None, typer.Option("--benchmark-csv")] = None,
    benchmark_ticker: Annotated[str, typer.Option("--benchmark-ticker")] = "^SP500TR",
    start: Annotated[str | None, typer.Option("--start")] = None,
    end: Annotated[str | None, typer.Option("--end")] = None,
    contribution: Annotated[float, typer.Option("--contribution")] = 500.0,
    fee_pct: Annotated[float, typer.Option("--fee-pct")] = 0.15,
    signal_mode: Annotated[str, typer.Option("--signal-mode")] = "same_month",
    exclude: Annotated[
        str | None,
        typer.Option("--exclude", help="Comma-separated tickers to exclude (e.g. NVDA,AMD)."),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Compare Top 1, Top 3, Top 5, Top 10 (+/- Rule 6) and Benchmark."""
    eff_constituents = _default_constituents_path(constituents)
    excluded_tuple = _parse_exclude_tickers(exclude)
    dataset = load_backtest_dataset(
        prices_path=prices,
        constituents_path=eff_constituents,
        events_path=events,
        benchmark_path=benchmark_csv,
        benchmark_ticker=benchmark_ticker,
        snapshots_path=snapshots,
    )
    rows = compare_variants(
        dataset,
        BacktestConfig(
            start_month=start,
            end_month=end,
            monthly_contribution=contribution,
            fee_pct=fee_pct,
            sell_fee_pct=fee_pct,
            signal_mode=signal_mode,
            exclude_tickers=excluded_tuple,
        ),
    )

    if json_out:
        typer.echo(
            json.dumps(
                [
                    {
                        "label": row.label,
                        "ending_value": round(row.result.metrics.ending_value, 2),
                        "xirr_pct": (
                            round(row.result.metrics.xirr_pct, 2)
                            if row.result.metrics.xirr_pct is not None
                            else None
                        ),
                        "twr_cagr_pct": (
                            round(row.result.metrics.twr_cagr_pct, 2)
                            if row.result.metrics.twr_cagr_pct is not None
                            else None
                        ),
                        "max_drawdown_pct": round(row.result.metrics.max_drawdown_pct, 2),
                        "top_holding_ticker": row.result.metrics.top_holding_ticker,
                        "top_holding_weight_pct": round(
                            row.result.metrics.top_holding_weight_pct, 2
                        ),
                    }
                    for row in rows
                ],
                indent=2,
            )
        )
        return

    table = Table(title="Strategy Variant Comparison")
    table.add_column("Variant", style="bold")
    table.add_column("Ending Value", justify="right")
    table.add_column("XIRR", justify="right")
    table.add_column("TWR CAGR", justify="right")
    table.add_column("Max Drawdown", justify="right")
    table.add_column("Top Holding", justify="right")
    table.add_column("5Y Win Rate", justify="right")
    for row in rows:
        m = row.result.metrics
        win_s = f"{m.rolling_5y.win_rate_pct:.1f}%" if m.rolling_5y else "—"
        top_h = (
            f"{m.top_holding_ticker} ({m.top_holding_weight_pct:.1f}%)"
            if m.top_holding_ticker
            else "—"
        )
        table.add_row(
            row.label,
            f"{m.ending_value:,.2f}",
            f"{m.xirr_pct:.2f}%" if m.xirr_pct is not None else "—",
            f"{m.twr_cagr_pct:.2f}%" if m.twr_cagr_pct is not None else "—",
            f"{m.max_drawdown_pct:.2f}%",
            top_h,
            win_s,
        )
    console.print(table)
