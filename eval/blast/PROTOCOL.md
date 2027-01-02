# Blast radius against injected faults: protocol

Written and committed before the first run on the held-out repositories.

**Question.** When a function starts failing, does AXIOM's blast radius name the functions that fail
with it?

**Truth (does not use AXIOM).** Each repository's own test suite runs once to record which functions
each test executes. Then, per target function, up to 12 of the tests that execute it run again while
the target raises an exception on entry (`fault_plugin.py`, `sys.monitoring`, no source edits). A
function *broke* if that exception, or one raised because of it, leaves the function. Not counted:
a function that handles the failure, a context-manager generator the failure was only thrown into,
and functions above a frame of the test suite, because only the tests connect those to the target.

**Targets.** 60 per repository, drawn with seed 20270101 from the non-test functions that the suite
executes. Targets that time out or are not reached again are reported as skipped.

**Repositories.** Development: `click` and `requests`, since 3.2.1 also `flask`, `jinja`,
`marshmallow` and `werkzeug`, and since 3.3.0 also `rich`, `starlette`, `lark`, `kombu` and
`tornado` (their misses may be read and fixed). Held out: `networkx`, `beets`, `jsonschema` and
`paramiko`, at the commits in `results.json`. Only totals of the held-out runs may be read until work on the predictor
is finished; whoever reads the rows of one turns it into a development repository.

`rich` was held out for 3.2.0 and 3.2.1. A row of its results was read after 3.2.1, so it moved to
development. `scrapy` was to take its place, but its suite does not finish within the 15 minutes
allowed, so it gave no result. `jsonschema` and `paramiko` were chosen instead, and this was
committed before any result on them was seen. The pooled numbers of 3.3.0 are therefore not
comparable with the published ones of 3.2.1; `results.json` gives 3.2.1 on the new set as `before`,
with the same targets and runs.

**Measures**, pooled over callers, with a 95% bootstrap interval over targets:
- recall: broken functions that AXIOM lists / broken functions;
- observed precision: listed functions that broke / listed functions that the same tests executed.
  A listed caller that ran but did not reach the target in these tests counts as wrong, so this is a
  lower bound.

Reported for the full list, for the default top 10, and for a baseline that follows callers by bare
name as a text search would.

**Goal.** Recall and observed precision of the full list: lower interval end at least 0.85 on the
held-out repositories pooled. Fewer than 30 broken callers in a repository: INSUFFICIENT. A missed
goal is published as not reached.

**Limits.** Python only. A wrong return value instead of an exception, and callers that no test
executes, are not measured.

## With recorded calls (since 3.4.0)

Written and committed before the first run of this mode on the held-out repositories.

**Question.** How much does `axiom record` (the calls seen while the project's tests run) help on
failures that the recorded tests did not show?

**No shared tests.** The recording and the truth must not come from the same tests, or the recording
would contain the answer. The test files are put in an order drawn with seed 20270101. Every second
file is recorded with the code behind `axiom record`; the targets are drawn from what the *other*
files run, and the faults are injected only under those. A function that both halves run is still
known from its use in the recorded half: that is what a recording is for.

**Comparison.** The blast radius without the recording, on the same graph, targets and fault runs
(`axiom_static`). These numbers are not comparable with the ones above, whose targets and tests are
drawn from the whole suite.

**Repositories, targets, measures, goal and limits** are as above. The rule that a caller is ruled out
after three shared tests was chosen on the development repositories. Rows of the held-out runs may not
be read.

**Limits.** Python 3.12 or newer, pytest. Halves of one suite resemble each other more than a suite
resembles production, so the gain for a project with few or narrow tests will be smaller.

**Run notes.** Totals are in `recorded.json`, without rows. The first two runs on `beets` were not
valid and were repeated: one stopped at a pytest option that `beets` refuses, and in the other the
tests ran in parallel worker processes, where 58 of 60 faults were never reached. The valid run uses
`-n0`, as the runs without a recording do. Recorder and predictor did not change in between.

## Every caller gets its turn (since 3.5.0)

Written and committed before the first held-out run of this version.

**The flaw.** A failure ends its test. A function that would have called the target later in that
test therefore never ran, and was counted as "listed, but did not break". On six development projects
this was so for 1006 of the 1544 callers that counted as wrong.

**The fix.** The fault runs of a target are repeated. A further run lets the target work while every
project function above it on the stack was already there at an earlier failure. It fails at the first
call with a new one, and from then on until the test ends. The rounds stop when no new function
appears, or after 12 (`not_all_tried`, reported). A function broke if it did in any round. The first
round is the old measurement. No function is left out of the count: one that ran and was never above
the target, or was and coped, still counts as wrong when it is listed. A function that broke also
counts as one that ran, which the old precision missed for a few.

The truth grows by this, so recall is measured against more callers than before.

**One run for both numbers.** The blast radius from the source alone is now read from the same run
(`axiom_static`) instead of a separate one. `recorded.json` replaces `results.json`.

**Comparison with 3.4.0.** Its recorder and predictor are scored on the same targets and truth
(`before`), so that a better measurement is not taken for a better product.

**What stays.** Repositories, seed, 60 targets, up to 12 tests, the split into halves, the goal and
the limits. Numbers published before 3.5.0 are not comparable with the new ones.
