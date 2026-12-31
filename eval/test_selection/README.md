<!-- Measured safety and size of the safe and fast test selection modes. -->
# Test selection evaluation

Produced by `scripts/eval_test_selection.py`; per-commit rows are in `results.json`.

## Method

For each recent non-merge commit C that edits functions under `src/`, with parent P:

1. Record coverage at P (`axiom impact --record-coverage -- pytest --cov=. --cov-context=test`).
2. Apply only C's `src/` changes. Tests stay as they were at P.
3. Select tests in safe mode with and without the coverage data, and in fast mode.
4. Ground truth: tests that pass at P and fail either on that tree, or on it with a fault
   raised on entry to every changed function.

The fault measures "reaches a changed function", not "behaves differently". A commit that only
removes code or edits module-level code gets no fault; its truth is the tests it really breaks.
Commits whose parent cannot run with the current dependencies give no ground truth and are
skipped (most of flask's older history).

## Results

`selected` is the share of the suite chosen, averaged over commits. Every row runs everything on
`run_all` (`--fail-safe`, API `run_all`) unless it says "listed".

| Repo (commits) | Selector | Recall | Selected | Commits missing a test | `run_all` |
|---|---|---|---|---|---|
| click (15) | **safe** (default) | 1.000 | 1.000 | 0 | 11 |
| click (15) | **fast** | 0.952 | 0.779 | 6 | 1 |
| click (15) | coverage only | 0.938 | 0.765 | 7 | |
| flask (8) | **safe** (default) | 1.000 | 1.000 | 0 | 3 |
| flask (8) | **fast** | 0.980 | 0.558 | 2 | 0 |
| flask (8) | coverage only | 0.980 | 0.558 | 2 | |

"static" in `results.json` is safe mode without a recording, "union" is safe mode with one; both
selected the same. Safe mode's listed tests alone also reach 1.000.

## Reading it

- **Safe mode saves no test time on these two libraries.** It keeps every test that might reach a
  change, and their core code is reachable from nearly every test, including for commits whose
  truth is only 2 or 5 tests. The guarantee and its limits are in the `test_impact` docstring.
- The previous static selector dropped affected tests (fail-safe recall 0.789 click, 0.893 flask)
  while selecting 77% and 64%.
- **Fast mode is not safe.** Its worst commit found 0.775 of the affected tests on click and
  0.902 on flask. Blind spots: state cached across tests, session and module fixtures,
  subprocesses, code run at import (plugins included), test order.
- Fast mode's selection ranges from under 1% to 100% per commit; the means hide that spread.
- The fault measures "reaches a changed function", not "behaves differently".
- 23 commits over two Python libraries is a small sample.
