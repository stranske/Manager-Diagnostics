# Peer Rank

## Question answered

Where does a fund's compounded return rank within a given list of peers over a trailing window, how wide is the range that rank could take from sampling noise alone, and how much could incomplete or missing peers move it?

A single rank or quartile over 36 months treats a noisy sample as if it were fixed. This tool reports the point rank and percentile together with:

- **Bounds for incomplete peers** (what happens if every incomplete peer beat the fund or trailed the fund).
- **A resampling range** from a joint circular block bootstrap over the window months.
- **A quartile label** stated only when both resampling and the incomplete-peer bounds agree on the same quartile.

## Inputs and outputs

Required input files in `--fund-dir`:

- `returns.csv` — monthly CSV with `month` (`YYYY-MM`) and `net_return` (decimal returns, e.g. `0.02` for 2%).
- `peers.csv` — monthly CSV with `month` (`YYYY-MM`) and one column per peer fund.

Both files are validated by the shared monthly CSV reader (consecutive months, finite decimal returns) and aligned by `month` label.

Outputs written to `--out` (when the result is computed):

- `peer-rank.xlsx` — no macros; three sheets:
  - `data`: the `W` window months of returns for the fund and every active peer, plus live `1 + r` growth-factor cells.
  - `rank`: live formulas over `data` computing each entity's observation count, compounded growth, annualised return, rank, percentile, and incomplete-peer bounds.
  - `resampling`: values computed in Python (headed `"Python calculation: not a formula"`), recording `W`, `L`, `B`, `seed`, the 5th and 95th percentiles of the resampled percentile, quartile shares, the quartile decision, and the names of incomplete and stopped-or-late peers.
- `peer-rank.json` — every number above, the window's first and last month, the counts of complete and incomplete peers, and the names of incomplete and stopped-or-late peers.

When step 1 or step 2 prevents computation, the tool prints `not computed:` with the reason (naming the missing month or count of complete peers), writes no output files, and exits with code 2.

## Rules of the calculation

