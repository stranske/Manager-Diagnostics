# Alpha Check

## Question answered

An alpha from a plain regression of a fund's monthly returns on benchmarks leaves three questions
open. This tool answers them on the same months:

1. **How sure is the alpha?** Is it distinguishable from zero once the standard error allows for
   serial correlation and changing volatility in the residuals?
2. **Does it survive lagged terms?** A fund holding hard-to-price assets reports market moves
   late, so a plain regression understates its betas and overstates its alpha. Adding lagged
   factor terms and summing the betas repairs this (Dimson, 1979; Asness, Krail and Liew, 2001).
3. **Does the fund lose more in falling markets than it gains in rising ones?** A single beta
   hides this. A term that is non-zero only in down months measures it (Henriksson and Merton,
   1981).

The tool regresses the series as given. It reports exposures as part of the regression; it does
not report them as a risk statistic, and it does not aggregate across funds.

## Inputs and outputs

Input files in `--fund-dir`, both read by the shared monthly CSV reader (consecutive months,
decimal returns):

- `returns.csv` with `month` and `net_return`.
- `factors.csv` with `month` and one column per benchmark or factor, from one to four columns.
  It should start at least `--lags` months before the first month of the window, because the
  lagged regression needs those earlier values. Every factor column name must be 1 to 40
  letters, digits, spaces, hyphens or underscores, and unique ignoring case.

The tool subtracts no cash rate. A user who wants excess returns supplies excess returns in both
files.

Command-line options:

- `--window` — the last `--window` rows of `returns.csv` (whole number, default `60`, at least
  `36`). Call the number of months `n`.
- `--lags` — lags of each factor in the lagged regression (whole number, default `2`, from `1`
  to `3`).
- `--hac-lags` — Newey-West lags `H` (whole number from `0` to `6`). The default is
  `floor(4 * (n / 100) ^ (2 / 9))`, which is 3 for 36 to 99 months, 4 for 100 to 272 and 5 for 273 to 620;
  it is held at 6 for windows of 1,241 months or more.
- `--market` — the factor used for the down-market term (default: the first column of
  `factors.csv`). It must name a column exactly.
- `--significance` — strictly between 0 and 1 (default `0.05`).

Outputs written to `--out`:

- `alpha-check.xlsx`, five sheets with fixed names:
  - `data`: the window months, `net_return`, every factor in the same month and every factor at
    each lag, all as values.
  - `plain`, `lagged`, `down`: one regression each, entirely live formulas: the regressor
    columns, `X'X` (`SUMPRODUCT`), `X'y`, the inverse (`=INDEX(MINVERSE(block),i,j)`, one cell
    per entry), the coefficients, fitted values, residuals, one score column per regressor,
    `n`, `k`, `df`, `SSR` (`SUMSQ`), `s2`, `R-squared` (`DEVSQ`), `H`, the classical standard
    errors, the Newey-West weights, the `S` block, the product `inverse * S`, the Newey-West
    variance and standard error, the standard error used (`MAX`), `t` and the p-value (`TDIST`).
  - `summary`: `significance` as an input cell and live formulas for the months used; each
    alpha with its standard errors, `t`, p-value and annualised value; each plain beta beside its
    summed beta; `alpha_change`; the lag test `F`, its degrees of freedom, p-value (`FDIST`) and
    flag; and the down-market difference, its standard errors, `t`, p-value, flag, sign, up beta
    and down beta.
- `alpha-check.json` with `window`, `factors`, `lags`, `hac_lags`, `significance`, `market`,
  `plain`, `lagged`, `lag_test`, `alpha_change` and `down_market`. Every coefficient entry holds
  `coefficient`, `classical_se`, `newey_west_se`, `se`, `t` and `p_value`.

The tool prints `not computed:` with the reason, writes no output files and exits with code 2
when an input file is missing, wrongly encoded or breaks the monthly format; `returns.csv` has no
`net_return` column or fewer rows than the window; a `net_return` in the window is empty; a
factor has no value in a window month or in one of the `--lags` months before the window (the
message names the column and month, and for a month before the window says that a smaller
`--window` or earlier months in `factors.csv` would fix it); the fund's returns do not vary; the
regressors of the plain or the lagged regression are linearly dependent, are so nearly
dependent that the workbook could not invert `X'X` (condition number above 1e10), or reproduce
`net_return` exactly so that no residual is left; `factors.csv` has more
than four factors or an unsafe or repeated column name; an option is out of range or not a whole
number (including one too long to convert); `--market` names no column; or the output folder
cannot be written. The two output files are written as a pair: when either cannot be written,
neither is left behind and an earlier pair stays as it was.

