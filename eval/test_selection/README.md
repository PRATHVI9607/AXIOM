<!-- Measured safety and size of static, coverage and union test selection. -->
# Test selection evaluation

Produced by `scripts/eval_test_selection.py`; per-commit rows are in `results.json`.

## Method

For each recent non-merge commit C that edits functions under `src/`, with parent P:

1. Record coverage at P (`pytest --cov=. --cov-context=test`, then `--record-coverage`).
2. Apply only C's `src/` changes. Tests stay as they were at P.
3. Select tests with and without the coverage data.
4. Ground truth: tests that pass at P and fail either on that tree, or on it with a fault
   raised on entry to every changed function.

The fault measures "reaches a changed function", not "behaves differently". A commit that only
removes code or edits module-level code gets no fault; its truth is the tests it really breaks.
Commits whose parent cannot run with the current dependencies give no ground truth and are
skipped (most of flask's older history).

## Results

`selected` is the share of the suite chosen. "fail-safe" runs everything on `run_all`
(`--fail-safe`, API `run_all`); "listed" runs only the listed tests.

| Repo (commits) | Selector | Recall | Selected | Commits missing a test |
|---|---|---|---|---|
| click (15) | static, fail-safe | 0.789 | 0.771 | 4 |
| click (15) | coverage, listed | 0.938 | 0.765 | 7 |
| click (15) | union, fail-safe | 1.000 | 0.917 | 0 |
| click (15) | static, listed | 0.154 | 0.110 | 15 |
| click (15) | union, listed | 0.938 | 0.766 | 7 |
| flask (8) | static, fail-safe | 0.893 | 0.639 | 1 |
| flask (8) | coverage, listed | 0.980 | 0.558 | 2 |
| flask (8) | union, fail-safe | 1.000 | 0.647 | 0 |
| flask (8) | static, listed | 0.381 | 0.025 | 6 |
| flask (8) | union, listed | 0.980 | 0.559 | 2 |

Gate (both repos pass): union recall >= static recall on every commit, fail-safe and listed,
and no truly affected test chosen by static is dropped by the union.

## Reading it

- Coverage mainly adds safety, not speed. Fail-safe, the union selects more than static on
  click (0.917 against 0.771) because static misses tests there.
- `run_all` still fires on most commits (click 11/15 for both). Module-level and import-time
  changes keep it on by design. Coverage lifted it on one flask commit only.
- "listed" alone is not safe: without `--fail-safe` even the union misses tests.
- Misses of "listed" include tests of code that runs at import or in a subprocess.
- Coverage maps changes to whole functions, not single lines.
- 23 commits over two Python libraries is a small sample.
