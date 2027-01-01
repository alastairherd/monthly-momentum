"""Tests for the licensed-data backtest, on made-up stocks."""

from __future__ import annotations

import io
import tarfile
import zipfile
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from monthly_momentum.backtest.crsp_study import (
    ACCOUNTS_FOLDER,
    LINKS_FILE,
    STOCKS_FILE,
    TRADE_FEE,
    Panel,
    Rule,
    StockList,
    build_panel,
    list_members,
    rank_members,
    read_published,
    read_versions_csv,
    simulate,
    smooth_momentum,
    versions_table,
    yearly_return,
)
from monthly_momentum.backtest.data import PricePoint
from monthly_momentum.normalize import add_months
from monthly_momentum.quality_momentum import rank_quality_momentum
from monthly_momentum.report import NEW_RULE_DATA, RULE_VERSIONS_DATA

ROOT = Path(__file__).parents[1]


def _panel(returns: np.ndarray, first_month: str = "2020-01") -> Panel:
    """Stocks 1, 2, 3... of falling size, all on the list with the same accounts."""
    months, stocks = returns.shape
    labels = [add_months(first_month, i) for i in range(months)]
    return Panel(
        months=np.array([int(m.replace("-", "")) for m in labels]),
        stocks=np.arange(1, stocks + 1),
        company=np.tile(np.arange(1, stocks + 1), (months, 1)),
        flags=np.full(returns.shape, 15),
        cap=np.tile(np.arange(stocks, 0, -1) * 1.0, (months, 1)),
        ret=returns,
        price_ret=returns,
        gross_margin=np.full(returns.shape, 0.5),
        gp_to_assets=np.full(returns.shape, 0.5),
    )


def test_yearly_return_recovers_a_steady_rate() -> None:
    values, value = [], 0.0
    for _ in range(120):
        value = (value + 100.0) * 1.01
        values.append(value)
    assert yearly_return(np.array(values)) == pytest.approx(1.01**12 - 1.0)


def test_scores_and_order_match_the_live_picks() -> None:
    rng = np.random.default_rng(1)
    panel = _panel(rng.normal(0.01, 0.06, (40, 50)))
    panel.gross_margin[:] = rng.uniform(0.0, 1.0, 50)
    panel.gp_to_assets[:] = rng.uniform(0.0, 1.0, 50)
    members = list_members(panel, StockList())
    study = [rank_members(panel, members, m)[-1] for m in smooth_momentum(panel.ret)]

    labels = [add_months("2020-01", i - 1) for i in range(41)]
    levels = np.vstack([np.ones(50), np.cumprod(1.0 + panel.ret, axis=0)])
    prices = {
        f"S{i}": {
            m: PricePoint(date(int(m[:4]), int(m[5:]), 1), m, f"S{i}", levels[t, i], levels[t, i])
            for t, m in enumerate(labels)
        }
        for i in range(50)
    }
    live = rank_quality_momentum(
        prices,
        window_month=add_months(labels[-1], 1),
        signal_month=labels[-1],
        fundamentals={
            f"S{i}": (panel.gross_margin[0, i], panel.gp_to_assets[0, i]) for i in range(50)
        },
        fundamentals_month=labels[-1],
    )
    assert [f"S{i}" for i in study[0]] == [r.ticker for r in live.ranked]
    assert {f"S{i}": n for n, i in enumerate(study[1], 1)} == live.rank_3y_by_ticker


def test_sells_what_fails_both_scores_and_rebuys_with_the_money() -> None:
    panel = _panel(np.zeros((4, 4)))
    keep_all = np.array([0, 1, 2, 3])
    without_first = np.array([1, 2, 3])
    rule = Rule(check_every=1, hold_months=0, keep_top=3)
    ranks = [keep_all, without_first, without_first, without_first]
    result = simulate(panel, ranks, ranks, rule, start=202002, end=202003)

    fee = 1.0 - TRADE_FEE
    assert result.values[0] == pytest.approx(100.0 * fee)
    # Stock 1 is sold for a fee, and its money is charged again when it buys the others.
    sold = 100.0 * fee / 3
    assert result.values[1] == pytest.approx(2 * sold + (100.0 + sold * fee) * fee)

    never = simulate(panel, ranks, ranks, Rule(sells=False), start=202002, end=202003)
    assert never.values[1] == pytest.approx(200.0 * fee)


def test_when_the_sell_checks_fall() -> None:
    returns = np.zeros((9, 4))
    returns[:, 0] = 0.1  # only stock 1 makes money, so a month in profit is a month it was held
    panel = _panel(returns)
    ranks = [np.array([0, 1, 2, 3]), *[np.array([1, 2, 3])] * 8]

    def months_held(rule: Rule) -> int:
        result = simulate(panel, ranks, ranks, rule, start=202002, end=202009)
        return int((result.growth > 0.0).sum())

    assert months_held(Rule(check_every=1, hold_months=0)) == 1
    assert months_held(Rule(hold_months=0, check_offset=2)) == 2
    assert months_held(Rule(sells=False)) == 8
    # Nothing goes in its first six months, so a check after two has to wait for the next one.
    assert months_held(Rule(check_every=1)) == 6
    assert months_held(Rule()) == 6
    assert months_held(Rule(check_offset=2)) == 8


