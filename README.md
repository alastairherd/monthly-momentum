# Monthly Momentum

Each month I put a slice of my Stocks & Shares ISA into three shares chosen by a fixed rule: profitable companies whose price has climbed steadily over the past year. This repo picks the shares, tests the rule on past data and tracks my real portfolio against a world index fund. It updates itself on the 1st of each month.

**How far to trust it:** the rule was chosen after testing many others on the same history, so expect worse results than the backtest. Most of the profit comes from a few big winners, and the worst fall was 60%. That's why it sits next to an index tracker rather than replacing it. Not financial advice.

<!-- AUTO-GENERATED:START -->

## This month's picks

**Buying month:** 2027-01. **Last updated:** 2027-01-01 (UTC). Uses annual accounts for years ending by 2026-06.

| Universe | Window | Top 3 |
| :--- | :--- | :--- |
| All World — UK-accessible | 2027-01 | **VRSN**, **GILD**, **INCY** |
| US S&P 500 | 2027-01 | **VRSN**, **GILD**, **MRK** |
| UK FTSE 100 | 2027-01 | **PSON.L**, **UU.L**, **SPX.L** |
| All World — Full ACWI | 2027-01 | **ALE.WA**, **4911.T**, **6160.HK** |

### Buy list with backups (All World — UK-accessible)

Buy the first three you can hold as real shares in your ISA. Search by company name, because a broker may list a share under another ticker or exchange.

| Rank | Company | Ticker | Home exchange country | Role |
| :---: | :--- | :--- | :--- | :--- |
| 1 | VERISIGN | VRSN | United States | **Buy** |
| 2 | GILEAD SCIENCES INC | GILD | United States | **Buy** |
| 3 | INCYTE CORP | INCY | United States | **Buy** |
| 4 | DEMANT | DEMANT.CO | Denmark | Backup 1 |
| 5 | MERCK & CO | MRK | United States | Backup 2 |
| 6 | AMGEN | AMGN | United States | Backup 3 |
| 7 | ABBVIE | ABBV | United States | Backup 4 |
| 8 | ALTRIA GROUP | MO | United States | Backup 5 |
| 9 | IPSEN SA | IPN.PA | France | Backup 6 |
| 10 | FORTINET INC | FTNT | United States | Backup 7 |

### Sell check (my live portfolio)

**Nothing to sell this month.** I only sell in January and July, and never in a share's first 6 months.

- **Hold ECHO** (ECHOSTAR CLASS A): outside the top 20% on both scores, but can't be sold before July 2027.
- Keep LITE, MU, CVNA, APP, INSM.

