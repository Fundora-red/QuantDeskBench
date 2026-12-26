import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "solution")]
import gzip
import io
from datetime import date, timedelta
from zipfile import ZipFile

from cases import Cases, read as read_labels, target_view
from financial import extract_reports, panel_at
from grade import summary
from guides import extract_guides, normalize, parse
from research import load, predict, save
from runner import Invalid, files
from scoring import (
    ENG,
    TARGETS,
    aggregate,
    aligned,
    checks_f1,
    compare,
    engineering,
    losses,
    pinball,
    utility,
    valid_predictions,
)
from solve import derive_targets, solve_archive
from source import normalize_report
from views import manifest, validate, write_prefix

PUBLIC = ROOT / "data/public"


def _resolve_asset(rel):
    local = ROOT / rel
    if local.exists():
        return local
    repo = ROOT.parents[3]
    tools = repo / "tools/level2-tools"
    if tools.is_dir():
        if str(tools) not in sys.path:
            sys.path.append(str(tools))
        from task_storage import manifest as storage_manifest, selected_input

        return selected_input(ROOT, rel, storage_manifest(ROOT))
    return local


def _cases():
    train_zip = _resolve_asset("data/public/train_raw.zip")
    test_zip = _resolve_asset("data/private/test_raw.zip")
    c = Cases.__new__(Cases)
    c.archives = [train_zip, test_zip]
    train = manifest(c.archives[0])
    hidden = manifest(c.archives[1])
    c.calendar = hidden.pop("calendar")
    train.pop("calendar")
    c.raw = {k: train[k] + hidden[k] for k in train}
    c.schema = json.loads((PUBLIC / "schema.json").read_text())
    labels_path = _resolve_asset("data/private/raw_labels.json")
    if not labels_path.is_file():
        labels_path = _resolve_asset("data/private/raw_labels.json.gz")
    c.annotations = read_labels(labels_path)
    c.sources = {d["source_id"]: d for rows in c.raw.values() for d in rows}
    c.public = {r["source_id"] for rows in train.values() for r in rows}
    c.exclude = set(c.annotations["excluded"])
    from collections import defaultdict

    c.targets = defaultdict(list)
    c.outcomes = {(r["issuer_id"], r["fiscal_period"]): r for r in c.annotations["outcomes"]}
    c.guides = sorted(c.annotations["guidance"], key=lambda r: (r["available_at"], r["source_id"]))
    for g in c.guides:
        if g["metric"] != "revenue" or not g["mid"]:
            continue
        key = (g["issuer_id"], g["fiscal_period"])
        when = g["available_at"]
        actual = c.outcomes.get(key)
        if not actual or actual["available_at"] <= when or when[:10] >= g["fiscal_period"]:
            continue
        if g["source_id"] in c.public and actual["source_id"] not in c.public:
            continue
        if g["source_id"] not in c.public and g["source_id"] in c.exclude:
            continue
        margins = {
            r["basis"]: r["mid"]
            for r in c.guides
            if (r["issuer_id"], r["fiscal_period"]) == key
            and r["metric"] == "gross_margin"
            and r["available_at"] <= when
        }
        for basis in [b for b in sorted(margins) if margins[b]] or ["consolidated"]:
            field = {"gaap": "gross_margin_bp", "non_gaap": "adjusted_margin_bp"}.get(basis)
            c.targets[when].append(
                dict(
                    issuer_id=key[0],
                    fiscal_period=key[1],
                    mid=g["mid"],
                    source_id=g["source_id"],
                    action=g["action"],
                    basis=basis,
                    actual=actual["revenue"],
                    gm=actual.get(field),
                )
            )
    return c