Parameters: window length `W` (default `36`), as-of month (default: the fund's last month), block length `L` (default `3`), resample count `B` (default `2,000`), and seed (default `0`).

### 1. Window

Take the `W` consecutive months ending at the as-of month. If fewer than `W` months exist up to the as-of month, if the as-of month is absent from `returns.csv`, or if the fund's `net_return` has an empty cell in the window, the result is **not computed**.

### 2. Peers

Align every column of `peers.csv` to the `W` window months by month label:

- **Complete peer:** has a return in every one of the `W` months.
- **Incomplete peer:** has at least one return in the window, but fewer than `W`.
- **Stopped or late peer:** an incomplete peer whose last return in the window is strictly before the as-of month (equivalently, its cell at the as-of month is empty).
- **Ignored peer:** has no return in any month of the window.

If fewer than **8** peers are complete, the result is **not computed**.

### 3. Measure

For the fund and each complete peer, compute the compounded growth factor and annualised compounded return (`perf.annual_return`):

$$
G = \prod_{t=1}^{W} (1 + r_t), \qquad R_{\text{ann}} = G^{12 / W} - 1.
$$

### 4. Rank and percentile

With $E$ complete peers, let $h$ be the number of complete peers with a strictly higher $R_{\text{ann}}$, $l$ the number with a strictly lower $R_{\text{ann}}$, and $t$ the number equal to the fund:

$$
\text{rank} = 1 + h \quad (\text{out of } E + 1),
$$

$$
b = l + 0.5\,t, \qquad \text{percentile} = 100 \times \frac{b}{E}.
$$

A percentile of `100` is best (beating all complete peers) and `0` is worst.

### 5. Bounds for incomplete peers

Let $k$ be the number of incomplete peers.

- **Worst case** (every incomplete peer placed above the fund):
  - $\text{worst percentile} = 100 \times \dfrac{b}{E + k}$
  - $\text{worst rank} = \text{rank} + k$
- **Best case** (every incomplete peer placed below the fund):
  - $\text{best percentile} = 100 \times \dfrac{b + k}{E + k}$
  - $\text{best rank} = \text{rank}$

Ties count half in $b$, as in step 4.

### 6. Range from resampling (Python only)

Use the circular block bootstrap (Politis and Romano, 1992):

1. Draw $\lceil W / L \rceil$ block start indices uniformly from $\{0, 1, \dots, W - 1\}$.
2. For each start index $s$, take $L$ consecutive months $(s + j) \bmod W$ for $j = 0, \dots, L - 1$, concatenate the blocks, and trim to length $W$.
3. Apply **the same resampled month sequence** jointly to the fund and every complete peer so shared market moves are preserved.
4. Recompute $R_{\text{ann}}$ and the step 4 percentile on the resampled window.
5. Repeat $B$ times from the stated seed.

Report the 5th and 95th percentiles of the $B$ resampled percentiles and the share of resamples falling in each quartile:

- **top:** $[75, 100]$
- **second:** $[50, 75)$
- **third:** $[25, 50)$
- **bottom:** $[0, 25)$

### 7. Quartile

State a quartile (`top`, `second`, `third`, or `bottom`) only when **both** conditions hold:

1. One quartile holds at least **80%** of the $B$ resamples.
2. Both the worst percentile and the best percentile from step 5 fall in that same quartile.

Otherwise report `not determined` together with the reason.

## Published source

- Politis, D. N., and Romano, J. P. (1992). "A Circular Block-Resampling Procedure for Stationary Data." In *Exploring the Limits of Bootstrap*, eds. R. LePage and L. Billard, pp. 263–270.

## How the result can mislead

- **Human-chosen peer list.** The tool ranks within the list it is given. Adding weak peers or narrowing the category moves a fund's rank without any change in the fund itself.
- **Missing closed funds.** Peers that shut down or stopped reporting before the list was assembled are absent from most peer lists. Omitting closed peers flatters every surviving fund; the incomplete-peer bounds only cover peers that appear in `peers.csv` with partial history.
- **Short windows rank luck.** Over 36 months (and even more over 6 or 12 months), funds with identical expected returns move across most of the peer distribution by chance.
- **Scope of the resampling range.** The bootstrap range reflects month-to-month sampling error within the observed window and peer set; it does **not** capture the choice of peer list, strategy drift, or survivorship outside the input file.

## Worked example (by hand)

All figures below use invented data (`tests/data/peer_rank/worked_example/`).

### Inputs (`W = 6` months, `2024-01` to `2024-06`)

- **Fund:** alternating monthly net returns `0.009, 0.011, 0.009, 0.011, 0.009, 0.011`.
- **8 complete peers:** `peer_k` ($k = 1, \dots, 8$) earns a constant $0.002 \times k$ every month (`0.002` through `0.016`).

### Steps 3 and 4: Measure, rank, and percentile

With $W = 6$, the annualisation exponent is $12 / 6 = 2$.

- **Fund:**
  - Two-month growth: $1.009 \times 1.011 = 1.020099$.
  - Six-month growth: $1.020099^3 = 1.06151703$.
  - Annualised return: $1.06151703^2 - 1 = 0.12681840 \approx \mathbf{0.126818}$.
- **Complete peers:**

| Entity | Monthly return | 6-month growth | Annualised return | vs. Fund |
|---|---:|---:|---:|---|
| `peer_1` | 0.002 | 1.012060 | 0.024266 | lower |
| `peer_2` | 0.004 | 1.024242 | 0.049070 | lower |
| `peer_3` | 0.006 | 1.036544 | 0.074424 | lower |
| `peer_4` | 0.008 | 1.048970 | 0.100339 | lower |
| **`fund`** | **0.009 / 0.011** | **1.061517** | **0.126818** | **—** |
| `peer_5` | 0.010 | 1.061520 | 0.126825 | higher |
| `peer_6` | 0.012 | 1.074195 | 0.153895 | higher |
| `peer_7` | 0.014 | 1.086996 | 0.181559 | higher |
| `peer_8` | 0.016 | 1.099923 | 0.209830 | higher |

Notice why the fund trails `peer_5` even though both have an arithmetic mean monthly return of `0.010`: compounding variance reduces `1.009 * 1.011 = 1.020099` below `1.010^2 = 1.020100`.

- Higher peers: $h = 4$ (`peer_5` through `peer_8`).
- Lower peers: $l = 4$ (`peer_1` through `peer_4`), ties: $t = 0$, so $b = 4.0$.
- **Rank:** $1 + 4 = \mathbf{5}$ of $8 + 1 = \mathbf{9}$.
- **Percentile:** $100 \times 4.0 / 8 = \mathbf{50.0}$.

**Tie check:** If the fund instead earns a flat `0.010` every month, its annualised return equals `peer_5` (`0.126825`). Then $h = 3$, $l = 4$, $t = 1$, $b = 4.5$:

- **Rank:** $1 + 3 = \mathbf{4}$ of $9$.
- **Percentile:** $100 \times 4.5 / 8 = \mathbf{56.25}$.

### Step 5: Adding 2 incomplete peers

Add `peer_stopped` (returns for `2024-01` to `2024-05`, empty in `2024-06`) and `peer_late_start` (empty in `2024-01`, returns for `2024-02` to `2024-06`) to the alternating-return example (`tests/data/peer_rank/worked_example_with_incomplete/`):

- $E = 8$ complete peers, $k = 2$ incomplete peers, $b = 4.0$, $\text{rank} = 5$.
- `peer_stopped` has its last return in `2024-05` (before as-of `2024-06`), so it is listed as **stopped or late**. `peer_late_start` reports in `2024-06`, so it is incomplete but not stopped or late.
- **Worst percentile:** $100 \times 4.0 / (8 + 2) = \mathbf{40.0}$ (third quartile).
- **Best percentile:** $100 \times (4.0 + 2) / (8 + 2) = \mathbf{60.0}$ (second quartile).
- **Worst rank:** $5 + 2 = \mathbf{7}$ (of 11); **best rank:** $\mathbf{5}$ (of 11).

Because the step 5 bounds span two quartiles (third and second), step 7 reports `not determined` regardless of the resampling share.

### Rebuilding in a spreadsheet

1. Put the `W` months of returns on a `data` sheet (`month` in column `A`, `fund` in column `B`, peers in columns `C` onward) and compute `=IF(ISNUMBER(B2),1+B2,1)` in adjacent growth-factor columns.
2. On a `rank` sheet, compute each column's observation count with `=COUNT(...)`, compounded growth with `=PRODUCT(...)`, and annualised return with `=growth^(12/months)-1` for complete peers (`months = W`).
3. Flag complete peers that beat, trail, or tie the fund with `=IF(...)`, sum the flags to get `rank`, `peers_beaten`, and `percentile`, and apply the step 5 formulas with `complete_peers` and `incomplete_peers`.
