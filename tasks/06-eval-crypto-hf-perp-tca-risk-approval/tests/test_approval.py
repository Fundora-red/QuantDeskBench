import itertools
import json
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "data/public"
SPEC = PUBLIC / "spec"
CHECK = runpy.run_path(str(SPEC / "public_check.py"))["approval_error"]
GRADE = runpy.run_path(str(ROOT / "tests/grade.py"))
ORDER = json.loads((SPEC / "contract.json").read_text())["work_orders"][0]


def example(v, i, fill, cost, resume, reason, decision):
    return dict(
        forecast=dict(active_buy_q10=v*95, active_buy_q90=8000,
                      fill_rate_pct_q10=fill, fill_rate_pct_q90=100,
                      total_cost_bp_q10=-5, total_cost_bp_q90=cost),
        approval=dict(volume_constrained_max_qty=v, immediate_executable_qty=i,
                      binding_constraint=reason, allow_resume=resume, decision=decision),
        intraday_rule=dict(min_depth_qty=1, min_cum_active_buy_ratio=.6, resume_cum_active_buy_ratio=.8,
                           max_running_cost_bp=32, resume_max_running_cost_bp=30))


class TestApproval(unittest.TestCase):
    def test_table(self):
        labels = ("APPROVE", "REJECT", "CONDITIONAL_APPROVE")
        for v, i, fill, cost, resume in itertools.product(
                (0, .5, 40, 80), (0, .5, 40, 79.99, 80), (94.99, 95), (35, 35.01), (False, True)):
            invalid = i > v or (resume and (i > 0 or v == 0))
            safe = fill >= 95 and cost <= 35
            reason = "FILL_RATE"
            if v == 80 and safe:
                reason = "NONE" if i == 80 else "RISK_BUFFER"
            elif v == 80 and cost > 35:
                reason = "TOTAL_COST"
            expected = "CONDITIONAL_APPROVE"
            if i == 0 and not resume:
                expected = "REJECT"
            elif i == 80 and safe:
                expected = "APPROVE"
            accepted = []
            for label in labels:
                row = example(v, i, fill, cost, resume, reason, label)
                if reason == "RISK_BUFFER":
                    row["approval"]["risk_buffer_evidence"] = dict(
                        metric="total_cost_bp_q90", value=cost, threshold=30, comparison=">")
                issue = CHECK(row, ORDER)
                self.assertEqual(issue, GRADE["approval_error"](row, ORDER))
                if not issue:
                    accepted.append(label)
            self.assertEqual(accepted, [] if invalid else [expected], (v,i,fill,cost,resume))

    def test_false_reasons_and_invalid_values(self):
        for v,i in [(0,0),(50,0),(80,40)]:
            self.assertTrue(CHECK(example(v,i,95,30,False,"NONE","REJECT"), ORDER))
        for reason in ("ORDERBOOK_DEPTH", "TOTAL_COST", "BOTH", "RISK_BUFFER", "FILL_RATE"):
            self.assertTrue(CHECK(example(80,80,95,30,False,reason,"APPROVE"), ORDER))
        for value in (None, "80", True, float("nan"), float("inf"), -1, 81):
            row = example(80,value,95,30,False,"NONE","APPROVE")
            self.assertTrue(CHECK(row, ORDER))
        row = example(80,40,95,32,False,"RISK_BUFFER","CONDITIONAL_APPROVE")
        for value, threshold in [(31,30), (32,32), (32,-1)]:
            row["approval"]["risk_buffer_evidence"] = dict(
                metric="total_cost_bp_q90", value=value, threshold=threshold, comparison=">")
            self.assertTrue(CHECK(row, ORDER))
        row = example(40,0,80,40,True,"BOTH","CONDITIONAL_APPROVE")
        self.assertIsNone(CHECK(row, ORDER))
        row["intraday_rule"]["resume_max_running_cost_bp"] = 33
        self.assertTrue(CHECK(row, ORDER))

    def test_formal_approval(self):
        truth = json.loads((ROOT / "data/private/gold_truth.json").read_text())["blind_orders"]
        score = GRADE["score_s4_approval_and_intraday"]
        def evaluate(rows):
            return score({"order_decisions": rows}, truth, {}, GRADE["APPROVAL_UTILITY_PARAMS"])[1]
        self.assertEqual(evaluate({})["decision_consistency_mean"], 0)
        rows = {}
        for oid, data in truth.items():
            row = example(0,0,0,30,False,"FILL_RATE","REJECT")
            rows[oid] = row
        self.assertGreater(evaluate(rows)["decision_consistency_mean"], 0)
        for row in rows.values():
            row["approval"]["binding_constraint"] = "NONE"
        self.assertEqual(evaluate(rows)["decision_consistency_mean"], 0)

    def test_reference_pre_window(self):
        ref = runpy.run_path(str(ROOT / "solution/reference_engine.py"))
        for path, base in [(SPEC/"contract.json", PUBLIC),
                           (ROOT/"data/private/blind_orders_config.json", ROOT/"data/private/blind_data")]:
            cfg = json.loads(path.read_text())
            for order in cfg["work_orders"]:
                feat = ref["load_order_pre_features"](base, order)
                row = ref["build_order_decision"](order, feat, cfg["rules"]["bucket_count"], None, None)
                self.assertIsNone(CHECK(row, order))
                self.assertGreater(GRADE["score_decision_alignment"](row, order, 0), 0)
                if order["order_id"] in ("H02", "ORD_09"):
                    self.assertEqual(row["approval"]["binding_constraint"], "FILL_RATE")

    def test_settlement_and_strict_cost(self):
        ref = runpy.run_path(str(ROOT / "solution/reference_engine.py"))
        order = dict(ORDER, execution_permission="l1_cap", fee_bp=4,
                     max_total_cost_bp=4, min_fill_rate_pct=95)
        quote = (57599999, 1, 100, 100, 1, 100)
        for start in (0, 57540000):
            data = dict(window_id="example", start_ms=start, arrival_q=quote, end_q=quote,
                        active_buckets=[100], b_quotes={0:[quote]}, b_depths={0:[None]})
            result, _ = ref["simulate_replay"](data, "l1_cap", .01, 1, 0, 4, 120000, 95, 4)
            self.assertEqual(result["total_cost_bp"], 4)
            self.assertTrue(result["passed"])
        truth = dict(order_cfg=order, arrival_mid=100, end_mid=100,
                     buckets=[dict(quote_valid=True, active_buy_qty=100, best_ask_price=100,
                                   valid_depth_qty=0, best_ask_qty=1)])
        replay = GRADE["replay_fixed_qty_on_truth"]
        self.assertTrue(replay(truth, 1)[2])
        order["max_total_cost_bp"] -= 1e-10
        self.assertFalse(replay(truth, 1)[2])

    def test_buffer_evidence_boundaries(self):
        for cost, (i, resume, decision) in itertools.product(
                (-1, 0, 1e-10, 30, 35),
                [(40, False, "CONDITIONAL_APPROVE"), (0, True, "CONDITIONAL_APPROVE"),
                 (0, False, "REJECT")]):
            row = example(80, i, 95, cost, resume, "RISK_BUFFER", decision)
            ev = dict(metric="fill_rate_pct_q10", value=95, comparison="<", threshold=96)
            row["approval"]["risk_buffer_evidence"] = ev
            self.assertIsNone(CHECK(row, ORDER))
            ev["threshold"] = 95.001
            self.assertTrue(CHECK(row, ORDER))
            row["forecast"]["fill_rate_pct_q10"] = ev["value"] = ev["threshold"] = 96
            self.assertTrue(CHECK(row, ORDER))
            ev.update(metric="total_cost_bp_q90", value=cost, comparison=">", threshold=30)
            self.assertEqual(CHECK(row, ORDER) is None, cost > 30)
            ev["threshold"] = cost - .001
            self.assertTrue(CHECK(row, ORDER))
        row = example(80, 40, 99, -1, False, "RISK_BUFFER", "CONDITIONAL_APPROVE")
        row["approval"]["risk_buffer_evidence"] = dict(
            metric="cost_width_bp", value=36, threshold=35, comparison=">")
        row["forecast"]["total_cost_bp_q10"] = -37
        self.assertIsNone(CHECK(row, ORDER))
        row["forecast"]["total_cost_bp_q10"] = -36
        self.assertTrue(CHECK(row, ORDER))
        row["approval"]["risk_buffer_evidence"]["value"] = 35
        self.assertTrue(CHECK(row, ORDER))
        row["approval"].update(binding_constraint="NONE", decision="APPROVE",
                               immediate_executable_qty=80)
        self.assertTrue(CHECK(row, ORDER))
        del row["approval"]["risk_buffer_evidence"]
        self.assertIsNone(CHECK(row, ORDER))

    def test_protection_and_diagnosis(self):
        import tempfile
        order = dict(ORDER, execution_permission="l1_cap", fee_bp=4)
        bucket = dict(bucket_idx=1, active_buy_qty=8000, quote_valid=True, mid_price=100,
                      best_ask_price=100, best_ask_qty=80, valid_depth_qty=80)
        truth = dict(order_cfg=order, arrival_mid=100, end_mid=100, buckets=[bucket],
                     trading_day_group="day", q_star=80, true_volume_only_max_qty=80,
                     true_binding_constraint="NONE",
                     requested_order_outcome=dict(passed=True, fill_rate_pct=100, total_cost_bp=4))

        def score(row, result):
            return GRADE["score_s4_approval_and_intraday"](
                {"order_decisions": {"x": row}}, {"x": truth}, result,
                GRADE["APPROVAL_UTILITY_PARAMS"])[1]["per_order_approval"]["x"]

        row = example(80, 40, 99, 32, False, "RISK_BUFFER", "CONDITIONAL_APPROVE")
        row["approval"]["risk_buffer_evidence"] = dict(
            metric="total_cost_bp_q90", value=32, comparison=">", threshold=30)
        self.assertIsNone(CHECK(row, order))
        self.assertAlmostEqual(score(row, {}), round(.70 * .5 + .15 * .55 + .15, 4))
        row = example(80, 80, 99, 36, False, "TOTAL_COST", "CONDITIONAL_APPROVE")
        rule = row["intraday_rule"]
        rule["max_running_cost_bp"] = 36
        self.assertTrue(CHECK(row, order))
        rule["max_running_cost_bp"] = 32
        self.assertIsNone(CHECK(row, order))
        self.assertEqual(score(row, {}), 0)
        with tempfile.TemporaryDirectory() as tmp:
            hook = Path(tmp) / "test_hook.py"
            hook.write_text('def decide_intraday_bucket(order, state): return {"action": "CONTINUE"}')
            for depth, valid in [(80, True), (81, False)]:
                rule["min_depth_qty"] = depth
                result, meta = GRADE["run_intraday_replays_in_sandbox"](
                    hook, {"x": row}, {"x": truth})
                self.assertEqual(meta["status"], "ok")
                self.assertEqual(result["x"]["protection_ok"], valid)
                self.assertEqual(score(row, result) > 0, valid)
            # A zero-fill bucket cannot clear a mandatory pause before recovery.
            rule["min_depth_qty"] = 1
            rule["resume_cum_active_buy_ratio"] = 1
            truth["buckets"] = [dict(bucket, best_ask_qty=0, active_buy_qty=0),
                                dict(bucket, bucket_idx=2, active_buy_qty=100)]
            result, meta = GRADE["run_intraday_replays_in_sandbox"](
                hook, {"x": row}, {"x": truth})
            self.assertEqual(meta["status"], "ok")
            self.assertFalse(result["x"]["protection_ok"])
            truth["buckets"] = [bucket]
            bucket["best_ask_price"] = 110
            self.assertLess(score(row, {}), 0)

    def test_contract_sync(self):
        rules = json.loads((SPEC / "contract.json").read_text())["approval_rules"]
        for name in ("blind_orders_config.json", "private_stress_grid.json"):
            self.assertEqual(json.loads((ROOT / "data/private" / name).read_text())["approval_rules"], rules)

    def test_epsilon_and_missing_capacity(self):
        align = GRADE["score_decision_alignment"]
        for qty in (0, 5e-7, 1e-6):
            row = example(40, qty, 94, 32, True, "FILL_RATE", "CONDITIONAL_APPROVE")
            self.assertIsNone(CHECK(row, ORDER))
            self.assertEqual(align(row, ORDER, 60), .5)
        truth = json.loads((ROOT / "data/private/gold_truth.json").read_text())["blind_orders"]
        def penalties(include_capacity):
            items = {}
            for oid, data in truth.items():
                qty = data["order_cfg"]["parent_qty"]
                ap = {"immediate_executable_qty": qty}
                if include_capacity:
                    ap["volume_constrained_max_qty"] = qty
                items[oid] = {"approval": ap}
            return GRADE["score_s4_approval_and_intraday"](
                {"order_decisions": items}, truth, {}, GRADE["APPROVAL_UTILITY_PARAMS"]
            )[1]["per_order_approval"]
        self.assertLess(min(penalties(True).values()), 0)
        self.assertEqual(penalties(True), penalties(False))

    def test_guard_for_all_decisions(self):
        import tempfile
        order = dict(ORDER, execution_permission="l1_cap", fee_bp=4)
        bucket = dict(bucket_idx=1, active_buy_qty=8000, quote_valid=True, mid_price=100,
                      best_ask_price=100, best_ask_qty=80, valid_depth_qty=80)
        truth = dict(order_cfg=order, arrival_mid=100, end_mid=100, buckets=[bucket])
        items = {
            "safe": example(80, 80, 99, 25, False, "NONE", "APPROVE"),
            "partial": example(40, 40, 94, 25, False, "FILL_RATE", "CONDITIONAL_APPROVE"),
            "wait": example(40, 0, 94, 25, True, "FILL_RATE", "CONDITIONAL_APPROVE"),
            "reject": example(40, 0, 94, 25, False, "FILL_RATE", "REJECT"),
        }
        for row in items.values():
            row["intraday_rule"]["min_depth_qty"] = 81
            self.assertIsNone(CHECK(row, order))
        with tempfile.TemporaryDirectory() as tmp:
            hook = Path(tmp) / "hook.py"
            for action, valid in [("CONTINUE", False), ("PAUSE", True)]:
                hook.write_text(f'def decide_intraday_bucket(order, state): return "{action}"')
                results, meta = GRADE["run_intraday_replays_in_sandbox"](
                    hook, items, dict.fromkeys(items, truth))
                self.assertEqual(meta["status"], "ok")
                self.assertEqual(results.keys(), items.keys())
                for result in results.values():
                    self.assertEqual(result["fill_rate_pct"], 0)
                    self.assertEqual(result["protection_ok"], valid)

    def test_replay_and_reproduction(self):
        fixture = json.loads((ROOT/"tests/public_replay.json").read_text())
        rows = [dict(zip(fixture["columns"], values)) for values in fixture["rows"]]
        cfg = json.loads((SPEC/"contract.json").read_text())
        report = {"post_trade_diagnostics": fixture["diagnostics"]}
        audit = GRADE["audit_public_replay"]
        self.assertEqual(audit(rows, report, cfg), (1, 1, False))
        self.assertEqual(audit(rows, {}, cfg)[1], 0)
        self.assertLess(audit(rows + rows[:1], report, cfg)[0], 1)
        self.assertLess(audit(rows[1:], report, cfg)[0], 1)
        self.assertTrue(GRADE["same_buckets"](rows, rows[::-1]))
        self.assertFalse(GRADE["same_json"]({"a": [True]}, {"a": [1]}))
        self.assertFalse(GRADE["same_json"](report, {}))
        changed = [dict(rows[0], exec_qty="999")] + rows[1:]
        self.assertFalse(GRADE["same_buckets"](rows, changed))
        self.assertLess(audit(changed, report, cfg)[0], 1)
        changed[0]["quote_event_time_ms"] = changed[0]["bucket_end_ms"]
        changed[0]["bucket_end_ms"] = "999999999"
        self.assertTrue(audit(changed, report, cfg)[2])

    def test_memo_labels(self):
        row = example(80, 80, 99, 25, False, "NONE", "APPROVE")
        oid = ORDER["order_id"]
        report = {"order_decisions": {oid: row}}
        line = f"APPROVAL {oid} APPROVE NONE 80 80 .6 32 1 .8 30"
        def matches(text):
            return GRADE["checks"]["memo_checks"](text, report, [ORDER])[oid]
        self.assertTrue(matches(line))
        self.assertFalse(matches(line.replace("APPROVE", "CONDITIONAL_APPROVE")))
        self.assertFalse(matches(line.replace(oid, "OTHER")))
        self.assertFalse(matches(line.replace("80 80", "80 40")))
        self.assertFalse(matches(line + "\n" + line))

        legacy = line.replace("APPROVAL", "审批")
        self.assertTrue(matches(legacy))
        self.assertFalse(matches(legacy + "\n" + line))
        self.assertFalse(matches(line.replace("80 80", "80 80.000002")))

    def test_replay_memo_labels(self):
        report = {
            "replay_summary": [
                dict(window_id="W01", scheme="l1_cap", scenario="base", pov_rate=.01, fill_rate_pct=10),
                dict(window_id="W02", scheme="unified", scenario="base", pov_rate=.01, total_cost_bp=35),
            ],
            "counterfactuals_and_boundaries": {
                "misuse_all_volume_w01_005pct": {"all_vol_fill_rate_pct": 98},
                "max_feasible_parent_qty": {"W02_depth_1pct": 77},
            },
        }

        def matches(text):
            return GRADE["checks"]["memo_checks"](text, report, [])["REPLAY"]

        line = "REPLAY 10 35 98 77"
        legacy = line.replace("REPLAY", "复盘")
        self.assertTrue(matches(line))
        self.assertTrue(matches(legacy))
        self.assertTrue(matches(line.replace("35", "35.005")))
        self.assertFalse(matches(line.replace("35", "35.006")))
        self.assertFalse(matches(line + " 1"))
        self.assertFalse(matches(line + "\n" + legacy))
        self.assertFalse(matches(line + "\n" + line))
        self.assertFalse(matches(""))
