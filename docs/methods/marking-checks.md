# Marking Checks

## Question answered

Do a fund's reported monthly returns show more serial correlation than chance allows, and how does
that result compare with the same test run on the fund's peers over the same window?

A fund whose reported returns follow one another closely may hold assets that are hard to price,
or may be smoothing its marks. Serial correlation is the standard first screen, but it cannot be
read in isolation: an illiquid strategy is smooth by nature, so the same test is run on every
complete peer in the window to show whether the fund stands out or the peer group as a whole
flags.

This tool tests how returns are reported. It never reports fund risk statistics such as
volatility, smoothing-adjusted volatility, or an adjusted Sharpe ratio.

## Inputs and outputs

Input files in `--fund-dir`:

- `returns.csv` (required) — monthly CSV with `month` (`YYYY-MM`) and `net_return` (decimal
  returns, e.g. `0.02` for 2%).
- `peers.csv` (optional) — monthly CSV with `month` (`YYYY-MM`) and one column per peer fund.

Both files are read by the shared monthly CSV reader (consecutive months, finite decimal returns).
Every peer column name in `peers.csv` must be 1 to 40 characters long, contain only letters,
digits, spaces, hyphens, and underscores, and be unique ignoring case.

Command-line options:

- `--window` — trailing window length in months (whole number, default `60`, at least `36`).
- `--lags` — number of autocorrelation lags $L$ (whole number, default `3`, from `1` to `6`).
- `--alpha` — significance level strictly between `0` and `1` (default `0.05`).

Outputs written to `--out`:

- `marking-checks.xlsx` — no macros; three fixed sheets:
  - `data`: the window months, the fund's returns, and each complete non-constant peer's returns
    as values.
  - `checks`: one row for the fund and one per complete peer, with live formulas for `n`
    (`COUNT`), `mean` (`AVERAGE`), `devsq` (`DEVSQ`), each `rho_k` (`SUMPRODUCT` over shifted
    ranges divided by `devsq`), `q`, `p_value` (`CHIDIST`), and `flag` (`IF`).
  - `summary`: `alpha` as an input cell and live formulas for the fund's `Q`, p-value, flag,
    first-lag autocorrelation, and first-lag sign, together with the four peer summary numbers
    (or `not computed: <reason>` when `peers.csv` is absent or no peer is complete).
- `marking-checks.json` — `window` (`first_month`, `last_month`, `months`), `lags`, `alpha`,
  `fund` (`autocorrelations`, `q`, `p_value`, `flag`, `first_lag_positive`), and `peers`
  (`status`, optional `reason`, `complete_count`, `incomplete`, `constant`, `flagged_count`,
  `flagged_share`, `expected_by_chance`, and `rows`).

When `returns.csv` is missing or invalid, has no `net_return` column, has fewer rows than
`--window`, has an empty `net_return` inside the window, or has constant fund returns, or when
any command-line option or peer column name is invalid, the tool prints `not computed:` with the
reason, writes no output files, and exits with code 2. When `peers.csv` is absent or contains no
complete non-constant peer, the tool still writes both outputs for the fund, records
`peers.status` as `not computed` with a reason, shows that text on `summary`, and exits with
code 0.

## Rules of the calculation

For a series of $n$ monthly returns $r_1, \dots, r_n$ with arithmetic mean
$m = \frac{1}{n} \sum_{t=1}^{n} r_t$, the sample autocorrelation at lag $k \in \{1, \dots, L\}$
is:

$$
\rho_k = \frac{\sum_{t=k+1}^{n} (r_t - m)(r_{t-k} - m)}{\sum_{t=1}^{n} (r_t - m)^2}.
$$

The Ljung-Box statistic over lags $1$ to $L$ is:

$$
Q = n(n + 2) \sum_{k=1}^{L} \frac{\rho_k^2}{n - k}.
$$

Its p-value is the upper tail of the chi-square distribution with $L$ degrees of freedom at $Q$:
$p = P(\chi_L^2 \ge Q)$ (`CHIDIST(Q, L)` in Excel, `scipy.stats.chi2.sf(Q, L)` in Python). A
series is **flagged** when $p < \alpha$ (strictly below $\alpha$).

1. **Window.** Take the last `--window` rows of `returns.csv` (default `60`, at least `36`).
   Every `net_return` in the window must be present, and the fund's returns must vary.
2. **Peers.** Align each column of `peers.csv` to the window by `month` label. A peer is
   **complete** when it has a return in every month of the window. Any peer missing one or more
   window months is listed as `incomplete` and left out. A complete peer whose returns do not
   vary is listed as `constant` and left out.
3. **Same test for all.** Run the Ljung-Box test on the fund and on every complete non-constant
   peer with the same `--lags` (default `3`, from `1` to `6`) and `--alpha` (default `0.05`).
4. **Peer summary.** Report the number of complete peers, the number flagged, the share flagged
   (`flagged_count / complete_count`), and the number expected to flag by chance
   (`alpha * complete_count`).
5. **Sign of the first lag.** Report `first_lag_positive` as true when $\rho_1 > 0$. A flag with
   a positive first-lag autocorrelation is the pattern smoothing produces. A flag with a negative
   first-lag autocorrelation is not.

## Worked example (by hand)

Consider the 12-month invented return series with $L = 3$ lags and $\alpha = 0.05$:

$$
r = [0.012,\; 0.015,\; 0.009,\; 0.011,\; -0.004,\; -0.008,\; -0.002,\; 0.006,\; 0.010,\; 0.013,\; 0.007,\; -0.001].
$$

