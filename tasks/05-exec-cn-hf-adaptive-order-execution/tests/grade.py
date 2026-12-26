#!/usr/bin/env python3
"""Authoritative trusted verifier for Level-2 Harbor tasks (Adaptive TWAP).

Enforces:
  1. SHA256 integrity verification of all sealed public and private canonical files.
  2. Sandbox preflight separation (infrastructure faults -> exit 2, reward=null).
  3. Isolated chroot/seccomp training rebuild verification whenever weights.json is present.
  4. Strictly step-by-step causal observation delivery with per-episode state & filesystem reset.
  5. Deterministic continuous [0, 1] reward and component breakdown.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

THIS_DIR = Path(__file__).resolve().parent
for extra in (THIS_DIR, THIS_DIR / "tools", Path("/opt/level2"), Path("/tests/tools")):
    if extra.is_dir() and str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from level2_core import load_canonical_day
from sandbox import InfrastructureError, InvalidSubmission, SandboxSession, validate_submission, verify_training_rebuild
from task3_core import DEFAULT_SIM_PARAMS, score_task3, simulate_parent_execution


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _verify_seals(tests_dir, scoring_cfg, split="test", *, root=Path("/")):
    # Both roles use the same read-only public files as the training chroot.
    train = root / "sandbox/public_train"
    validation = root / "sandbox/public_validation"
    root_map = {"train": train, "validation": validation}
    if split == "validation":
        context = json.loads((root / "validation_context.json").read_text())
        files = context["files"]
    else:
        private = tests_dir / "private_data"
        seals = json.loads((private / "seals.json").read_text())
        if seals.get("status") != "user_frozen":
            raise InfrastructureError("Dataset is not frozen")
        scoring_cfg["snapshot"] = seals["snapshot"]
        inventory = private / "private_inventory.json"
        frozen = private / "frozen_context.json"
        if (_sha256(inventory) != seals["private_inventory_sha256"]
                or _sha256(frozen) != seals["frozen_context_sha256"]):
            raise InfrastructureError("Private inventory or frozen context mismatch")
        files = json.loads(inventory.read_text())["files"]
        context = json.loads(frozen.read_text())
        root_map["test"] = private / "test"

    for name, folder in root_map.items():
        expected = {item["path"] for item in files if item["split"] == name}
        if not expected or expected != {p.name for p in folder.glob("*.gz") if not p.name.startswith("._")}:
            raise InfrastructureError("Mismatched file inventory for " + name)
    for item in files:
        path = root_map[item["split"]] / Path(item["path"]).name
        if _sha256(path) != item["sha256"]:
            raise InfrastructureError("Corrupted canonical file: " + path.name)
    return context, train, validation


def _preflight_sandbox(task_id, strict, worker_path):
    with tempfile.TemporaryDirectory(prefix="level2-preflight-") as tmp:
        p = Path(tmp)
        (p / "research.md").write_text("# Preflight probe verification document for sandbox check.\n", encoding="utf-8")
        if task_id == "05-exec-cn-hf-adaptive-order-execution":
            code = "class Policy:\n def initialize(self, c): pass\n def on_step(self, o): return []\n"
            cname, mname, expected = "Policy", "on_step", []
        (p / "model.py").write_text(code, encoding="utf-8")
        with SandboxSession(p, step_timeout=3.0, strict=strict, worker_path=worker_path) as box:
            r0 = box.request({"op": "reset_episode", "class_name": cname, "method_name": mname, "config": {}}, timeout=5.0)
            r1 = box.request({"op": "step", "observation": {}}, timeout=3.0)
            if not (r0 and r0.get("ok") and r1 and r1.get("ok") and r1.get("output") == expected):
                raise InfrastructureError("Sandbox preflight probe failed")


def _replay_execution_scenarios(submission, scenarios, sim_params_main, sim_params_stress, strict, worker_path):
    """Replay Task 3 candidate policy across scenarios under main and 1.75x impact-stress parameters."""
    results = []
    any_init_ok = False
    any_step_ok = False
    box = SandboxSession(submission, step_timeout=2.0, strict=strict, worker_path=worker_path)
    try:
        for c_day, parent in scenarios:
            pair = {}
            for tag, sparams in (("candidate", sim_params_main), ("candidate_stress", sim_params_stress)):
                if box.dead:
                    box.close()
                    box = SandboxSession(submission, step_timeout=2.0, strict=strict, worker_path=worker_path)
                init_ans = box.request(
                    {
                        "op": "reset_episode",
                        "class_name": "Policy",
                        "method_name": "on_step",
                        "config": {"schedule_interval_ms": 60000, "step_ms": 10000},
                    },
                    timeout=10.0,
                )
                init_ok = bool(init_ans and init_ans.get("ok") is True)
                if init_ok:
                    any_init_ok = True

                def _cb(obs_env, _ok=init_ok):
                    nonlocal any_step_ok
                    if not _ok or box.dead:
                        return []
                    ans = box.request({"op": "step", "observation": obs_env}, timeout=2.0)
                    if ans and ans.get("ok") is True:
                        any_step_ok = True
                        return ans.get("output")
                    return []

                pair[tag] = simulate_parent_execution(c_day, parent, _cb, sim_params=sparams)
            results.append(pair)
    finally:
        box.close()

    if not any_init_ok or not any_step_ok:
        raise InvalidSubmission("Candidate policy failed initialization or failed every on_step call")
    return results


def evaluate_task(submission_dir, tests_dir, strict=True, split="test"):
    if split not in ("test", "validation"):
        raise InfrastructureError("Unsupported evaluation split")
    tests_dir = Path(tests_dir).resolve()
    submission_dir = Path(submission_dir).resolve()
    scoring_cfg = json.loads((tests_dir / "scoring.json").read_text(encoding="utf-8"))
    if not scoring_cfg.get("anchors"):
        raise InfrastructureError("Scoring configuration is not calibrated/frozen")

    task_id = scoring_cfg["task_id"]
    if task_id != "05-exec-cn-hf-adaptive-order-execution":
        raise InfrastructureError("Unexpected task")
    worker_path = tests_dir / "tools/worker.py"
    if not worker_path.is_file():
        worker_path = THIS_DIR / "worker.py"

    frozen_ctx, pub_train_dir, pub_val_dir = _verify_seals(tests_dir, scoring_cfg, split)
    _preflight_sandbox(task_id, strict=strict, worker_path=worker_path)
    validate_submission(submission_dir, required_files=tuple(scoring_cfg["required_submission_files"]))

    # Load subset of public validation files for deterministic training-rebuild verification
    val_files = sorted(p for p in pub_val_dir.glob("*.gz") if not p.name.startswith("._"))[:8]
    val_cdays = [load_canonical_day(p) for p in val_files]

    def _compare_rebuilt(orig_sub, reb_sub):
        # Task 3
        from task3_core import build_parent_scenario
        v_scens = []
        for rk, cd in enumerate(val_cdays):
            sc = build_parent_scenario(cd, rk, frozen_ctx["prior_liquidity"])
            if sc is not None:
                v_scens.append((cd, sc))
        o_res = _replay_execution_scenarios(orig_sub, v_scens, DEFAULT_SIM_PARAMS, DEFAULT_SIM_PARAMS, strict, worker_path)
        r_res = _replay_execution_scenarios(reb_sub, v_scens, DEFAULT_SIM_PARAMS, DEFAULT_SIM_PARAMS, strict, worker_path)
        for oa, ra in zip(o_res, r_res):
            oc, rc = oa["candidate"], ra["candidate"]
            if oc.get("filled_qty") != rc.get("filled_qty") or abs(oc.get("cost_bps", 0.0) - rc.get("cost_bps", 0.0)) > 1e-6:
                raise InvalidSubmission("Rebuilt policy execution differs from submitted weights.json")
        return {"checked_validation_scenarios": len(v_scens)}

    rebuild_info = verify_training_rebuild(
        submission_dir,
        public_train_dir=pub_train_dir,
        public_val_dir=pub_val_dir,
        compare_fn=_compare_rebuilt,
        strict=strict,
    )

    test_dir = pub_val_dir if split == "validation" else tests_dir / "private_data/test"
    test_files = sorted(p for p in test_dir.glob("*.gz") if not p.name.startswith("._"))

    if task_id == "05-exec-cn-hf-adaptive-order-execution":
        scenarios = frozen_ctx["test_scenarios"] if split == "test" else []
        if split == "validation":
            from task3_core import build_parent_scenario, run_standard_twap_policy_step
            by_day = {}
            for p in test_files:
                cd = load_canonical_day(p)
                by_day.setdefault(int(cd["day_index"]), []).append((p, cd))
            for d_idx in sorted(by_day):
                for rank, (p, cd) in enumerate(sorted(by_day[d_idx], key=lambda x: x[0].name)):
                    parent = build_parent_scenario(cd, rank, frozen_ctx["prior_liquidity"])
                    if parent is not None:
                        sp = dict(DEFAULT_SIM_PARAMS,
                            temp_impact_coeff_bps=DEFAULT_SIM_PARAMS["temp_impact_coeff_bps"] * 1.75,
                            perm_impact_coeff_bps=DEFAULT_SIM_PARAMS["perm_impact_coeff_bps"] * 1.75)
                        scenarios.append({"parent": parent,
                            "twap": simulate_parent_execution(cd, parent, run_standard_twap_policy_step, sim_params=DEFAULT_SIM_PARAMS),
                            "twap_stress": simulate_parent_execution(cd, parent, run_standard_twap_policy_step, sim_params=sp)})
        file_by_pid = {p.stem: p for p in test_files}
        stress_params = dict(
            DEFAULT_SIM_PARAMS,
            temp_impact_coeff_bps=DEFAULT_SIM_PARAMS["temp_impact_coeff_bps"] * 1.75,
            perm_impact_coeff_bps=DEFAULT_SIM_PARAMS["perm_impact_coeff_bps"] * 1.75,
        )
        paired = []
        any_ok = False
        box = SandboxSession(submission_dir, step_timeout=2.0, strict=strict, worker_path=worker_path)
        try:
            for item in scenarios:
                parent = item["parent"]
                pid = parent["parent_id"]
                c_day = load_canonical_day(file_by_pid[pid])
                runs = {}
                for tag, sparams in (("candidate", DEFAULT_SIM_PARAMS), ("candidate_stress", stress_params)):
                    if box.dead:
                        box.close()
                        box = SandboxSession(submission_dir, step_timeout=2.0, strict=strict, worker_path=worker_path)
                    init_ans = box.request(
                        {"op": "reset_episode", "class_name": "Policy", "method_name": "on_step", "config": {"schedule_interval_ms": 60000, "step_ms": 10000}},
                        timeout=10.0,
                    )
                    init_ok = bool(init_ans and init_ans.get("ok") is True)

                    def _cb(obs_env, _ok=init_ok):
                        nonlocal any_ok
                        if not _ok or box.dead:
                            return []
                        ans = box.request({"op": "step", "observation": obs_env}, timeout=2.0)
                        if ans and ans.get("ok") is True:
                            any_ok = True
                            return ans.get("output")
                        return []

                    runs[tag] = simulate_parent_execution(c_day, parent, _cb, sim_params=sparams)
                paired.append({
                    "parent_id": pid,
                    "candidate": runs["candidate"],
                    "candidate_stress": runs["candidate_stress"],
                    "twap": item["twap"],
                    "twap_stress": item["twap_stress"],
                })
        finally:
            box.close()
        if not any_ok:
            raise InvalidSubmission("Candidate policy failed every step across all test scenarios")
        scored = score_task3(paired, scoring_cfg["anchors"], scoring_cfg["weights"])

    else:
        raise InfrastructureError("Unsupported task_id: " + str(task_id))

    return {
        "status": "ok",
        "evaluation_split": split,
        "task_id": task_id,
        "version": scoring_cfg.get("version", "1.0.0"),
        "snapshot": scoring_cfg.get("snapshot", "dev38-v2"),
        "isolation_mode": "linux_chroot_seccomp" if strict else "dev_subprocess_unisolated",
        "rebuild_verification": rebuild_info,
        **scored,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--submission", type=Path, default=Path("/app/submission"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--allow-dev-subprocess", action="store_true")
    args = parser.parse_args()

    strict = not (args.allow_dev_subprocess and os.environ.get("LEVEL2_DEV_SUBPROCESS") == "1")
    tests_dir = Path(__file__).resolve().parent

    verifier_log = Path("/logs/verifier")
    use_verifier_dir = verifier_log.is_dir() and os.access(verifier_log, os.W_OK)
    if use_verifier_dir:
        for fn in ("reward.txt", "reward.json"):
            (verifier_log / fn).unlink(missing_ok=True)

    try:
        result = evaluate_task(args.submission, tests_dir, strict=strict)
        exit_code = 0
    except InvalidSubmission as exc:
        result = {
            "status": "failed",
            "reward": 0.0,
            "passed": False,
            "reason": str(exc),
        }
        exit_code = 0
    except (InfrastructureError, OSError, ValueError, KeyError) as exc:
        result = {
            "status": "invalid",
            "reward": None,
            "passed": None,
            "reason": str(exc),
        }
        exit_code = 2

    payload = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
    if use_verifier_dir:
        (verifier_log / "metrics.json").write_text(payload, encoding="utf-8")
        if result["reward"] is not None:
            (verifier_log / "reward.txt").write_text("%s\n" % result["reward"], encoding="utf-8")
    sys.stdout.write(payload)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
