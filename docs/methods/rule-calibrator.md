# Monitoring-rule calibrator

## Question answered

For a monitoring rule of the form "flag the fund when its trailing $W$-month active return falls
below $X$", how often does the rule fire on a manager performing exactly as expected, and how
long does it take to fire once active performance changes?

Without both error rates — the false-alarm rate under expected performance and the detection
delay after a change — a fired flag cannot be separated into news versus noise, and a threshold
cannot be chosen on evidence. This tool reports the error rates of the monitoring rule itself;
it does not estimate or report fund risk statistics.

## Inputs and outputs

Required input file in `--fund-dir`:

- `rules.json` — JSON object with annualised decimal rates:
  - `expected`: `active_return`, `tracking_error` ($> 0$), and optional `autocorrelation`
    ($\rho \in (-1, 1)$, defaults to `0`).
  - `changed`: list of up to 5 alternative scenarios (`name`, `active_return`); each keeps the
    expected tracking error and autocorrelation.
  - `rules`: list of 1 to 20 monitoring rules (`name`, `statistic`, `window_months` $\ge 2$,
    `threshold`). Only `statistic: "mean"` is evaluated; rules with another statistic are
    reported as not evaluated with the reason while supported rules are still computed.
  - `horizon_months` (whole number $\ge 12$), `paths` (whole number $\ge 1000$), and `seed`
    (non-negative whole number).
  - Rule and scenario names must be non-empty, unique ignoring case, not equal to `expected`,
    and contain only letters, digits, spaces, hyphens, and underscores.

Outputs written to `--out` (when at least one rule can be evaluated):

- `rule-calibrator.xlsx` — no macros; three fixed sheets:
  - `inputs`: expected parameters, scenarios, rules, and horizon as input cells.
  - `summary`: one row per evaluated rule and scenario with live formulas over `inputs` for the
    monthly mean, monthly standard deviation, variance factor `vf`, `z`, monthly firing
    probability (`=NORMSDIST(z)`), and fired months per ten years (`=120 * p`), followed by any
    unevaluated rules labelled `not evaluated: <reason>`.
  - `simulation`: headed `Python calculation: not a formula`, recording `seed`, `paths`,
    `horizon_months`, and the simulated alarm rate, starting-fired share, kept paths, horizon
    firing/censoring shares, and median / 90th-percentile months to fire (writing
    `more than H months` when censored).
- `rule-calibrator.json` — `seed`, `paths`, `horizon_months`, `expected`, `not_evaluated`, and
  `results` (using `null` for censored quantiles).

When `rules.json` is missing, invalid, or contains no evaluable rule, the tool prints
`not computed:` with the reason, writes no output files, and exits with code 2.

## Rules of the calculation

Monthly active returns have mean $\mu = \text{active\_return} / 12$ and standard deviation
$s = \text{tracking\_error} / \sqrt{12}$. A rule with window $W$ months and annualised
threshold $X$ is **fired** in a month when $12$ times the arithmetic mean of the last $W$
monthly active returns is strictly below $X$:

$$
12 \times \frac{1}{W} \sum_{j=0}^{W-1} r_{t-j} < X.
$$

### Closed form (workbook and Python)

Under a stationary AR(1) monthly process with first-order serial correlation $\rho \in (-1, 1)$,
the variance of the sample mean of $W$ consecutive months is $s^2 \cdot \text{vf} / W$, where
the variance factor is:

$$
\text{vf} =
\begin{cases}
1, & \rho = 0, \\[4pt]
1 + \dfrac{2\rho\bigl(W(1-\rho) - (1 - \rho^W)\bigr)}{W(1-\rho)^2}, & \rho \ne 0.
\end{cases}
$$

Once the $W$-month window contains only months from a single scenario with monthly mean $\mu$,
the steady-state probability that the rule is fired in any one month is:

$$
z = \frac{X / 12 - \mu}{s\sqrt{\text{vf} / W}}, \qquad p = \Phi(z),
$$

where $\Phi$ is the standard normal cumulative distribution function (`NORMSDIST` in Excel).
The long-run number of fired months per ten years is $120\,p$.

### Simulation conventions (Python only)

The time to first firing has no closed form because consecutive trailing windows overlap. The
simulation fixes seven conventions so independent implementations agree:

1. **Burn-in and horizon.** Let $B$ be the largest window $W$ among evaluated rules and $H$ be
   `horizon_months`. Each simulated path has $B + H$ months. The last $H$ months form the
   horizon, numbered $1$ to $H$; month $0$ is the month immediately before the horizon.
2. **Deviations and common random numbers.** Draw the initial deviation $d_0 \sim N(0, s^2)$,
   then for every subsequent month draw $d_t = \rho\,d_{t-1} + s\sqrt{1-\rho^2}\,e_t$ with
   independent standard normal $e_t$ using `numpy.random.default_rng(seed)`. Each month's
   active return is $\mu_t + d_t$, where $\mu_t$ equals the expected monthly mean before the
   horizon and the scenario's monthly mean during the horizon. The `expected` scenario has no
   change. Every scenario reuses the same matrix of deviations so one seed describes the whole
   run.
3. **Rule state.** Evaluate the rule for months $0$ to $H$. At month $0$, the $W$-month window
   contains only expected-regime months.
