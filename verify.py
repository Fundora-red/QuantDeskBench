"""Offline repository integrity check. Requires Python 3.11 or later.

Usage:
    python3 -B verify.py
    python3 -B verify.py --write-manifest
"""

import argparse
import ast
import json
import re
import subprocess
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TASKS = ROOT / "tasks"
MANIFEST = TASKS / "dataset_manifest.json"
DISALLOWED_SUFFIXES = {".so", ".pyi", ".dylib", ".dat", ".gz", ".pem", ".key"}
IGNORED_PARTS = {".git", "__pycache__", ".venv", "jobs", "runs", "logs", "build", "dist"}
IGNORED_NAMES = {".DS_Store"}


def require(ok, message):
    if not ok:
        raise ValueError(str(message))


def discover_paths():
    if (ROOT / ".git").exists():
        raw = subprocess.check_output(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT)
        names = sorted(n for n in raw.decode("utf-8").split("\0") if n and (ROOT / n).exists())
    else:
        names = sorted(
            p.relative_to(ROOT).as_posix()
            for p in ROOT.rglob("*")
            if p.is_file()
            and not any(part in IGNORED_PARTS for part in p.relative_to(ROOT).parts)
            and p.name not in IGNORED_NAMES
            and p.suffix not in {".pyc", ".pyo", ".pyd"}
        )

    external = {
        cfg.parent / "data" for cfg in TASKS.glob("*/task.toml")
        if not tomllib.loads(cfg.read_text())["metadata"]["data_included"]
    }
    paths = []
    for name in names:
        p = ROOT / name
        if any(root in p.parents for root in external):
            require(not (ROOT / ".git").exists(), f"External data tracked: {name}")
            continue
        require(p.stat().st_size < 50_000_000, name)
        require(
            name
            and name == p.relative_to(ROOT).as_posix()
            and ".." not in p.parts
            and ".git" not in p.parts
            and p.resolve() == p
            and p.is_file(),
            name,
        )
        require(p.suffix not in DISALLOWED_SUFFIXES, name)
        paths.append(p)
    return paths


def catalog(paths):
    tasks = []
    for cfg in sorted(p for p in paths if p.name == "task.toml"):
        folder = cfg.parent
        spec = tomllib.loads(cfg.read_text())
        meta = spec["metadata"]
        items = [p for p in paths if p.is_relative_to(folder)]
        sizes = {p: p.stat().st_size for p in items}
        biggest = max(sizes, key=sizes.get)
        tasks.append(
            dict(
                folder=folder.name,
                name=spec["task"]["name"],
                title=meta["title"],
                description=spec["task"]["description"],
                version=spec["task"]["version"],
                domain=meta["domain"],
                language="zh-CN",
                prompt_variant="standard",
                harbor_schema_version=spec["schema_version"],
                verifier_environment_mode=spec["verifier"]["environment_mode"],
                evaluation_access=meta["evaluation_access"],
                has_reference_solution=folder / "solution/solve.sh" in items,
                has_open_scorer=True,
                data_included=meta["data_included"],
                market_data_included=meta["data_included"],
                workspace_files=sum(p.is_relative_to(folder / "environment") for p in items),
                total_files=len(items),
                size_bytes=sum(sizes.values()),
                largest_file=dict(
                    path=biggest.relative_to(folder).as_posix(), bytes=sizes[biggest]
                ),
            )
        )
    return dict(
        benchmark="QuantDeskBench",
        version="0.1.0",
        harbor_schema_version="1.4",
        scoring_protocol="deterministic_continuous_reward",
        reward_range=[0, 1],
        scenario_count=len(tasks),
        task_folder_count=len(tasks),
        tasks=tasks,
    )


def check_dockerfile(path, paths):
    role = path.parent
    context = role.parent if "context: ..\n" in (role / "docker-compose.yaml").read_text() else role
    for line in path.read_text().replace("\\\n", " ").splitlines():
        parts = line.split()
        if not parts or line.startswith("#"):
            continue
        require(
            parts[0]
            in {
                "ARG",
                "FROM",
                "ENV",
                "WORKDIR",
                "COPY",
                "RUN",
                "USER",
                "CMD",
                "LABEL",
                "ENTRYPOINT",
            },
            (path, line),
        )
        if parts[0] != "COPY" or "--from=" in line:
            continue
        for name in parts[1:-1]:
            if name.startswith("--") or name == ".":
                continue
            require(
                any(
                    p in paths or any(f.is_relative_to(p) for f in paths)
                    for p in context.glob(name)
                ),
                (path, name),
            )


