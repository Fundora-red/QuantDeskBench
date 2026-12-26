"""Prefix snapshots, trusted targets and target-specific cutoffs."""

import gzip
import json
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from pit import panel_at
from views import manifest


def read(path):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def business(r):
    return r["issuer_id"], r["fiscal_period"]


def target_view(t):
    return {k: t[k] for k in ("issuer_id", "fiscal_period", "basis")}


class Cases:
    def __init__(self, public, private):
        self.archives = [public / "train_raw.zip", private / "test_raw.zip"]
        train = manifest(self.archives[0])
        hidden = manifest(self.archives[1])
        self.calendar = hidden.pop("calendar")
        train.pop("calendar")
        self.raw = {k: train[k] + hidden[k] for k in train}
        self.schema = json.loads((public / "schema.json").read_text())
        labels_path = private / "raw_labels.json"
        if not labels_path.is_file():
            labels_path = private / "raw_labels.json.gz"
        self.annotations = read(labels_path)
        self.sources = {d["source_id"]: d for rows in self.raw.values() for d in rows}
        self.public = {r["source_id"] for rows in train.values() for r in rows}
        self.exclude = set(self.annotations["excluded"])
        self.targets = defaultdict(list)
        self.outcomes = {business(r): r for r in self.annotations["outcomes"]}
        self.guides = sorted(
            self.annotations["guidance"], key=lambda r: (r["available_at"], r["source_id"])
        )
        for g in self.guides:
            if g["metric"] != "revenue" or not g["mid"]:
                continue
            key = business(g)
            when = g["available_at"]
            actual = self.outcomes.get(key)
            if not actual or actual["available_at"] <= when or when[:10] >= g["fiscal_period"]:
                continue
            if g["source_id"] in self.public and actual["source_id"] not in self.public:
                continue
            if g["source_id"] not in self.public and g["source_id"] in self.exclude:
                continue
            margins = {
                r["basis"]: r["mid"]
                for r in self.guides
                if business(r) == key and r["metric"] == "gross_margin" and r["available_at"] <= when
            }
            for basis in [b for b in sorted(margins) if margins[b]] or ["consolidated"]:
                field = {"gaap": "gross_margin_bp", "non_gaap": "adjusted_margin_bp"}.get(basis)
                self.targets[when].append(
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

    def stamps(self, public=False):
        return sorted(
            t for t, targets in self.targets.items() if (targets[0]["source_id"] in self.public) == public
        )

    def snapshots(self):
        # Also probe standalone amendments, revisions and end-of-period visibility with no forecast.
        runs = set(self.stamps())
        for source, code in self.annotations["flags"]:
            if (
                source not in self.public
                and source not in self.exclude
                and code in ("amendment", "preliminary")
            ):
                runs.add(self.sources[source]["available_at"])
        runs.add(max(d["available_at"] for d in self.sources.values()))
        return sorted(runs)

    def snapshot(self, stamp):
        cutoff = (datetime.fromisoformat(stamp) + timedelta(seconds=1)).isoformat(" ")
        raw = {k: [r for r in rows if r["available_at"] <= stamp] for k, rows in self.raw.items()}
        visible = {r["source_id"] for rows in raw.values() for r in rows}
        raw["archives"] = self.archives
        from datetime import date

        through = (date.fromisoformat(stamp[:10]) + timedelta(days=105)).isoformat()
        raw["calendar"] = {
            co: [p for p in self.calendar[co] if p[0] <= through]
            for co in sorted({self.sources[k]["issuer_id"] for k in visible})
        }
        flags = {(s, c) for s, c in self.annotations["flags"] if s in visible}
        facts = [f for f in self.annotations["facts"] if f["source_id"] in visible]
        missing = []
        panel = panel_at(facts, missing)
        for p in panel:
            for field in (
                *self.schema["metrics"],
                "gross_margin_bp",
                "adjusted_margin_bp",
                "ttm_revenue",
                "fcf",
            ):
                p.setdefault(field, None)
        guides = []
        tone = {}
        for g in self.guides:
            sid = g["source_id"]
            if sid not in visible:
                continue
            doc = self.sources[sid]
            if sid not in tone:
                text = doc["html"].lower()
                tone[sid] = sum(
                    text.count(w) for w in ("strong demand", "accelerating", "record revenue")
                ) - sum(
                    text.count(w) for w in ("weak demand", "inventory correction", "slowdown", "headwind")
                )
            guides.append(dict(g, sector=doc["sector"], tone=tone[sid]))
        gold = dict(
            facts=facts,
            guidance=guides,
            pit_panel=panel,
            checks=[dict(source_id=s, code=c) for s, c in sorted(flags | set(missing))],
        )
        eligible = dict(known=visible, scored=visible - self.public - self.exclude)
        return cutoff, raw, gold, eligible