When the market factor has fewer than 6 months below zero or fewer than 6 at or above zero in the
window, the down-market regression is `not computed`: both outputs are still written for the
plain and lagged regressions, the `down` sheet is left out, `down_market.status` is
`not computed` with a reason, the summary shows that text, and the exit code is 0.

## Rules of the calculation

The three regressions are fitted by ordinary least squares on the same `n` months, each with a
constant.

1. **Plain.** `net_return` on the factors in the same month. The constant is the plain alpha.
2. **Lagged.** For each factor, the regressors are the factor in the same month and, for each
   lag `j` from 1 to `--lags`, the difference `factor(t - j) - factor(t)`. Written this way the
   coefficient on the same-month factor *is* the summed beta (same-month beta plus all lag
   betas), so its standard error comes straight from the fit, and the coefficient on each
   difference is the beta on that lag. The constant is the lagged alpha.
3. **Down-market.** The plain regressors plus `min(market(t), 0)`. Its coefficient is the
   **difference**: the beta in months when the market fell minus the beta in months when it did
   not. The up beta is the coefficient on the market factor; the down beta is the up beta plus
   the difference.

For a regression with `k` regressors (constant included), residuals `e(t)` and regressor rows
`x(t)`:

- **Classical standard error** of coefficient `j`: `sqrt(s2 * inverse(X'X)[j][j])` with
  `s2 = SSR / (n - k)`.
- **Newey-West standard error** with `H` lags: with `u(t) = x(t) * e(t)`,

  `S = sum over t of u(t) u(t)' + sum over h = 1..H of (1 - h / (H + 1)) * sum over t = h+1..n of (u(t) u(t-h)' + u(t-h) u(t)')`,

  and the variance matrix is `(n / (n - k)) * inverse(X'X) S inverse(X'X)`. The standard error
  is the square root of its diagonal.
- **The standard error used** for every coefficient is the larger of the two. The t-statistic
  is the coefficient divided by it, and the p-value is two-sided from a t distribution with
  `n - k` degrees of freedom.
- `R-squared = 1 - SSR / (sum of squared deviations of net_return)`.
- **Lag test.** `F = ((SSR plain - SSR lagged) / q) / (SSR lagged / (n - k lagged))` with
  `q = number of factors * lags`. Its p-value is the upper tail of an F distribution with `q` and
  `n - k lagged` degrees of freedom. The lags are **flagged** when the p-value is strictly below
  `--significance`.
- **Down-market flag.** Set when the p-value of the difference is strictly below
  `--significance`. `difference_positive` says whether the difference is above zero, the pattern
  of a fund that loses more in falling markets.
- `alpha_change` is the plain alpha minus the lagged alpha. Each alpha also carries `annualised`,
  twelve times the monthly figure.

The Python calculation fits with `numpy.linalg.lstsq` and takes the inverse of `X'X` from the
pseudo-inverse of `X`. The workbook builds `X'X` from `SUMPRODUCT` cells and inverts it with
`MINVERSE`. The two routes share no intermediate number, which is what makes their agreement a
check.

## Worked example by hand

Twelve months, a constant and one factor:

| Month | `net_return` y | factor x |
|---|---|---|
| 1 | 0.012 | 0.020 |
| 2 | 0.004 | 0.010 |
| 3 | -0.006 | -0.030 |
| 4 | 0.009 | 0.015 |
| 5 | 0.015 | 0.025 |
| 6 | -0.011 | -0.040 |
| 7 | -0.003 | 0.005 |
| 8 | 0.008 | 0.010 |
| 9 | 0.010 | 0.030 |
| 10 | -0.002 | -0.010 |
| 11 | 0.006 | 0.000 |
| 12 | 0.001 | 0.012 |

The sums are `n = 12`, `Σx = 0.047`, `Σy = 0.043`, `Σx² = 0.005119`, `Σxy = 0.001807`.

`X'X = [[12, 0.047], [0.047, 0.005119]]`, with determinant
`12 * 0.005119 - 0.047² = 0.061428 - 0.002209 = 0.059219`.

`inverse(X'X) = [[0.005119, -0.047], [-0.047, 12]] / 0.059219`, so its diagonal is
`0.005119 / 0.059219 = 0.0864418514` and `12 / 0.059219 = 202.637667`.

`X'y = [0.043, 0.001807]`, so

- beta `= (12 * 0.001807 - 0.047 * 0.043) / 0.059219 = (0.021684 - 0.002021) / 0.059219 = 0.3320387038`,
- alpha `= (0.005119 * 0.043 - 0.047 * 0.001807) / 0.059219 = (0.000220117 - 0.000084929) / 0.059219 = 0.00228284841`.

The residuals give `SSR = 0.0001388435806`, so `s2 = SSR / (12 - 2) = 0.00001388435806`, and