def check_leaderboard(manifest):
    results = json.loads((ROOT / "results/leaderboard.json").read_text())
    overall = results["overall"]
    stages = overall["stages"]
    models = list(overall["means"])
    require(overall["aggregation"] == "task_weighted_mean", "Unexpected aggregation")
    require([s["stage"] for s in stages] == list(range(1, 8)), "Stage order")
    count = sum(s["count"] for s in stages)
    require(count == overall["count"] and all(s["count"] > 0 for s in stages), "Task counts")
    for model in models:
        total = sum(s["count"] * s["means"][model] for s in stages)
        require(round(total / count, 4) == overall["means"][model], model)
    records = {r["task"]: r["scores"] for r in results["task_results"]}
    require(set(records) == {t["folder"] for t in manifest["tasks"]}, "Task scores")
    for name in ("README.md", "README_CN.md"):
        lines = (ROOT / name).read_text().replace("**", "").splitlines()
        rows = [
            [v.strip() for v in line.strip("|").split("|")]
            for line in lines
            if line.startswith("| ")
        ]
        headers = [i for i, row in enumerate(rows) if row[-len(models):] == models]
        require(len(headers) == 2, (name, "Leaderboard columns"))
        for offset, item in enumerate([*stages, overall], start=2):
            row = rows[headers[0] + offset]
            expected = [str(item["count"]), *[f"{item['means'][m]:.4f}" for m in models]]
            require(row[2:] == expected, (name, row))
        for offset, task in enumerate(manifest["tasks"], start=2):
            row = rows[headers[1] + offset]
            folder = task["folder"]
            require(
                f"(tasks/{folder}/instruction.md)" in row[0]
                and row[1:] == [f"{records[folder][m]:.4f}" for m in models],
                (name, row),
            )


def verify():
    paths = discover_paths()
    path_set = set(paths)
    require(MANIFEST in path_set, "Task manifest missing from repository files.")
    manifest = catalog(paths)
    check_leaderboard(manifest)
    require(
        manifest == json.loads(MANIFEST.read_text()) and manifest["task_folder_count"] > 0,
        "Task manifest mismatch",
    )
    for p in paths:
        if p.name == "Dockerfile":
            check_dockerfile(p, path_set)
        elif p.suffix == ".py":
            ast.parse(p.read_text(), filename=str(p))
        elif p.suffix == ".json":
            json.loads(p.read_text())
        elif p.suffix == ".toml":
            tomllib.loads(p.read_text())
        elif p.suffix == ".md":
            for link in re.findall(r"\]\(([^)\s]+)\)", p.read_text()):
                if ":" in link or link.startswith("#"):
                    continue
                dest = (p.parent / link.split("#")[0]).resolve()
                require(
                    dest in path_set or (dest.is_dir() and dest.is_relative_to(ROOT)),
                    (p, link),
                )
        elif p.suffix == ".zip":
            require(p.is_relative_to(TASKS) and p.relative_to(TASKS).parts[1:2] == ("data",), p)
            with zipfile.ZipFile(p) as z:
                require(
                    z.testzip() is None
                    and all(
                        not Path(n).is_absolute() and ".." not in Path(n).parts
                        for n in z.namelist()
                    ),
                    p,
                )
    for item in manifest["tasks"]:
        folder = TASKS / item["folder"]
        require(
            item["name"] == "quantdeskbench/" + folder.name
            and item["verifier_environment_mode"] == "separate",
            folder,
        )
        for f in [
            "task.toml",
            "instruction.md",
            "authoring/README.md",
            "environment/data/input_files/README.md",
            "environment/Dockerfile",
            "tests/Dockerfile",
            "environment/docker-compose.yaml",
            "tests/docker-compose.yaml",
            "tests/test.sh",
        ]:
            require(folder / f in path_set, folder / f)
        if item["data_included"]:
            data = folder / "data"
            files = (f for f in paths if data in f.parents)
            require({f.relative_to(data).parts[0] for f in files} == {"public", "private"}, folder)
        engine = folder / "environment/framework/engine.py"
        if engine in path_set:
            require((folder / "tests/engine.py").read_bytes().startswith(engine.read_bytes()),
                    "Different portfolio engines")
    print(f"OK: {len(paths)} verified files, {len(manifest['tasks'])} Harbor tasks.")
    return paths


def main():
    parser = argparse.ArgumentParser(description="Static integrity checks for QuantDeskBench.")
    parser.add_argument(
        "--write-manifest",
        action="store_true",
        help="Regenerate tasks/dataset_manifest.json from repository files.",
    )
    args = parser.parse_args()
    if args.write_manifest:
        paths = discover_paths()
        MANIFEST.write_text(json.dumps(catalog(paths), ensure_ascii=False, indent=2) + "\n")
    verify()


if __name__ == "__main__":
    main()
