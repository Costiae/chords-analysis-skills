"""Count useful and harmful chord changes against timestamped reference labels."""
import argparse
from pathlib import Path

from importlib import import_module

from review_auto import identity
from review_publish import read, write


def evaluate(reference, baseline, reviewed):
    # Ref windows can be sparse. Only score annotated time.
    divisions = sorted({row[k] for rows in (reference, baseline, reviewed)
                        for row in rows for k in ("start", "end")})
    totals = dict.fromkeys(("annotated_seconds", "correct_before_seconds", "correct_after_seconds",
                            "fixed_seconds", "broken_seconds", "changed_seconds",
                            "recovered_missing_seconds", "false_fill_seconds"), 0.)
    cursors = [0, 0, 0]
    for a, b in zip(divisions, divisions[1:]):
        current = []
        for index, rows in enumerate((reference, baseline, reviewed)):
            i = cursors[index]
            while i < len(rows) and rows[i]["end"] <= a:
                i += 1
            cursors[index] = i
            current.append(rows[i]["label"] if i < len(rows) and rows[i]["start"] <= a < rows[i]["end"] else None)
        truth, old, new = current
        if truth is None:
            continue
        canonical = [("N",) if label == "N" or label is None else (identity(label) or (label,))
                     for label in current]
        target, before, after = canonical
        span = b - a
        totals["annotated_seconds"] += span
        totals["correct_before_seconds"] += span * (target == before)
        totals["correct_after_seconds"] += span * (target == after)
        totals["fixed_seconds"] += span * (target != before and target == after)
        totals["broken_seconds"] += span * (target == before and target != after)
        totals["changed_seconds"] += span * (before != after)
        totals["recovered_missing_seconds"] += span * (before == ("N",) and target != before and target == after)
        totals["false_fill_seconds"] += span * (target == ("N",) and before == target and after != target)
    return {k: round(value, 6) for k, value in totals.items()}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("reference", type=Path, help="Reference LAB (start/end/label)")
    ap.add_argument("before", type=Path, help="Baseline .chords.json")
    ap.add_argument("after", type=Path, help="Review .chords.json")
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    starts, ends, labels = import_module("05_eval").load_lab(args.reference)
    reference = [{"start": a, "end": b, "label": label} for a, b, label in zip(starts, ends, labels)]
    write(args.output, evaluate(reference, read(args.before)["chords"], read(args.after)["chords"]))