def test_takeover_cash_waits_for_next_months_buys() -> None:
    returns = np.zeros((4, 4))
    returns[1, 0] = 0.5  # stock 1 is bought out at a gain, then stops trading
    returns[2:, 0] = np.nan
    panel = _panel(returns)
    panel.cap[2:, 0] = np.nan
    everyone, left = np.array([0, 1, 2, 3]), np.array([1, 2, 3])
    ranks = [everyone, left, left, left]
    result = simulate(panel, ranks, ranks, Rule(sells=False), start=202002, end=202003)

    fee = 1.0 - TRADE_FEE
    third = 100.0 * fee / 3
    assert result.values[0] == pytest.approx(2 * third + 1.5 * third)
    assert result.values[1] == pytest.approx(2 * third + (100.0 + 1.5 * third) * fee)


def _write_archive(path: Path) -> None:
    """Five stocks over 2020: two share classes of one company, a REIT and a foreign one."""
    header = (
        "PERMNO,PERMCO,YYYYMM,PrimaryExch,ConditionalType,TradingStatusFlg,USIncFlg,IssuerType,"
        "SecurityType,SecuritySubType,ShareType,MthCap,MthRet,MthRetx"
    )
    stocks = [
        ("1,10", "Y,CORP,EQTY,COM,NS", 500.0),
        ("2,10", "Y,CORP,EQTY,COM,NS", 900.0),  # the larger class of company 10
        ("3,30", "Y,REIT,EQTY,COM,NS", 400.0),
        ("4,40", "N,CORP,EQTY,COM,NS", 300.0),
        ("5,50", "Y,CORP,FUND,ETF,NS", 999.0),
    ]
    lines = [
        f"{ids},{month},N,RW,A,{kind},{cap},0.01,0.01"
        for ids, kind, cap in stocks
        for month in range(202001, 202013)
    ]
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as fh:
        fh.writestr("stocks.csv", "\n".join([header, *lines]))

    links = pa.table(
        {
            "gvkey": ["A", "A"],
            "lpermno": pa.array([2, 1], pa.int64()),
            "linktype": ["LU", "LU"],
            "linkprim": ["P", "N"],  # only the primary link counts
            "linkdt": ["2000-01-01", "2000-01-01"],
            "linkenddt": ["E", "E"],
        }
    )
    accounts = pa.table(
        {
            "gvkey": ["A", "A"],
            "datadate": [datetime(2019, 12, 31), datetime(2020, 3, 31)],
            "indfmt": ["INDL", "INDL"],
            "datafmt": ["STD", "STD"],
            "popsrc": ["D", "D"],
            "consol": ["C", "C"],
            "gp": [40.0, 30.0],
            "revt": [100.0, 100.0],
            "at": [200.0, 200.0],
        }
    )
    with tarfile.open(path, "w") as archive:
        for name, content in {
            STOCKS_FILE: zipped.getvalue(),
            LINKS_FILE: _parquet(links),
            f"{ACCOUNTS_FOLDER}funda_2020.parquet": _parquet(accounts),
        }.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))


def _parquet(table: pa.Table) -> bytes:
    out = io.BytesIO()
    pq.write_table(table, out)
    return out.getvalue()


def test_build_panel_reads_the_raw_files(tmp_path: Path) -> None:
    _write_archive(tmp_path / "raw.tar")
    panel = build_panel(tmp_path / "raw.tar")
    assert panel.months.tolist() == list(range(202001, 202013))
    assert panel.stocks.tolist() == [1, 2, 3, 4]  # the fund is left out

    def listed(stock_list: StockList) -> list[int]:
        return panel.stocks[list_members(panel, stock_list)[0]].tolist()

    assert listed(StockList()) == [2, 3]
    assert listed(StockList(reits=False)) == [2]
    assert listed(StockList(foreign=True)) == [2, 3, 4]
    assert listed(StockList(size=1)) == [2]

    # Accounts count from six months after the year end, and newer ones replace them.
    margin = panel.gross_margin[:, 1]
    assert np.isnan(margin[: panel.row(202006)]).all()
    assert margin[panel.row(202006) : panel.row(202009)].tolist() == [0.4] * 3
    assert margin[panel.row(202009) :].tolist() == [0.3] * 4
    assert np.isnan(panel.gross_margin[:, 0]).all()


def test_saved_versions_include_the_charted_result() -> None:
    rows = read_versions_csv(ROOT / RULE_VERSIONS_DATA)
    published = read_published(ROOT / NEW_RULE_DATA)
    selling = [r for r in rows if r["check_every_months"] != "never"]
    assert (len(selling), len(rows) - len(selling)) == (504, 9)
    assert all(float(r["since_1966_pct"]) > 11.2 for r in rows)  # every version beat the tracker
    assert all(float(r["since_2006_pct"]) > 13.4 for r in rows)

    since_1966, since_2006, worst_fall = (
        float(line.split("|")[2].strip(" %")) for line in versions_table(rows, published)[2:]
    )
    assert since_1966 == pytest.approx(published["rule", "60y"].yearly_return * 100, abs=0.06)
    assert since_2006 == pytest.approx(published["rule", "20y"].yearly_return * 100, abs=0.06)
    assert worst_fall == pytest.approx(published["rule", "60y"].worst_fall * 100, abs=0.6)