- classical standard error of alpha `= sqrt(0.00001388435806 * 0.0864418514) = 0.001095531659`,
- classical standard error of beta `= sqrt(0.00001388435806 * 202.637667) = 0.05304237857`.

The sum of squared deviations of `y` is `0.000682916667`, so
`R-squared = 1 - 0.0001388435806 / 0.000682916667 = 0.796690303`.

With one Newey-West lag the standard errors are 0.0008413002297 (alpha) and 0.0315287553
(beta); with none they are 0.001015378482 and 0.03195428494. Dropping the lag-1 cross terms
from `S` turns the first pair into the second, which is how the test of this calculation
detects a missing cross term.

The full worked example in `tests/data/alpha_check/` (60 months, factors `Equity` and `Credit`,
defaults) gives a plain alpha of 0.47% a month (t 2.10, p 0.040), a lagged alpha of 0.24% (t
1.46, p 0.151), an `Equity` summed beta of 0.578 against a plain beta of 0.367, a lag test `F` of
17.42 on 4 and 53 degrees of freedom (p 3.5e-09, flagged), and a down-market difference of 0.374
(p 0.0014, flagged): up beta 0.196, down beta 0.570.

## Published sources

- Dimson, E. (1979). "Risk measurement when shares are subject to infrequent trading." *Journal
  of Financial Economics*.
- Asness, C., Krail, R. and Liew, J. (2001). "Do hedge funds hedge?" *Journal of Portfolio
  Management*.
- Newey, W. K. and West, K. D. (1987). "A simple, positive semi-definite, heteroskedasticity and
  autocorrelation consistent covariance matrix." *Econometrica*.
- Henriksson, R. D. and Merton, R. C. (1981). "On market timing and investment performance. II.
  Statistical procedures for evaluating forecasting skills." *Journal of Business*.

## How the result can mislead

- **An alpha depends on the benchmarks supplied.** A benchmark the fund is exposed to but that is
  missing from `factors.csv` shows up as alpha.
- **The tool subtracts no cash rate.** With raw returns in both files, the constant includes the
  cash return the fund would have earned anyway, scaled by one minus the sum of the betas.
- **The constant of the down-market regression is not a measure of skill.** A fund that sells
  protection collects a premium that lands in that constant. In the worked example it is 1.14% a
  month against a plain alpha of 0.47%.
- **A lag test or a down-market test that does not flag clears nobody on a short history.** The
  tables below show how often each test misses a real effect at 36 or 60 months.
- **Every extra factor and lag uses up observations.** Four factors with three lags is 17
  parameters; on 36 months that leaves 19 degrees of freedom.
- **Across many funds some tests flag by chance.** At a significance of 0.05, about one fund in
  twenty with no effect flags on each test.

The tables come from simulated funds with a true alpha of 0.30% a month, a true beta of 0.50 to
an equity factor (monthly mean 0.6%, standard deviation 4%) and 0.30 to a second factor. A
smoothed fund reports a weight on this month's true return and the rest on the two months before:
weights 0.8, 0.15, 0.05 or 0.6, 0.25, 0.15. Two lags, `--hac-lags` at its default, significance
0.05.

What the lagged terms repair (60 months, average over 4,000 funds per row):

| Weight on this month | Plain beta | Plain alpha a month | Summed beta | Lagged alpha a month |
|---|---|---|---|---|
| 1.0 (no smoothing) | 0.50 | 0.30% | 0.50 | 0.30% |
| 0.8 | 0.40 | 0.38% | 0.50 | 0.30% |
| 0.6 | 0.30 | 0.46% | 0.50 | 0.30% |

How often the lag test flags (4,000 funds per cell):

| Weight on this month | 36 months | 60 months | 120 months |
|---|---|---|---|
| 1.0 (no smoothing) | 6% | 5% | 6% |
| 0.8 | 31% | 52% | 86% |
| 0.6 | 90% | 99% | 100% |

How often the 95% range around the lagged alpha holds the true alpha (10,000 funds per cell; the
classical standard error alone gives 82% to 83% in the last row):

| Weight on this month | 36 months | 60 months | 120 months |
|---|---|---|---|
| 1.0 (no smoothing) | 96% | 96% | 95% |
| 0.8 | 93% | 93% | 93% |
| 0.6 | 88% | 90% | 91% |

How often the down-market test flags (10,000 funds per cell; the true difference between the down
and up beta is in the first column):

| True difference | Smoothing | 36 months | 60 months | 120 months |
|---|---|---|---|---|
| 0 | none | 5% | 4% | 4% |
| 0.3 | none | 34% | 54% | 86% |
| 0.5 | none | 72% | 93% | 100% |
| 0 | weight 0.6 | 5% | 4% | 4% |
| 0.3 | weight 0.6 | 15% | 26% | 50% |
| 0.5 | weight 0.6 | 32% | 53% | 87% |
