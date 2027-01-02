# Fee replay

## Question

Given the same path of gross monthly returns and two alternative fee term sets, what
management and incentive fees would have been charged month by month, and how much do the
fee structures differ in ending wealth and annualised net return?

## Calculation

Start with net asset value `V` = 100, high-water mark `H` = 100, and months since the last
crystallisation `s` = 0. Terms are an annual management fee rate `m`, incentive fee rate `p`,
annual hurdle rate `h` (not compounded inside the month loop), crystallisation every `c`
months, and a flag for whether a high-water mark applies.

For each month `t` = 1, 2, … with gross return `g`:

1. `opening = V`, then `V = opening * (1 + g)`.
2. Management fee `= opening * m / 12`. Subtract it from `V`.
3. `s = s + 1`, then `mark = H * (1 + h * s / 12)`.
4. `accrual = p * max(V - mark, 0)`.
5. If `t` is a multiple of `c`: `paid = accrual`, subtract it from `V`, set `accrual = 0`,
   set `H = max(H, V)` when a high-water mark applies and `H = V` when it does not, and set
   `s = 0`. Otherwise `paid = 0`.
6. `net NAV = V - accrual`. The net return is this month's net NAV over last month's, minus 1
   (100 before the first month).

Annualised gross and net returns follow `perf.annual_return` in
`docs/contracts/dictionary/terms.json`: `(product of (1 + r))^(12/N) - 1` over the `N` monthly
returns in the window. Fee drag is annualised gross minus annualised net. Gain needed to regain
the high-water mark is `max(H / net NAV - 1, 0)` at the end.

## Workbook inputs

In `fee-replay.xlsx`, edit the **Shared gross return** column (E) on the `summary` sheet.
Column D identifies the month for each return. Enter returns as decimals, such as `0.02` for
2%. Every class sheet uses this series to recalculate its monthly results and the comparison.

## Worked vectors

Terms not stated below are management fee 0, hurdle 0, monthly crystallisation (`c` = 1), and
high-water mark on. Start NAV 100.

**V1:** gross +10%, −10%, +10%; incentive 20%. Paid 2.00, 0, 0. Net NAV 108.00, 97.20,
106.92.

- Month 1: 100 × 1.10 = 110.00, above the mark 100, so pay 20% × (110 − 100) = 2.00 and
  NAV is 108.00. The high-water mark becomes 108.00.
- Month 2: 108.00 × 0.90 = 97.20, below the mark, so no fee.
- Month 3: 97.20 × 1.10 = 106.92, still below the mark 108.00, so no payment.

**V2:** V1 with `c` = 3. Paid 0, 0, 1.78. Net NAV 108.00, 99.00, 107.12. Net returns 0.08,
−0.083333, 0.082020.

- Month 1: NAV 110.00; accrual 20% × (110 − 100) = 2.00; net NAV 110.00 − 2.00 = 108.00.
- Month 2: NAV 110.00 × 0.90 = 99.00, below the mark 100, so the accrual is 0 and net NAV
  is 99.00.
- Month 3: NAV 99.00 × 1.10 = 108.90; crystallise and pay 20% × (108.90 − 100) = 1.78;
  net NAV 108.90 − 1.78 = 107.12.

**V6:** the total management fee is the sum of the monthly management fees, each rounded to
6 decimal places (the workbook uses `ROUND(…, 6)` the same way).

## Source

High-water-mark incentive fee mechanics follow the standard model in Goetzmann, Ingersoll and
Ross (2003), *Journal of Finance*.

## How this can mislead

An investor who added or withdrew capital has a personal high-water mark that differs from the
fund-level mark. Funds that issue a series per subscription or use equalisation credits follow
different paths than this single-share replay. A hurdle rate may compound in the fund documents
even though this tool applies a simple pro-rata hurdle from the last crystallisation date.