class Financial(unittest.TestCase):
    def setUp(self):
        self.schema = json.loads((PUBLIC / "schema.json").read_text())
        self.rows = []
        for q, end, value in [
            (1, "2020-03-31", 100),
            (2, "2020-06-30", 250),
            (3, "2020-09-30", 390),
            (4, "2020-12-31", 600),
        ]:
            self.rows.append(
                dict(
                    source_id=str(q),
                    issuer_id="x",
                    fiscal_period=end,
                    fy=2020,
                    fq=q,
                    available_at=end + " 23:59:59",
                    form="10-K" if q == 4 else "10-Q",
                    values=[
                        ["Revenues", "2020-01-01", value * 10**6],
                        ["InventoryNet", None, 31 * 10**6],
                        ["EarningsPerShareDiluted", "2020-01-01", 2.3],
                    ],
                )
            )

    def view(self, rows):
        facts, checks = extract_reports(rows, self.schema)
        return panel_at(facts, checks), checks

    def test_ytd(self):
        data, _ = self.view(self.rows)
        self.assertEqual([r["revenue"] for r in data], [100, 150, 140, 210])
        self.assertEqual(data[-1]["ttm_revenue"], 600)
        self.assertEqual(data[-1]["inventory"], 31)
        self.assertNotIn("eps", data[-1])

    def test_missing_prior(self):
        rows, flags = self.view(self.rows[1:])
        self.assertNotIn("revenue", rows[0])
        self.assertIn(("2", "missing_prior"), flags)
        self.assertNotIn("ttm_revenue", rows[-1])

    def test_amendment(self):
        fix = dict(
            self.rows[0],
            source_id="x",
            available_at="2021-04-30 12:00:00",
            form="10-Q/A",
            values=[["Revenues", "2020-01-01", 99000000]],
        )
        before, _ = self.view(self.rows)
        after, flags = self.view(self.rows + [fix])
        self.assertEqual(before[0]["revenue"], 100)
        self.assertEqual(after[0]["revenue"], 99)
        self.assertEqual(after[1]["revenue"], 151)
        self.assertIn(("x", "amendment"), flags)

    def test_conflict(self):
        self.rows[0]["values"].append(["Revenues", "2020-01-01", 1])
        rows, flags = self.view(self.rows)
        self.assertNotIn("revenue", rows[0])
        self.assertIn(("1", "conflict"), flags)

    def test_guide_units(self):
        g = parse(normalize("Revenue is expected to be $8 billion, plus or minus 3%."))
        self.assertEqual(g[1]["revenue", "consolidated"], (7760, 8240))

    def test_version_chain_and_duplicates(self):
        docs = [
            dict(issuer_id="x", fiscal_period="q", html=s, available_at=str(i), source_id=str(i))
            for i, s in enumerate(
                [
                    "Revenue $100 million to $110 million",
                    "Revenue $90 million to $100 million",
                    "Revenue $90 million to $100 million",
                    "Preliminary financial results",
                    "withdraws revenue guidance",
                ]
            )
        ]
        g, flags = extract_guides(list(reversed(docs)) + docs[:1])
        self.assertEqual([r["action"] for r in g], ["initial", "revision", "withdrawal"])
        self.assertEqual(g[-1]["previous_id"], "1")
        self.assertTrue({("0", "duplicate"), ("2", "reaffirmed"), ("3", "preliminary")} <= flags)

    def test_f1(self):
        check = dict(source_id="x", code="reference")
        self.assertEqual(checks_f1([check], [check]), 1)
        self.assertEqual(checks_f1([check], [check, check]), 0)


