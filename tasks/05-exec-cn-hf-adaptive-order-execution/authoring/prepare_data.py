"""Stage canonical Level-2 slices in a new public/private data directory."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/tools"))
from level2_core import load_canonical_day
from task3_core import (
    DEFAULT_SIM_PARAMS,
    build_parent_scenario,
    estimate_prior_liquidity,
    run_standard_twap_policy_step,
    simulate_parent_execution,
)


def dump(path, data):
    path.write_text(json.dumps(data, allow_nan=False, sort_keys=True, indent=2) + "\n")
    return digest(path)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprints(rows):
    return sorted((r["split"], Path(r["path"]).name, r["sha256"]) for r in rows)


def stage(source, task, frozen=None):
    public = task / "public"
    private = task / "private"
    public.mkdir(parents=True, exist_ok=True)
    private.mkdir()
    for name in ("field_dictionary.json", "contract.json"):
        shutil.copyfile(ROOT / "environment/spec" / name, public / name)
    inventory, universe, groups = [], {}, defaultdict(list)
    latest = -1
    seen = set()
    for split in ("train", "validation", "test"):
        folder = (private if split == "test" else public) / split
        folder.mkdir()
        index = []
        for file in sorted((source / split).glob("*.gz")):
            if file.name.startswith("._"):
                continue
            if (
                file.is_symlink()
                or not file.is_file()
                or not re.fullmatch(r"[A-Za-z0-9_-]+\.gz", file.name)
            ):
                raise ValueError(file.name)
            copy = folder / file.name
            shutil.copyfile(file, copy)
            day = load_canonical_day(copy)
            symbol, idx = day["symbol"], day["day_index"]
            if (
                type(idx) is not int
                or idx <= latest
                or (idx, symbol) in seen
                or day["slice_id"] != file.stem
                or not re.fullmatch("s[0-9]{3}", symbol)
            ):
                raise ValueError(f"Invalid, overlapping or misnamed slice {file.name}")
            seen.add((idx, symbol))
            for key in ("quotes", "trades", "orders", "cancels"):
                times = [row[0] for row in day[key]]
                if times != sorted(times):
                    raise ValueError(f"Unsorted {key} in {file.name}")
            if not day["quotes"]:
                raise ValueError(f"No quotes in {file.name}")
            if split != "test":
                universe[symbol] = dict(
                    board=day["rules"]["board"], exchange=day["exchange"], is_st=day["is_st"]
                )
            else:
                groups[idx].append(copy)
            index.append(dict(day_index=idx, symbol=symbol, file=file.name))
            inventory.append(
                dict(split=split, path=file.name, sha256=digest(copy), bytes=copy.stat().st_size)
            )
        if not index:
            raise ValueError(f"Missing {split}/*.gz")
        latest = max(row["day_index"] for row in index)
        if split != "test":
            dump(public / (split + ".json"), index)
    dump(public / "universe.json", universe)
    prior = estimate_prior_liquidity(
        load_canonical_day(p) for p in sorted((public / "train").glob("*.gz"))
    )
    dump(public / "validation_context.json", {
        "prior_liquidity": prior,
        "files": [item for item in inventory if item["split"] != "test"],
    })
    if frozen is not None:
        # Reuse the original quality-filtered scenarios instead of regenerating them.
        inventory_path = frozen / "private_data/private_inventory.json"
        context_path = frozen / "private_data/frozen_context.json"
        seals = json.loads((frozen / "scoring.json").read_text())
        if (digest(inventory_path) != seals["private_inventory_sha256"]
                or digest(context_path) != seals["frozen_context_sha256"]):
            raise ValueError("Frozen release checksum mismatch")
        reference = json.loads(inventory_path.read_text())["files"]
        context = json.loads(context_path.read_text())
        if fingerprints(reference) != fingerprints(inventory) or context["prior_liquidity"] != prior:
            raise ValueError("Frozen data does not match the supplied slices")
        shutil.copyfile(context_path, private / "frozen_context.json")
        snapshot = context["snapshot"]
    else:
        cases = build_cases(groups, prior)
        dump(private / "frozen_context.json", dict(prior_liquidity=prior, test_scenarios=cases))
        snapshot = None
    inventory_hash = dump(private / "private_inventory.json", {"files": inventory})
    dump(private / "seals.json", dict(
        private_inventory_sha256=inventory_hash,
        frozen_context_sha256=digest(private / "frozen_context.json"),
        status="user_frozen", snapshot=snapshot or "local-" + inventory_hash[:16],
    ))


def build_cases(groups, prior):
    stress = DEFAULT_SIM_PARAMS.copy()
    for k in ("temp_impact_coeff_bps", "perm_impact_coeff_bps"):
        stress[k] *= 1.75
    cases = []
    for idx in sorted(groups):
        for rank, path in enumerate(sorted(groups[idx])):
            day = load_canonical_day(path)
            parent = build_parent_scenario(day, rank, prior)
            if parent is not None:
                case = {"parent": parent}
                for label, params in (("twap", DEFAULT_SIM_PARAMS), ("twap_stress", stress)):
                    case[label] = simulate_parent_execution(
                        day, parent, run_standard_twap_policy_step, sim_params=params
                    )
                cases.append(case)
    if not cases:
        raise ValueError("No eligible parent orders")
    return cases


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--frozen-tests", type=Path, help="Original tests directory with sealed 1.3.0 scenarios")
    args = cli.parse_args()
    out = args.out.resolve()
    if (
        out.exists()
        or out.is_relative_to(ROOT.parent.parent)
        or out.is_relative_to(args.input.resolve())
    ):
        cli.error("Choose a new directory outside the repository and input tree")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        task = Path(tmp) / "data"
        stage(args.input, task, args.frozen_tests)
        task.rename(out)


if __name__ == "__main__":
    main()