1. **Mean and sum of squared deviations ($n = 12$):**
   - Sum of returns: $0.068$, so $m = 0.068 / 12 = 0.00566667$.
   - Sum of squared deviations:
     $\text{DEVSQ} = \sum_{t=1}^{12} (r_t - m)^2 = 0.0006246667$.
2. **Lagged cross-products and autocorrelations:**
   - Lag 1: $\sum_{t=2}^{12} (r_t - m)(r_{t-1} - m) = 0.0003248889$, so
     $\rho_1 = 0.0003248889 / 0.0006246667 = \mathbf{0.520100}$.
   - Lag 2: $\sum_{t=3}^{12} (r_t - m)(r_{t-2} - m) = -0.0000385556$, so
     $\rho_2 = -0.0000385556 / 0.0006246667 = \mathbf{-0.061722}$.
   - Lag 3: $\sum_{t=4}^{12} (r_t - m)(r_{t-3} - m) = -0.0002900000$, so
     $\rho_3 = -0.0002900000 / 0.0006246667 = \mathbf{-0.464248}$.
3. **Ljung-Box statistic and p-value ($L = 3$):**
   With $n(n + 2) = 12 \times 14 = 168$:
   - Lag 1 term: $168 \times 0.520100^2 / 11 = 4.131328$.
   - Lag 2 term: $168 \times (-0.061722)^2 / 10 = 0.064001$.
   - Lag 3 term: $168 \times (-0.464248)^2 / 9 = 4.023149$.
   - Total: $Q = 4.131328 + 0.064001 + 4.023149 = \mathbf{8.218478}$.
   - Chi-square upper tail with $3$ degrees of freedom:
     $p = P(\chi_3^2 \ge 8.218478) = \mathbf{0.041706}$.
   - Since $0.041706 < 0.05$, the series is flagged, and $\rho_1 = 0.520100 > 0$ gives
     `first_lag_positive = true`.
4. **One-lag check ($L = 1$):**
   - $Q = 168 \times 0.520100^2 / 11 = \mathbf{4.131328}$, with
     $p = P(\chi_1^2 \ge 4.131328) = \mathbf{0.042096}$.

### Rebuilding in a spreadsheet

1. Put the window months on `data` in column `A` (`A2:A37` for 36 months), the fund's returns in
   column `B`, and each complete peer in columns `C` onward.
2. On `checks`, put one row per series (`fund` in row 2, peers in rows 3 onward):
   - `n` (`B2`): `=COUNT(data!B2:B37)`
   - `mean` (`C2`): `=AVERAGE(data!B2:B37)`
   - `devsq` (`D2`): `=DEVSQ(data!B2:B37)`
   - `rho_1` (`E2`): `=SUMPRODUCT(data!B3:B37-C2,data!B2:B36-C2)/D2` (and similarly shift by `k`
     rows for `rho_k`)
   - `q` (`H2` for $L = 3$): `=B2*(B2+2)*(E2^2/(B2-1)+F2^2/(B2-2)+G2^2/(B2-3))`
   - `p_value` (`I2`): `=CHIDIST(H2,3)`
   - `flag` (`J2`): `=IF(I2<summary!$B$2,1,0)`
3. On `summary`, place `alpha` in `B2`, link `fund_q`, `fund_p_value`, `fund_flag`, `fund_rho_1`,
   and `fund_first_lag_positive` (`=IF(checks!E2>0,1,0)`) to row 2 of `checks`, and compute the
   four peer summary numbers with `=COUNT(...)`, `=SUM(...)`, `=flagged/complete`, and
   `=$B$2*complete`.

## Published sources

- Ljung, G. M., and Box, G. E. P. (1978). "On a measure of lack of fit in time series models."
  *Biometrika*, 65(2), 297–303.
- Getmansky, M., Lo, A. W., and Makarov, I. (2004). "An econometric model of serial correlation
  and illiquidity in hedge fund returns." *Journal of Financial Economics*, 74(3), 529–609.

## How the result can mislead

- **A flag is a question, not a finding.** A low p-value is a reason to ask valuation and pricing
  questions (how positions are marked, who prices them, how often independent quotes are
  collected); it is not proof of improper smoothing.
- **Illiquid strategies are smooth by nature.** Funds holding private credit, distressed debt, or
  thinly traded securities naturally show serial correlation even under honest valuation. That is
  why the peer count and share flagged are shown beside the fund's test.
- **A clean result clears nobody.** On short monthly histories the Ljung-Box test has modest power
  against mild smoothing. The table below shows how often the test flags a series at
  $\alpha = 0.05$ with $3$ lags (20,000 simulated series per cell, where each reported return is
  a weight on this month's true return plus the rest on last month's):

  | Weight on this month | 36 months | 60 months | 120 months |
  |---|---|---|---|
  | 1.0 (no smoothing) | 5% | 5% | 5% |
  | 0.8 | 14% | 25% | 53% |
  | 0.6 | 63% | 94% | 100% |

  Over 36 months, a fund putting 20% of last month's return into this month's mark (weight `0.8`)
  passes the test 86% of the time.
- **Some peers flag by chance.** Under the null of no serial correlation, a fraction $\alpha$ of
  independent peers will still flag by chance. That is why `expected_by_chance`
  ($\alpha \times \text{complete peers}$) is reported alongside `flagged_count`.
- **Peers in a database are survivors.** Peer return tables typically exclude funds that closed,
  gated, or stopped reporting, so the peer group may not represent the full strategy universe.
- **Held-back tests.** This tool holds back smoothing-weight estimation and the small-loss
  discontinuity test, both of which require longer histories than a 36-to-60-month window can
  reliably support.
