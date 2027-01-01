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

**Repositories.** Development: `click` and `requests`, and since 3.2.1 also `flask`, `jinja`,
`marshmallow` and `werkzeug` (their misses may be read and fixed). Held out: `rich`,
`networkx`, `beets`, at the commits in `results.json`. Only totals of the held-out runs may be read
until work on the predictor is finished; whoever reads the rows of one turns it into a development
repository.

The held-out repositories were measured for 3.2.0 and again for 3.2.1, with the same targets. Between
the two runs only the totals were known.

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
