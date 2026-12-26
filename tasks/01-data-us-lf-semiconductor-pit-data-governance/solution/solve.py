import json
from zipfile import ZipFile

from financial import extract_reports, panel_at
from guides import extract_guides, reconciliations
from research import PRED, args, load, predict, save
from source import read_raw, release_rows

FACT = "issuer_id fiscal_period fy fq available_at source_id metric tag start span value".split()
GUIDE = "issuer_id fiscal_period metric basis source_id available_at effective_at previous_id action low mid high sector tone".split()


def solve(reports, docs, schema):
    facts, checks = extract_reports(reports, schema)
    facts.extend(reconciliations(docs))
    panel = panel_at(facts, checks)
    for p in panel:
        for field in (*schema["metrics"], "gross_margin_bp", "adjusted_margin_bp", "ttm_revenue", "fcf"):
            p.setdefault(field, None)
    guidance, flags = extract_guides(docs)
    raw = {d["source_id"]: d for d in docs}
    for g in guidance:
        doc = raw[g["source_id"]]
        text = doc["html"].lower()
        g["sector"] = doc["sector"]
        g["tone"] = sum(text.count(k) for k in ("strong demand", "accelerating", "record revenue")) - sum(
            text.count(k) for k in ("weak demand", "inventory correction", "slowdown", "headwind")
        )
    return facts, guidance, panel, [dict(source_id=s, code=c) for s, c in sorted(flags | set(checks))]


def solve_archive(path, schema, cut):
    with ZipFile(path) as z:
        meta = json.loads(z.read("manifest.json"))
    return solve(read_raw(path, cut), list(release_rows(meta, cut)), schema)


def derive_targets(issuers, guidance):
    targets = []
    for issuer in issuers:
        co = issuer["issuer_id"]
        rows = [r for r in guidance if r["issuer_id"] == co]
        rev = [r for r in rows if r["metric"] == "revenue"]
        if not rev or rev[-1]["mid"] is None:
            continue
        period = rev[-1]["fiscal_period"]
        margins = {
            r["basis"]: r["mid"]
            for r in rows
            if r["metric"] == "gross_margin" and r["fiscal_period"] == period
        }
        for basis in sorted(k for k, v in margins.items() if v) or ["consolidated"]:
            targets.append(dict(issuer_id=co, fiscal_period=period, basis=basis))
    return targets


if __name__ == "__main__":
    root, out, cut = args()
    schema = json.loads((root / "schema.json").read_text())
    facts, guidance, panel, checks = solve_archive(root / "input.zip", schema, cut)
    save(out / "facts.parquet", facts, FACT)
    save(out / "guidance.parquet", guidance, GUIDE)
    save(
        out / "pit_panel.parquet",
        panel,
        [
            "issuer_id",
            "fiscal_period",
            "fy",
            "fq",
            "available_at",
            "source_id",
            *schema["metrics"],
            "gross_margin_bp",
            "adjusted_margin_bp",
            "ttm_revenue",
            "fcf",
        ],
    )
    save(out / "checks.parquet", checks, ["source_id", "code"])
    save(
        out / "predictions.parquet",
        predict(guidance, panel, derive_targets(load(root / "targets.parquet"), guidance)),
        PRED,
    )