4. **Alarms.** A new alarm starts in month $t \in \{1, \dots, H\}$ when the rule is fired in
   month $t$ and was not fired in month $t - 1$. Consecutive fired months count as a single
   alarm, and a rule already fired at month $0$ does not start an alarm until it first clears.
   `alarms_per_ten_years` is the mean alarm count per path multiplied by $120 / H$, averaged
   over all paths.
5. **Starting clear.** `already_fired_share` is the share of paths already fired at month $0$.
   Those paths are excluded from all time-to-fire statistics, and the count of remaining clear
   paths is reported as `paths_from_clear`.
6. **Censoring.** For each kept path, months to fire is the first month in $\{1, \dots, H\}$ in
   which the rule is fired. A path that never fires within the horizon is censored at $H$.
   `fires_within_horizon` is the share of kept paths that fire, and `censored_share` is the
   remainder (`1 - fires_within_horizon`).
7. **Quantiles.** With $n$ kept paths, the $q$-quantile is the $k$-th smallest months-to-fire
   value where $k = \lceil q \cdot n \rceil$, treating censored paths as later than every
   observed firing month. If the $k$-th value is censored, the tool reports `null` in JSON and
   `more than H months` in the workbook. No mean time to fire is reported because a mean over
   right-censored paths is biased.

## Worked example (by hand)

Using the invented baseline in `tests/data/rule_calibrator/independent/rules.json`:

- Expected active return: $0.03$ per year ($\mu = 0.03 / 12 = 0.0025$).
- Tracking error: $0.06$ per year ($s = 0.06 / \sqrt{12} \approx 0.01732051$).
- Autocorrelation: $\rho = 0$, so $\text{vf} = 1$.
- First rule: `36m below zero` ($W = 36$, $X = 0.0$), under the `expected` scenario.

Step by step:

1. Standard error of the 36-month mean:
   $$
   s\sqrt{\frac{\text{vf}}{W}} = \frac{0.06}{\sqrt{12}} \cdot \frac{1}{\sqrt{36}} = \frac{0.01}{\sqrt{12}} \approx 0.00288675.
   $$
2. Standardised threshold:
   $$
   z = \frac{0.0 / 12 - 0.0025}{0.01 / \sqrt{12}} = -0.25\sqrt{12} = -\frac{\sqrt{3}}{2} \approx \mathbf{-0.866025}.
   $$
3. Monthly firing probability:
   $$
   p = \Phi(-0.866025) \approx \mathbf{0.193238}.
   $$
4. Fired months per ten years:
   $$
   120 \times 0.193238 \approx \mathbf{23.188573}.
   $$

With autocorrelation $\rho = 0.2$ (`tests/data/rule_calibrator/autocorrelated/rules.json`) for
the same rule and scenario:

1. Variance factor:
   $$
   \text{vf} = 1 + \frac{2(0.2)\bigl(36(0.8) - (1 - 0.2^{36})\bigr)}{36(0.8)^2} \approx \mathbf{1.482639}.
   $$
2. Standardised threshold: $z = -0.866025 / \sqrt{1.482639} \approx \mathbf{-0.711235}$.
3. Monthly firing probability: $p = \Phi(-0.711235) \approx \mathbf{0.238469}$.

### Rebuilding in a spreadsheet

1. On `inputs`, enter `expected_active_return` (`B2`), `tracking_error` (`B3`),
   `autocorrelation` (`B4`), `horizon_months` (`B5`), the scenario active returns, and each
   rule's `window_months` and `threshold`.
2. On `summary`, compute `monthly_mean` (`=inputs!B8/12`), `monthly_std`
   (`=inputs!$B$3/SQRT(12)`), `vf`
   (`=IF(inputs!$B$4=0,1,1+2*inputs!$B$4*(C2*(1-inputs!$B$4)-(1-inputs!$B$4^C2))/(C2*(1-inputs!$B$4)^2))`),
   `z` (`=(D2/12-E2)/(F2*SQRT(G2/C2))`), `check_probability` (`=NORMSDIST(H2)`), and
   `fired_months_per_ten_years` (`=120*I2`).

## Published sources

- Page, E. S. (1954). "Continuous inspection schemes." *Biometrika*, 41(1–2), 100–115. (Run
  length distribution and detection delay of sequential monitoring rules.)
- Philips, T. K., Yashchin, E., and Stein, D. M. (2003). "Using statistical process control to
  monitor active managers." *Journal of Portfolio Management*, 30(1), 86–94.

## How the result can mislead

- **Expected performance is an assumption, not a fact.** The false-alarm rate is computed
  assuming the stated expected active return, tracking error, and autocorrelation are true. If
  those expected figures were optimistic, what the table calls false alarms are actually true
  alarms on a weaker manager.
- **Normal monthly returns understate fat-tail firings.** Both the closed form and the AR(1)
  simulation draw Gaussian monthly innovations. Strategies with skewness, volatility clusters,
  or fat tails breach trailing-return thresholds more often than normal months imply.
- **A low false-alarm rate is not permission to ignore the rule.** Widening the window or
  lowering the threshold cuts false alarms only by slowing detection after skill degrades. That
  is why the delay to firing under changed scenarios is shown beside the false-alarm rate.
- **Trailing mean rules only.** This tool calibrates single-threshold rules on the trailing
  arithmetic mean of monthly active returns. It does not cover information-ratio, drawdown,
  peer-rank, consecutive-period, or quarterly rules, and makes no claim that any trailing-mean
  rule is optimal.
