"""Diagnostics sliced from one public continuous ledger; never rerun the policy."""
from scoring import summarize


def summarize_periods(days):
    if not days:
        return {}
    def report(rows):
        result = summarize(rows)
        result["metrics"].update(days_scored=len(rows), first_scored_date=rows[0]["date"],
                                 last_scored_date=rows[-1]["date"])
        return result
    subperiods = {}
    for idx in range(0, len(days), 60):
        chunk = days[idx:idx + 60]
        if len(chunk) >= 2:
            subperiods[f"P{idx // 60 + 1}"] = report(chunk)
    folds = {}
    fold_1 = [row for row in days if 325 <= row["date"] <= 566]
    fold_2 = [row for row in days if 567 <= row["date"] <= 808]
    if len(fold_1) >= 2:
        folds["fold_1"] = report(fold_1)
    if len(fold_2) >= 2:
        folds["fold_2"] = report(fold_2)
    recent = days[-120:]
    return {
        "subperiods": subperiods,
        "folds": folds,
        "recent_120d": report(recent) if len(recent) >= 2 else None,
        "recent_120d_start": recent[0]["date"] if recent else None,
        "semantics": "Same continuous positions; reset relative NAV only for each diagnostic slice. No period-score aggregation.",
    }