class Reward(unittest.TestCase):
    def setUp(self):
        self.t = dict(
            issuer_id="x",
            fiscal_period="q",
            basis="gaap",
            actual=100,
            gm=4000,
            mid=100,
            baseline={k: 1 for k in TARGETS},
        )
        self.r = dict(
            **target_view(self.t),
            revenue_p10=90,
            revenue_p50=100,
            revenue_p90=110,
            gross_margin_forecast_bp=4000,
        )

    def test_budget(self):
        self.assertEqual(sum(ENG.values()), 60)
        self.assertEqual(sum(TARGETS.values()), 40)
        self.assertAlmostEqual(utility(-0.2), 0.0)
        self.assertAlmostEqual(utility(0.0), 0.0)
        self.assertAlmostEqual(utility(0.35, 0.35), 0.5)
        self.assertGreater(utility(1.5, 0.35), utility(0.35, 0.35))
        self.assertLess(utility(1.5, 0.35), 1.0)

    def test_company_weight_and_events(self):
        records = [(dict(self.t, fiscal_period=str(i)), {k: 0 for k in TARGETS}) for i in range(12)]
        records.extend([(dict(self.t, issuer_id="y"), {k: 2 for k in TARGETS})] * 3)
        _, out = aggregate(records, self.t["baseline"])
        self.assertEqual(out["p50"]["mean_gain"], 0)
        self.assertEqual(out["p50"]["companies"], 2)

    def test_empty(self):
        empty = summary(
            [{k: 0 for k in ENG}],
            {k: [(self.t, {})] for k in ["standard", "end_to_end"]},
            self.t["baseline"],
        )
        self.assertEqual(empty["reward"], 0)

    def test_quantiles(self):
        self.assertAlmostEqual(pinball(100, 90, 0.1), 1)
        self.assertAlmostEqual(pinball(100, 110, 0.1), 9)
        self.assertAlmostEqual(losses(self.t, self.r)["p90"], 0.01)
        self.assertEqual(losses(self.t, dict(self.r, revenue_p10=120)), {})

    def test_missing_duplicate_extra(self):
        self.assertFalse(valid_predictions([], [self.t]))
        self.assertFalse(valid_predictions([self.r] * 2, [self.t]))
        matched = valid_predictions([self.r, dict(self.r, issuer_id="z")], [self.t])
        self.assertEqual(len(matched), 1)
        p_full, _ = aggregate([(self.t, {k: 0 for k in TARGETS})], self.t["baseline"], precision=1.0)
        p_half, _ = aggregate([(self.t, {k: 0 for k in TARGETS})], self.t["baseline"], precision=0.5)
        self.assertAlmostEqual(sum(p_half.values()), 0.5 * sum(p_full.values()))

    def test_bad_numbers(self):
        for x in (True, float("inf"), None, "10", [], float("nan")):
            self.assertEqual(compare(x, 100), 0)
            self.assertNotIn("p50", losses(self.t, dict(self.r, revenue_p50=x)))

    def test_bridge(self):
        self.assertTrue(aligned(self.r, dict(self.r, revenue_p50=100.0000005)))
        self.assertFalse(aligned(self.r, dict(self.r, revenue_p50=100.00001)))

    def test_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "solve.py").touch()
            with self.assertRaises(Invalid):
                files(p)
            (p / "research.py").touch()
            self.assertEqual(len(files(p)), 2)
            (p / "extra").symlink_to(p / "solve.py")
            with self.assertRaises(Invalid):
                files(p)


