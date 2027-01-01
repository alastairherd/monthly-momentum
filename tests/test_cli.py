"""End-to-end CLI tests via typer.testing.CliRunner."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from monthly_momentum.cli import app
from monthly_momentum.holdings import read_holdings_csv
from monthly_momentum.sell_check import ListedStock, SellCheck, write_sell_check_csv
from monthly_momentum.tracker import LIVE_SELL_CHECK

runner = CliRunner()


def test_cli_init_rank_run_and_holdings_flow(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.chdir(tmp_path)  # type: ignore[attr-defined]

    res_init = runner.invoke(app, ["init"])
    assert res_init.exit_code == 0
    holdings_file = tmp_path / "data" / "private" / "holdings.csv"
    assert holdings_file.exists()

    screener = tmp_path / "finviz.csv"
    screener.write_text(
        "Ticker,Company,Performance (3 Years),Performance (Quarter)\n"
        "NVDA,NVIDIA Corp,700%,15%\n"
        "AVGO,Broadcom,300%,8%\n"
        "LLY,Eli Lilly,200%,5%\n"
        "TSLA,Tesla,400%,-4%\n",
        encoding="utf-8",
    )

    res_rank = runner.invoke(app, ["rank", str(screener), "--month", "2026-11", "--json"])
    assert res_rank.exit_code == 0
    payload = json.loads(res_rank.stdout)
    assert [p["ticker"] for p in payload["top_picks"]] == ["NVDA", "AVGO", "LLY"]
    assert payload["excluded_count"] == 1

    # Dry run does not mutate holdings.
    res_dry = runner.invoke(
        app,
        [
            "run",
            "--input",
            str(screener),
            "--month",
            "2026-11",
            "--contribution",
            "600",
            "--json",
        ],
    )
    assert res_dry.exit_code == 0
    assert read_holdings_csv(holdings_file) == []

    # Apply persists Top 3 into holdings.
    res_apply = runner.invoke(
        app,
        [
            "run",
            "--input",
            str(screener),
            "--month",
            "2026-11",
            "--contribution",
            "600",
            "--apply",
            "--json",
        ],
    )
    assert res_apply.exit_code == 0
    saved = read_holdings_csv(holdings_file)
    assert [h.ticker for h in saved] == ["NVDA", "AVGO", "LLY"]

    res_check = runner.invoke(app, ["holdings", "check", "--rule6", "--month", "2026-11", "--json"])
    assert res_check.exit_code == 0
    check_payload = json.loads(res_check.stdout)
    assert len(check_payload) == 3

    res_exit = runner.invoke(
        app,
        ["holdings", "record-exit", "--ticker", "LLY", "--stage", "1", "--date", "2026-11-10"],
    )
    assert res_exit.exit_code == 0
    assert [h.status.value for h in read_holdings_csv(holdings_file) if h.ticker == "LLY"] == [
        "rule6_stage1_sold"
    ]


def _seed_world_list(root: Path) -> None:
    """Publish a small UK-accessible list for 2027-01, with its sell check."""
    names = {"AAA": "AAA INC", "BBB.HE": "BBB OYJ", "CCC": "CCC INC", "DDD": "DDD INC"}
    folder = root / "data" / "global" / "rankings"
    folder.mkdir(parents=True)
    rows = [
        f"2027-01,{rank},{ticker},{name},NASDAQ,{90 - rank},12.5,{rank}"
        for rank, (ticker, name) in enumerate(names.items(), start=1)
    ]
    (folder / "latest_acwi_uk_accessible.csv").write_text(
        "month,rank,ticker,name,index,score,return_12_1m_usd_pct,rank_3y_qm\n"
        + "\n".join(rows)
        + "\n",
        encoding="utf-8",
    )
    stocks = {t: ListedStock(t, n, i, i) for i, (t, n) in enumerate(names.items(), start=1)}
    stocks["OLD"] = ListedStock("OLD", "OLD INC", 400, 300)
    write_sell_check_csv(SellCheck("2027-01", 100, 90, stocks), root / LIVE_SELL_CHECK)


def test_cli_plans_sales_and_buys_from_a_trading_212_export(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.chdir(tmp_path)  # type: ignore[attr-defined]
    _seed_world_list(tmp_path)
    header = '"Slice","Name","Invested value","Value","Result","Owned quantity"\n'
    (tmp_path / "one.csv").write_text(
        header + '"OLD","Old",10,12.5,2.5,"0.5"\n"BBB","Bbb",10,11,1,"0.1"\n'
        '"Total","One",20,23.5,3.5,"-"\n',
        encoding="utf-8",
    )
    (tmp_path / "two.csv").write_text(
        header + '"BBB","Bbb",5,4,-1,"0.1"\n"CCC","Ccc",0,0,0,"0"\n"Total","Two",5,4,-1,"-"\n',
        encoding="utf-8",
    )
    pies = ["--pie", "one.csv", "--pie", "two.csv"]
    args = ["run", "--use-public", "--month", "2027-01", "--contribution", "100", *pies]
    res = runner.invoke(app, [*args, "--skip", "AAA", "--started", "2026-11", "--json"])
    assert res.exit_code == 0, res.output
    plan = json.loads(res.stdout)
    checked = [(r["ticker"], r["value"], r["sell_fraction"]) for r in plan["sell_check"]]
    assert checked == [("OLD", 12.5, 1.0), ("BBB", 15.0, 0.0)]  # CCC isn't owned yet
    assert plan["sale_proceeds"] == 12.48
    assert [(a["ticker"], a["already_held"]) for a in plan["allocations"]] == [
        ("BBB.HE", True),
        ("CCC", False),
        ("DDD", False),
    ]
    assert plan["rule6"] == []

    shown = runner.invoke(app, args, env={"COLUMNS": "200"})
    assert "SELL all" in shown.output and "from this month's sales" in shown.output
    assert "+12.5%" in shown.output and "Rule 6" not in shown.output

    checked_only = runner.invoke(app, ["holdings", "check", "--month", "2027-01", *pies, "--json"])
    assert [r["verdict"] for r in json.loads(checked_only.stdout)] == ["sell", "keep"]


def test_cli_refuses_last_months_list(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.chdir(tmp_path)  # type: ignore[attr-defined]
    _seed_world_list(tmp_path)
    res = runner.invoke(app, ["run", "--use-public", "--month", "2027-02"], env={"COLUMNS": "300"})
    assert res.exit_code == 2
    assert "is for 2027-01, not 2027-02" in res.output
    missing = runner.invoke(
        app, ["run", "--use-public", "--universe", "us"], env={"COLUMNS": "300"}
    )
    assert missing.exit_code == 2
    assert "is missing" in missing.output
    saved_pie = runner.invoke(app, ["run", "--use-public", "--pie", "x.csv", "--apply"])
    assert saved_pie.exit_code == 2
