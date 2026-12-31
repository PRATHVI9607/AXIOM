<!-- Why the GNN was removed, its measured numbers, and how to build the CVE-fix dataset. -->
# CVE-fix dataset and the removed GNN

**The experimental GNN was removed: on held-out repos it scored ROC-AUC 0.673 against 0.706 for the
calibrated rule score, and did not beat logistic regression on the same features (0.717).** The
difference from the rules has a 95% interval that includes 0 (it is not shown to be worse, and
nothing shows it is better); against logistic regression with neighbour means it is worse. It also
needed torch and a training pipeline. The code is in git history.

## Read these numbers with care

- They come from the first dataset build (parser and 47 features of commit 4074752, 656 repos,
  2,147,375 functions, 5,549 positives). The split was by repo name only; repos that share an
  advisory could land in different splits. They have not been re-run.
- All scorers are weak. The rule score's AUC mostly measures the size term: 0.706, against 0.704
  for function size alone.
- The eval-corpus comparison (rule PR-AUC 0.437, GNN 0.214) is in-sample for the rules, which were
  tuned on that corpus.
- Labels are noisy: fix commits also touch harmless functions.

## Held-out test (base rate 0.0036)

| model | ROC-AUC | PR-AUC | per-graph AUC | P@100 | P@500 | P@1000 | precision* | recall* |
|---|---|---|---|---|---|---|---|---|
| rule | 0.7057 | 0.0110 | 0.7490 | 0.0100 | 0.0303 | 0.0380 | 0.0325 | 0.0604 |
| size only | 0.7039 | 0.0088 | 0.7620 | 0.0300 | 0.0240 | 0.0171 | 0.0172 | 0.0319 |
| logreg | 0.7093 | 0.0105 | 0.7537 | 0.0600 | 0.0280 | 0.0220 | 0.0206 | 0.0382 |
| logreg+nbrs | 0.7173 | 0.0110 | 0.7551 | 0.0600 | 0.0280 | 0.0220 | 0.0225 | 0.0418 |
| gnn no edges | 0.7037 | 0.0100 | 0.7519 | 0.0700 | 0.0240 | 0.0210 | 0.0225 | 0.0418 |
| gnn | 0.6725 | 0.0079 | 0.7248 | 0.0200 | 0.0220 | 0.0170 | 0.0191 | 0.0356 |

\* each scorer flags as many functions as the rule gate (risk >= 0.7) does: 2,091.

### 95% intervals (500 bootstrap rounds over test repos)

| | ROC-AUC | PR-AUC | P@100 | P@500 | P@1000 |
|---|---|---|---|---|---|
| rule | [+0.6683, +0.7450] | [+0.0071, +0.0180] | [+0.0000, +0.0800] | [+0.0140, +0.0552] | [+0.0165, +0.0604] |
| size only | [+0.6633, +0.7418] | [+0.0055, +0.0160] | [+0.0000, +0.0700] | [+0.0100, +0.0467] | [+0.0080, +0.0369] |
| logreg | [+0.6675, +0.7611] | [+0.0073, +0.0157] | [+0.0100, +0.0800] | [+0.0140, +0.0490] | [+0.0120, +0.0370] |
| logreg+nbrs | [+0.6734, +0.7711] | [+0.0079, +0.0162] | [+0.0100, +0.1000] | [+0.0140, +0.0520] | [+0.0120, +0.0380] |
| gnn no edges | [+0.6593, +0.7602] | [+0.0072, +0.0148] | [+0.0100, +0.0900] | [+0.0100, +0.0520] | [+0.0110, +0.0345] |
| gnn | [+0.6056, +0.7532] | [+0.0058, +0.0112] | [+0.0000, +0.0500] | [+0.0060, +0.0360] | [+0.0080, +0.0310] |

Paired differences, `gnn` minus the other scorer:

| | ROC-AUC | PR-AUC | P@100 | P@500 | P@1000 |
|---|---|---|---|---|---|
| gnn - rule | [-0.0995, +0.0356] | [-0.0083, +0.0006] | [-0.0600, +0.0400] | [-0.0340, +0.0090] | [-0.0441, +0.0043] |
| gnn - size only | [-0.1101, +0.0495] | [-0.0067, +0.0026] | [-0.0600, +0.0300] | [-0.0260, +0.0170] | [-0.0170, +0.0180] |
| gnn - logreg | [-0.0771, +0.0061] | [-0.0052, -0.0003] | [-0.0800, +0.0152] | [-0.0280, +0.0020] | [-0.0170, +0.0090] |
| gnn - logreg+nbrs | [-0.0797, -0.0072] | [-0.0057, -0.0009] | [-0.0800, +0.0100] | [-0.0320, +0.0040] | [-0.0175, +0.0085] |
| gnn - gnn no edges | [-0.0710, +0.0118] | [-0.0045, -0.0000] | [-0.0700, +0.0100] | [-0.0320, +0.0060] | [-0.0160, +0.0095] |

## Rebuild the dataset

`scripts/build_cve_dataset.py` stays, for evaluating the rules. The commit list comes from
[OSV.dev](https://osv.dev) data dumps (`PyPI/all.zip`, `npm/all.zip`): `fixed` commits of GIT
ranges on github.com, else `github.com/<repo>/commit/<sha>` references.

```bash
python -I scripts/build_cve_dataset.py --repos 400 --commits 4 --jobs 6
```

It writes one JSON per repo (commit, advisories, CWEs, counts) to `<tmp>/axiom-cve/samples` and a
combined `manifest.json` beside it. The filters are listed in the script's docstring. It never
checks out or runs repository code. OSV changes daily, so a later dump gives a different dataset.
Cap heavy runs, for example
`systemd-run --user --scope -p MemoryMax=3G -p MemorySwapMax=1G <command>`.

[`manifest.json`](manifest.json) here is the record of the run above: every sample, the recipe and
all results.
