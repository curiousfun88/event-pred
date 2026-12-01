"""
a17_purge_table.py

AMENDMENT A17, ONE TABLE: what purging the 2026 walk-forward folds removed and what it changed, per test month.

For each fold 2026-04..08 (runs/tune_gbm/features.npz, G2-W3's recipe: every month before the test month), this
refits G2 (tune_gbm.GRID[0], the model and settings used everywhere) three ways and scores each with A15's offline
score (pessimistic fills, post if predicted net > 1c):
  unpurged : every row quoted before the test month (the folds before A17)
  purged   : minus the training rows of events that also have rows in the test month (tune_gbm.fold, A17)
  placebo  : minus the same NUMBER of rows, drawn at random from the month before the test month, seeds 0..4
             (A17's placebo: does removing that many rows move the result by itself?)
It also reports the shared events, their share of the test rows and the training rows removed.

The unpurged and purged returns must equal the recorded L9 window selection (W3) before and after A17
(git e4f8c82~1 and e4f8c82, results/live/l9_window_selection.json): the fits are deterministic, so this run
reproduces them and the placebo is the only new computation.

Output: results/live/a17_purge_table.json (log: logs/v2_forecast/a17_purge_table.log). Offline, descriptive,
selects nothing.

USAGE (from repo root):
    .venv/bin/python stg_infra/examples/a17_purge_table.py --self-test
    .venv/bin/python stg_infra/examples/a17_purge_table.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

_THIS = Path(__file__).resolve().parent
_REPO = _THIS.parents[1]
sys.path.insert(0, str(_REPO / "stg_infra"))
sys.path.insert(0, str(_THIS))

OUT = _REPO / "results/live/a17_purge_table.json"
PARTIAL = _REPO / "runs/tune_gbm/a17_partial.json"     # finished fits, so an interrupted run resumes
SEEDS = [0, 1, 2, 3, 4]


def prev_month(m: str) -> str:
    y, mo = map(int, m.split("-"))
    return f"{y - 1}-12" if mo == 1 else f"{y}-{mo - 1:02d}"


def masks(month, event, test_month, seed=None):
    """Returns (unpurged, purged, placebo-or-None, test, shared events). The placebo drops as many rows as the purge,
    at random from the month before the test month, keeping every other unpurged training row."""
    month, event = np.asarray(month), np.asarray(event)
    te = month == test_month
    unp = month < test_month
    shared = np.intersect1d(np.unique(event[te]), np.unique(event[unp]))
    pur = unp & ~np.isin(event, shared)
    plc = None
    if seed is not None:
        n = int(unp.sum() - pur.sum())
        pool = np.flatnonzero(month == prev_month(test_month))
        drop = np.random.default_rng(seed).choice(pool, size=n, replace=False)
        plc = unp.copy()
        plc[drop] = False
    return unp, pur, plc, te, shared


def run():
    import tune_gbm as tg
    D = tg.load()
    cat_col = list(D["feats"]).index("cat_i")
    done = json.loads(PARTIAL.read_text()) if PARTIAL.exists() else {}
    folds = []
    for tm in tg.TEST_MONTHS:
        unp, pur, _, te, shared = masks(D["month"], D["event"], tm)
        row = {"fold": tm, "shared_events": int(len(shared)),
               "shared_test_row_pct": float(100 * np.isin(D["event"][te], shared).mean()),
               "train_rows_unpurged": int(unp.sum()), "train_rows_removed": int(unp.sum() - pur.sum())}
        variants = [("unpurged", unp), ("purged", pur)] + \
                   [(f"placebo_{s}", masks(D["month"], D["event"], tm, s)[2]) for s in SEEDS]
        for name, tr in variants:
            key = f"{tm}|{name}"
            if key not in done:
                pred, _ = tg.fit_predict(tg.GRID[0], D["X"][tr], D["y"][tr], np.ones(int(tr.sum())), cat_col,
                                         D["X"][te], D["month"][tr])
                done[key] = tg.score(pred, D["net_c"][te], D["capital_c"][te], D["qty"][te])
                PARTIAL.write_text(json.dumps(done, indent=1, default=float))
            row[name] = done[key]
            print(json.dumps({"fold": tm, "variant": name, "ret": round(done[key]["ret"], 3),
                              "kept": done[key]["kept"]}), flush=True)
        plc = [row[f"placebo_{s}"]["ret"] - row["unpurged"]["ret"] for s in SEEDS]
        row["purge_change"] = row["purged"]["ret"] - row["unpurged"]["ret"]
        row["placebo_change"] = {"min": min(plc), "max": max(plc), "mean": float(np.mean(plc))}
        folds.append(row)
    summ = {k: float(np.mean([f[k]["ret"] for f in folds])) for k in ("unpurged", "purged")}
    allp = [f[f"placebo_{s}"]["ret"] - f["unpurged"]["ret"] for f in folds for s in SEEDS]
    res = {"amendment": "A17", "folds": folds, "mean_ret": summ,
           "placebo_change_all": {"min": min(allp), "max": max(allp), "mean": float(np.mean(allp))},
           "placebo_every_month_positive": all(f[f"placebo_{s}"]["ret"] > 0 for f in folds for s in SEEDS)}
    OUT.write_text(json.dumps(res, indent=1, default=float))
    print("\n  fold     shared  rows%  removed  unpurged  purged  change   placebo change (5 seeds)")
    for f in folds:
        p = f["placebo_change"]
        print(f"  {f['fold']}  {f['shared_events']:5d}  {f['shared_test_row_pct']:5.2f}  {f['train_rows_removed']:7d}"
              f"  {f['unpurged']['ret']:+8.2f}  {f['purged']['ret']:+6.2f}  {f['purge_change']:+6.2f}"
              f"   {p['min']:+.2f} to {p['max']:+.2f} (mean {p['mean']:+.2f})")
    print(f"  mean unpurged {summ['unpurged']:+.2f}  purged {summ['purged']:+.2f}  placebo change "
          f"{res['placebo_change_all']['min']:+.2f} to {res['placebo_change_all']['max']:+.2f}"
          f" (mean {res['placebo_change_all']['mean']:+.2f}); placebo positive every month: "
          f"{res['placebo_every_month_positive']}")
    print(f"wrote {OUT}")


def self_test() -> bool:
    ok = True

    def check(msg, c):
        nonlocal ok
        ok &= bool(c)
        print(f"  [{'PASS' if c else 'FAIL'}] {msg}")
    print("SELF-TEST")
    month = np.array(["2026-02"] * 4 + ["2026-03"] * 6 + ["2026-04"] * 5)
    event = np.array(["a", "b", "c", "d", "e", "f", "g", "x", "x", "y", "x", "y", "z", "z", "z"])
    unp, pur, plc, te, shared = masks(month, event, "2026-04", seed=0)
    check("unpurged = every row before the test month", unp.sum() == 10 and not unp[te].any())
    check("shared events are those on both sides", list(shared) == ["x", "y"])
    check("purged drops exactly the shared events' training rows", unp.sum() - pur.sum() == 3
          and not np.isin(event[pur], ["x", "y"]).any())
    check("placebo drops the same number of rows", unp.sum() - plc.sum() == 3)
    check("placebo drops only rows of the month before", (month[unp & ~plc] == "2026-03").all())
    check("placebo never touches the test month", not plc[te].any())
    check("placebo depends on the seed", any((masks(month, event, "2026-04", s)[2] != plc).any() for s in range(1, 6)))
    check("prev_month across a year", prev_month("2026-01") == "2025-12" and prev_month("2026-05") == "2026-04")
    print("PASS" if ok else "FAIL")
    return ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        sys.exit(0 if self_test() else 1)
    run()
