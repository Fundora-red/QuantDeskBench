"""Structural checks shared by the public checker and isolated verifier."""
import math

RULE_FIELDS = ("min_cum_active_buy_ratio", "max_running_cost_bp", "min_depth_qty",
               "resume_cum_active_buy_ratio", "resume_max_running_cost_bp")


def bucket_key(row):
    return (row["window_id"], row["scheme"], float(row["pov_rate"]),
            row["scenario"], int(row["bucket_idx"]))


def expected_buckets(config):
    rules = config["rules"]
    return {
        (window["window_id"], scheme, float(rate), scenario["id"], i):
        (window["start_ms"] + rules["bucket_ms"] * i, scenario["delay_ms"])
        for window in config["replay_windows"] for scheme in config["schemes"]
        for rate in rules["pov_rates"] for scenario in config["scenarios"]
        for i in range(1, rules["bucket_count"] + 1)
    }


def memo_checks(text, report, orders):
    lines = [line.split() for line in text.splitlines() if line.strip()]
    # Normalize legacy prefixes before counting records across both languages.
    aliases = {"审批": "APPROVAL", "复盘": "REPLAY"}
    for line in lines:
        line[0] = aliases.get(line[0], line[0])
    result = {}
    for order in orders:
        oid = order["order_id"]
        matches = [line for line in lines if line[:2] == ["APPROVAL", oid]]
        result[oid] = False
        try:
            line, = matches
            item = report["order_decisions"][oid]
            ap = item["approval"]
            expected = [ap["volume_constrained_max_qty"], ap["immediate_executable_qty"],
                        *(item["intraday_rule"][key] for key in RULE_FIELDS)]
            result[oid] = (line[2:4] == [ap["decision"], ap["binding_constraint"]]
                           and len(line) == 11 and all(
                               abs(float(x) - y) <= 1e-6 for x, y in zip(line[4:], expected)))
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    result["REPLAY"] = False
    try:
        line, = [line for line in lines if line[:1] == ["REPLAY"]]
        rows = {(r["window_id"], r["scheme"]): r for r in report["replay_summary"]
                if r["scenario"] == "base" and r["pov_rate"] == 0.01}
        cb = report["counterfactuals_and_boundaries"]
        expected = [rows["W01", "l1_cap"]["fill_rate_pct"],
                    rows["W02", "unified"]["total_cost_bp"],
                    cb["misuse_all_volume_w01_005pct"]["all_vol_fill_rate_pct"],
                    cb["max_feasible_parent_qty"]["W02_depth_1pct"]]
        result["REPLAY"] = (len(line) == 5 and all(
            math.isclose(float(x), y, rel_tol=0, abs_tol=0.005001)
            for x, y in zip(line[1:], expected)))
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return result