class Data(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = _cases()

    def test_prefix_and_overlap(self):
        for stamp in self.c.stamps():
            for t in self.c.targets[stamp]:
                self.assertNotIn(t["source_id"], self.c.exclude | self.c.public)
                self.assertGreater(
                    self.c.outcomes[t["issuer_id"], t["fiscal_period"]]["available_at"], stamp
                )

    def test_train_only(self):
        for stamp in self.c.stamps(True):
            for t in self.c.targets[stamp]:
                self.assertIn(
                    self.c.outcomes[t["issuer_id"], t["fiscal_period"]]["source_id"], self.c.public
                )

    def test_real_prefix(self):
        stamp = self.c.stamps()[0]
        cut, raw, gold, eligible = self.c.snapshot(stamp)
        self.assertTrue(
            all(r["available_at"] < cut for group in ("reports", "releases") for r in raw[group])
        )
        archive = io.BytesIO()
        write_prefix(archive, raw)
        result = solve_archive(archive, self.c.schema, cut)
        info = manifest(archive)
        validate(info)
        self.assertEqual(set(self.c.schema), {"metrics"})
        self.assertTrue(
            all(
                p[0] <= str((date.fromisoformat(stamp[:10]) + timedelta(days=105)))
                for group in info["calendar"].values()
                for p in group
            )
        )
        with ZipFile(archive) as z:
            self.assertEqual(len(z.namelist()), len(info["reports"]) + 1)
            self.assertTrue(
                all("filings/" + r["source_id"] + ".gz" in z.namelist() for r in info["reports"])
            )
        out = dict(zip(("facts", "guidance", "pit_panel", "checks"), result))
        scores = engineering(gold, out, eligible)
        self.assertTrue(all(s is None or s == 1 for s in scores.values()), scores)
        targets = list(map(target_view, self.c.targets[stamp]))
        self.assertTrue(
            valid_predictions(predict(out["guidance"], out["pit_panel"], targets, "shrink"), targets)
        )
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "test.parquet"
            save(f, targets, list(targets[0]))
            self.assertEqual(load(f), targets)

    def test_all_invalid(self):
        _, _, gold, eligible = self.c.snapshot(self.c.stamps()[-1])
        parts = engineering(gold, {}, eligible)
        self.assertFalse(any(parts.values()))

    def test_baseline_present(self):
        config = json.loads(_resolve_asset("data/private/raw_calibration.json").read_text())
        self.assertEqual(set(config["forecasts"]), {"raw", "pool"})
        for bench in ("raw", "pool"):
            self.assertEqual(set(config["forecasts"][bench]), set(self.c.stamps()))
            self.assertTrue(all(x > 0 for x in config["scale"][bench].values()))
        self.assertEqual(config["blocked"], [])

    def test_dual_benchmark_gradient_and_missing_robustness(self):
        import random

        from scoring import PRED, identifier

        config = json.loads(_resolve_asset("data/private/raw_calibration.json").read_text())
        scale = config["scale"]
        records = {m: [] for m in ("raw", "pool", "shrink", "trees")}
        for stamp in self.c.stamps():
            _, _, gold, _ = self.c.snapshot(stamp)
            targets = self.c.targets[stamp]
            views = list(map(target_view, targets))
            raw_b = valid_predictions(config["forecasts"]["raw"][stamp], views)
            pool_b = valid_predictions(config["forecasts"]["pool"][stamp], views)
            for m in records:
                preds = (
                    config["forecasts"]["raw"][stamp]
                    if m == "raw"
                    else predict(gold["guidance"], gold["pit_panel"], views, m)
                )
                idx = valid_predictions(preds, views)
                for t in targets:
                    k = identifier(t, PRED)
                    tc = dict(
                        t,
                        baseline=losses(t, raw_b[k]),
                        baselines={"raw": losses(t, raw_b[k]), "pool": losses(t, pool_b[k])},
                    )
                    records[m].append((tc, losses(tc, idx.get(k, {}))))
        pts = {m: sum(aggregate(rows, scale)[0].values()) for m, rows in records.items()}
        self.assertAlmostEqual(pts["raw"], 0.0)
        self.assertGreater(pts["pool"], 0.0)
        self.assertGreater(pts["shrink"], pts["pool"] + 4.0)
        self.assertGreater(pts["trees"], pts["shrink"] + 2.0)

        # Smooth degradation under 5% / 10% missing guidance (no collapse to zero)
        rng = random.Random(42)
        drop5 = [(t, {} if rng.random() < 0.05 else l) for t, l in records["trees"]]
        drop10 = [(t, {} if rng.random() < 0.10 else l) for t, l in records["trees"]]
        pts5 = sum(aggregate(drop5, scale)[0].values())
        pts10 = sum(aggregate(drop10, scale)[0].values())
        self.assertGreater(pts5, 0.7 * pts["trees"])
        self.assertGreater(pts10, 0.4 * pts["trees"])
        self.assertLess(pts10, pts["trees"])

        # Cherry-picking worst 5% / 10% / 20% events must strictly reduce score
        ranked = sorted(
            records["trees"], key=lambda x: x[1]["p50"] - x[0]["baselines"]["raw"]["p50"], reverse=True
        )
        for frac in (0.05, 0.10, 0.20):
            cut = max(1, int(len(ranked) * frac))
            cherry = [(t, {}) for t, _ in ranked[:cut]] + ranked[cut:]
            self.assertLess(sum(aggregate(cherry, scale)[0].values()), pts["trees"])


class RealReplay(unittest.TestCase):
    def test_reference_parquet_and_split(self):
        from unittest.mock import patch

        import grade
        from research import predict
        from runner import write_table

        c = _cases()
        stamp = next(s for s in c.stamps() if any(t["gm"] is not None for t in c.targets[s]))
        cutoff, raw, gold, eligible = c.snapshot(stamp)
        targets = list(map(target_view, c.targets[stamp]))
        raw["reports"].reverse()
        raw["releases"].reverse()
        archive = io.BytesIO()
        write_prefix(archive, raw)
        facts, guides, panel, checks = solve_archive(archive, c.schema, cutoff)
        masked = [{"issuer_id": co} for co in sorted({r["issuer_id"] for r in targets})]
        self.assertCountEqual(derive_targets(masked, guides), targets)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = dict(facts=facts, guidance=guides, pit_panel=panel, checks=checks)
            for name, rows in output.items():
                write_table(root / (name + ".parquet"), rows)
            own = predict(load(root / "guidance.parquet"), load(root / "pit_panel.parquet"), targets)
            output["predictions"] = own
            predictions = predict(gold["guidance"], gold["pit_panel"], targets)
            self.assertEqual(predictions, own)
            self.assertTrue(valid_predictions(own, targets))
            c.snapshots = lambda: [stamp]

            def call(code, script, cut, raw, targets, schema, structured):
                return (output if script == "solve.py" else {"predictions": predictions}), "ok"

            with (
                patch.object(grade, "Cases", return_value=c),
                patch.object(grade, "PRIVATE", _resolve_asset("data/private/raw_calibration.json").parent),
                patch.object(grade, "setup"),
                patch.object(grade, "invoke", call),
            ):
                import shutil

                submission = root / "submission"
                submission.mkdir()
                for file in (ROOT / "solution").glob("*.py"):
                    shutil.copyfile(file, submission / file.name)
                result = grade.evaluate(submission)
            self.assertAlmostEqual(sum(result["points"][n] for n in ENG), 60)
            for name in TARGETS:
                self.assertAlmostEqual(
                    result["points"]["end_to_end_" + name] / 0.6,
                    result["points"]["standard_" + name] / 0.4,
                )

    def test_no_public_credit(self):
        c = _cases()
        _, _, answer, _ = c.snapshot(c.stamps(True)[-1])
        _, _, gold, eligible = c.snapshot(c.stamps()[-1])
        self.assertFalse(any(engineering(gold, answer, eligible).values()))


class OriginalEvidence(unittest.TestCase):
    def test_no_mapped_rows(self):
        for path in (
            _resolve_asset("data/public/train_raw.zip"),
            _resolve_asset("data/private/test_raw.zip"),
        ):
            meta = manifest(path)
            validate(meta)
            for row in meta["reports"] + meta["releases"]:
                self.assertFalse(
                    set(row)
                    & {"fy", "fq", "fiscal_period", "reported_period", "values", "metric", "tag", "basis"}
                )
            meta["reports"][0]["values"] = []
            with self.assertRaises(ValueError):
                validate(meta)

    def test_original_instances(self):
        kinds = set()
        for path in (
            _resolve_asset("data/public/train_raw.zip"),
            _resolve_asset("data/private/test_raw.zip"),
        ):
            with ZipFile(path) as z:
                for row in manifest(path)["reports"]:
                    raw = gzip.decompress(z.read("filings/" + row["source_id"] + ".gz"))
                    self.assertIn(b"DocumentPeriodEndDate", raw)
                    self.assertIn(b"us-gaap:", raw)
                    kinds.add(b"ix:nonfraction" in raw.lower())
        self.assertEqual(kinds, {False, True})

    def test_raw_perturbation(self):
        header = dict(
            issuer_id="X",
            source_id="arbitrary",
            available_at="2021-05-05 10:01:00",
            form="10-Q",
            sector="x",
        )
        sample = b"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:x="http://www.xbrl.org/2003/instance">
        <ix:nonNumeric name="dei:DocumentFiscalYearFocus">2021</ix:nonNumeric>
        <ix:nonNumeric name="dei:DocumentFiscalPeriodFocus">Q1</ix:nonNumeric>
        <ix:nonNumeric name="dei:DocumentPeriodEndDate">March 31, 2021</ix:nonNumeric>
        <ix:nonNumeric name="dei:DocumentType">10-Q</ix:nonNumeric>
        <x:context id="good"><x:period><x:startDate>2021-01-01</x:startDate><x:endDate>2021-03-31</x:endDate></x:period></x:context>
        <x:context id="other"><x:segment/><x:period><x:startDate>2021-01-01</x:startDate><x:endDate>2021-03-31</x:endDate></x:period></x:context>
        <x:unit id="u"><x:measure>iso4217:USD</x:measure></x:unit>
        <ix:nonFraction name="us-gaap:Revenues" contextRef="other" unitRef="u" scale="6">999</ix:nonFraction>
        <ix:nonFraction name="us-gaap:Revenues" contextRef="good" unitRef="u" scale="6" decimals="-6">1,250</ix:nonFraction>
        <ix:nonFraction name="us-gaap:Revenues" contextRef="good" unitRef="u" scale="9" decimals="-8">1.3</ix:nonFraction>
        <ix:nonFraction name="us-gaap:NetIncomeLoss" contextRef="good" unitRef="u" sign="-" scale="3">5,000</ix:nonFraction>
        </html>"""
        for new, target in [(b"1,250", 1250), (b"1,271", 1271)]:
            normalized = normalize_report(header, sample.replace(b"1,250", new))
            self.assertEqual(normalized["fiscal_period"], "2021-03-31")
            actual, flags = extract_reports([normalized], {})
            self.assertEqual(flags, [])
            self.assertEqual(
                {r["metric"]: r["value"] for r in actual}, {"revenue": target, "net_income": -5}
            )
