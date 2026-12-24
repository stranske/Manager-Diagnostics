# Design

Manager-Diagnostics holds small diagnostics for an allocator who selects and monitors hedge fund
managers. Each one answers a single question from monthly returns and fee terms. The methods come
from published sources, and every example in this repository uses invented data.

## What every tool ships

A tool is complete when it has these three parts, built in this order.

1. **A method note** in `docs/methods/<tool>.md`. It states the question the tool answers, the
   rules of the calculation, its published source, how the result can mislead, and a worked
   example small enough to check by hand. A reader with only this note can rebuild the
   calculation in a spreadsheet.
2. **A formula workbook.** The tool writes `<out>/<tool>.xlsx`, a workbook with no macros in which
   every headline number is a live formula over the input cells. Nothing on the headline sheet is
   a pasted value.
3. **A second calculation in Python.** The tool computes the same numbers independently and writes
   them to `<out>/<tool>.json`. Anything a formula cannot do (resampling, optimisation, root
   finding) lives only here and is labelled as such in the workbook.

The test for every tool recalculates the workbook formulas with a formula engine and compares
them with the Python numbers on the worked example. The formula engine (`formulas`) is a
development dependency only.

The reason for this shape is in `docs/TARGET_WORK_ENVIRONMENT.md`: a tool must stay useful where
installing or running new code is not possible. The method note and the workbook carry the result
on their own, and the Python calculation is the check.

## Layout

| Path | Holds |
|---|---|
| `src/manager_diagnostics/cli.py` | The command line. It finds tools at run time. |
| `src/manager_diagnostics/tools/<tool>.py` | One diagnostic per module. |
| `src/manager_diagnostics/inputs.py` | The shared reader for monthly CSV files. |
| `docs/methods/<tool>.md` | The method note for each tool. |
| `tests/test_<tool>.py` | The tests for each tool, including the workbook comparison. |
| `tests/data/<tool>/` | Invented input files for the worked examples. |

A tool module defines `SUMMARY` (one line), `add_arguments(parser)` and `run(args)`, which returns
the exit code. Module `fee_replay` is run as `manager-diagnostics fee-replay`. A module whose name
starts with an underscore is a helper and is not offered as a command. Adding a tool changes no
shared file, so two tools can be built at the same time.

```bash
manager-diagnostics --list
```

prints the number of installed tools and one line for each.

## Input files

All inputs are plain files in one folder per fund.

- **Monthly CSV files** have a header row, a first column named `month` holding `YYYY-MM`, and one
  or more numeric columns. Months are consecutive. Returns are decimals: two percent is `0.02`.
  An empty cell means no return was reported for that month. `read_monthly_csv` enforces this and
  refuses a value that looks like a percentage typed as a number.
- **`returns.csv`** has `net_return` and, where known, `gross_return`.
- **`peers.csv`** has one column per peer fund.
- **`terms.json`** holds fee terms. The fee replay tool defines its fields.

A tool names the files it needs in its method note and fails with a message that names the file
and row when a file breaks the format.

## Rules

- Runtime dependencies are `numpy`, `scipy` and `openpyxl`. A new runtime dependency needs a
  reason in the pull request.
- No network access, no model calls and no stored state. The same inputs give the same outputs;
  any resampling takes a seed and records it in the output.
- Each tool module stays small enough to read in one sitting (about 300 lines).
- Every reported number carries what it was computed from: the months used, the number of
  observations, and what was left out.
- A tool that cannot compute a result says so and says why. It never prints a zero or a blank in
  place of "not computed".
- Workbook formulas must give the same answer in any Excel from 2010 on, with no array entry: no
  formula applies an arithmetic or comparison operator to a multi-cell range, except inside
  `SUMPRODUCT` (`PRODUCT(1+B8:B43)` is refused; a helper column of `1+r` cells with
  `PRODUCT(L8:L43)` over it is the pattern). Each tool has a test named
  `test_<tool>_workbook_needs_no_array_formulas` that reads the written workbook with
  `array_formulas` from `tests/workbook_rules.py` and fails on such a formula. The check that recalculates the workbook does not catch
  this, because the recalculation library evaluates array expressions that older Excel does not.
- Sheet names come from the tool, never from input text. A name read from an input file is
  validated (letters, digits, spaces, hyphens, underscores; unique ignoring case) before it is
  used as a label.

## Out of scope

- Fund risk statistics as an end product (value at risk, stress tests, drawdown reports) and any
  aggregation across a portfolio of managers.
- Position-level or holdings data.
- Extraction of terms or figures from documents.
- Web services, databases and scheduled jobs.

## Planned tools, in order

1. **Peer rank with its uncertainty.** A fund's rank and percentile among a given list of peers
   over the months they share, with the range the rank could take.
2. **Fee replay.** Month-by-month management and incentive fees with a hurdle, a high-water mark
   and a crystallisation frequency, and a comparison of two share classes on the same gross path.
3. **Alpha check.** Factor regression with lagged betas and standard errors that allow for serial
   correlation.
4. **Monitoring-rule calibrator.** How often a monitoring rule fires on a manager performing as
   expected, and how long it takes to fire after performance has changed.
5. **Marking checks.** Serial correlation in reported returns, set beside the same test on peers.

## How progress is measured

One number: the count of installed tools whose workbook formulas agree with the Python
calculation on the worked example. Each tool's test is named
`test_<tool>_workbook_agrees_with_python`, so

```bash
pytest -k workbook_agrees_with_python -q
```

prints that count. It is 0 until the first tool merges.