[Scores and returns](docs/report.md#latest-pick-details) · **Email alerts:** click **Watch → Custom → Releases** at the top of the repo page, or follow [releases.atom](https://github.com/alastairherd/monthly-momentum/releases.atom).

## Live portfolio

![Live: $100/month in the All World Top 3 since 25 Nov 2026, against the ACWI ETF](assets/live_tracker.png)

My real portfolio since 25 Nov 2026: `$100` a month across the All World — UK-accessible Top 3, against the same cash in the ACWI ETF. Updated after every US close. November and December 2026 were bought under the old rule; the current rule applies from `2027-01`.

## Backtest

`$100` a month in US shares, 1966 to 18 December 2026, including companies that later failed. **New rule** is nearly the one used here ([what differs](docs/report.md#new-rule-us-shares-since-1966)), **old rule** bought the three best 3-year returns and never sold, and the **tracker** holds the 500 largest US companies.

![New rule vs old rule vs US tracker: $100/month since 1966 and since 2006](assets/new_rule_vs_market.png)

| Return per year, starting fresh | New rule | Old rule | US tracker |
| :--- | ---: | ---: | ---: |
| Since 1966, to 18 Dec 2026 | **16.5%** | 11.7% | 11.1% |
| Since 2006, to 18 Dec 2026 | **21.6%** | 18.2% | 13.0% |
| 2026, to 18 Dec | -7.0% | -38.4% | **3.3%** |
| Worst drop, 1966–2026 | -61% | -80% | **-50%** |

Up to 2025, the new rule beat the tracker in 76% of 3-year, 94% of 10-year and all 20-year periods. In 2026 it lost money while the tracker rose.

**Plan on the middle of the range, not on the chart.** January and July happened to be good months to sell in, so both the charted version and the live rule are near the top of it. Selling in other months, or counting different companies, often made much less ([details](docs/research.md#8-how-much-the-result-depends-on-small-choices)):

| Per year, to December 2025 | Charted | Live rule | All 504 versions | US tracker |
| :--- | ---: | ---: | ---: | ---: |
| Since 1966 | 17.2% | 17.8% | 12.5% to 18.6%, middle 16.1% | 11.2% |
| Since 2006 | 24.4% | 25.1% | 14.0% to 26.0%, middle 18.5% | 13.4% |
| Worst fall since 1966 | -61% | -60% | -72% to -54%, middle -62% | -50% |

![What the new rule, old rule and US tracker held since 2006, and which stocks made the profit](assets/strategy_holdings.png)

[Results by decade, and the old rule's UK and world tests](docs/report.md#backtests)

## Rules

1. **Score** every share in the index out of 100: 50% smooth 1-year momentum (return over the year, skipping the latest month, divided by volatility), 25% gross margin and 25% gross profit to total assets. Each is ranked against the rest of the index.
2. **Buy** the top 3 in equal amounts on the first trading day of each month, even if already held. Skip any your broker doesn't offer as a real share and take the next.
3. **Never sell because the price fell.** Takeover cash goes into the next month's buys.
4. **Sell only in January and July**, before buying, and never in a share's first 6 months. Sell a share when its 1-year **and** 3-year scores are both outside the top 20%, and put the money into that month's buys.
5. **After year 2**, also trim anything above 25% of the portfolio back to 25% in January and July. In any month, skip a pick that buying would take above 25%.

More: [exact rules](docs/rules.md) · [research](docs/research.md) · [full report](docs/report.md)

<!-- AUTO-GENERATED:END -->

## Decisions so far

Figures are yearly returns for US shares, 1966–2025, unless stated. Compare them with 17.2% for the charted version of the rule.

| Decision | Why |
| :--- | :--- |
| Rank by profitability and 1-year climb, not 3-year return | The old 3-year rule made 11.8%, with a worst fall of 80% against 61%. It did do better in 2016–2025. |
| No stop-losses | They made 4–10% a year in 2006–2025, well behind simply holding. The biggest winners fell 80% or more along the way. |
| Buy three shares, not one | One share made slightly more under the old rule, but could end up as over half the portfolio. |
| No "still climbing" filter | Skipping shares that had recently dropped made 16.8–17.2%, so no gain. |
| Wait 6 months before using accounts | It stops the backtest using figures before they were published. Using them sooner made 17.0–17.2%, so there's nothing to gain live either. |
| Sell shares that fall out of the top 20% | Never selling made 12.9% on average, against 15.8%. |
| Only sell in January and July | Two dates a year are easier to stick to, and selling twice a year made the same on average as checking every month (15.8% against 15.9%). Which two months is luck: the six possible pairs made 13.7–17.0%. |
| Hold every share for 6 months first | It made no difference on average, and it stops a share being sold weeks after I bought it. |
| Show a range, not one number | 504 reasonable versions of the rule made 12.5–18.6%. The charted one beat 86% of them and the live one 97%, so expect less. |
| Leave debt and liabilities out of the score | Every version made less (13–17%), and the worst falls were deeper. The picks already carry less debt than most. |
| Live picks must use the tested rule | Until 19 December 2026 they used newer accounts than the backtest, which wrongly put Sandisk and Micron on top. Fixed. |
| Keep a list of backups | Some picks aren't sold as real shares on every broker, so take the next in line. |
| Leave out shares Trading 212 doesn't sell | Orion is only a CFD there, so I can't hold it in my ISA. |

Evidence: [what was tested](docs/research.md) · [how the idea started](docs/origin.md)

## Usage

Requires [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
uv run monthly-momentum run --use-public --contribution 100 --pie my-pie.csv   # what to sell, then buy
uv run monthly-momentum refresh --with-global                                  # fetch new prices, rebuild
uv run monthly-momentum fundamentals --with-global                             # fetch new accounts
uv run monthly-momentum report                                                 # rebuild without fetching
uv run monthly-momentum study                                                  # re-run the 60-year backtest
```

`--pie` takes a Trading 212 pie export, and `study` needs the licensed CRSP and Compustat files, which aren't in this repo. Add `--help` to see the rest. GitHub Actions runs the [monthly refresh](.github/workflows/monthly-refresh.yml) and the [weekday portfolio update](.github/workflows/live-tracker.yml). Data files are described in [data/README.md](data/README.md).
