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

**Held-out** commits were not used to write or tune any selection rule: click commits 16-40 (25)
and 16 `requests` commits. Click commits 1-15 and the 8 flask commits were used for tuning. The last
8 `requests` commits were added after 33 held-out commits had no miss, because 33 cannot put the
lower bound at 0.90 or more.

| Held-out, 41 commits | Commits fully caught | 95% lower bound | Mean recall | Worst | Selected |
|---|---|---|---|---|---|
| **safe** (default) | 41 | 0.914 | 1.000 | 1.000 | 1.000 |
| **fast** | 41 | 0.914 | 1.000 | 1.000 | 0.810 |
| fast, listed only | 31 | 0.607 | 0.961 | 0.000 | 0.494 |

**Fresh repository, run once:** the last 15 qualifying commits of `more-itertools` (at `a49d0c5`),
fixed before the run, after the soundness fixes for imported fixtures and doctested documentation.
(`platformdirs` was tried first and dropped before any selection: its tests need a generated module.)

| `more-itertools`, 15 commits | Commits fully caught | 95% lower bound | Mean recall | Worst | Selected |
|---|---|---|---|---|---|
| **safe** | 15 | 0.796 | 1.000 | 1.000 | 0.219 |
| **fast** | 15 | 0.796 | 1.000 | 1.000 | 0.209 |
| fast, listed only | 15 | 0.796 | 1.000 | 1.000 | 0.106 |

Safe mode narrowed 12 of the 15. With the 41 above, safe and fast each catch 56 of 56 (lower bound
0.936), but the 41 include the top-up described above.

The lower bound is the Wilson score interval on the share of commits with every affected test
selected.

## Reading it

- **Most of fast mode's recall comes from `run_all`,** which it sets when changed code ran at import
  or collection. It narrowed the suite on 10 of the 41 commits (all 10 fully caught, too few for a
  tight bound). Running only its listed tests is not safe.
- **Safe mode saves no test time on click, flask or requests:** it selected everything on every
  commit, so there its recall of 1.00 says nothing about its narrowing. The guarantee and its limits are in the
  `test_impact` docstring.
- Fast mode blind spots: state cached across tests, session and module fixtures, subprocesses,
  test order, names looked up at run time.
- Flask commits older than the 8 here cannot record coverage with current dependencies (skipped).
- The fault measures "reaches a changed function", not "behaves differently".
- Four Python libraries is a small sample. `results.json` has every commit.
