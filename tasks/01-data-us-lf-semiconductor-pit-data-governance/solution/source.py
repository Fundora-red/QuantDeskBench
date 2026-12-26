"""Parse the complete, unmodified filing in each archive member."""

import gzip
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET
from zipfile import ZipFile


def local(tag):
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def text(node):
    return " ".join("".join(node.itertext()).split())


def iso(s):
    s = s.replace(",", "").replace(".", "")
    for fmt in ("%Y-%m-%d", "%B %d %Y", "%b %d %Y", "%m/%d/%Y", "%d %B %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError("Invalid DEI date: " + s)


def normalize_report(doc, raw):
    root = ET.fromstring(raw)
    contexts = {}
    units = {}
    headers = {}
    for node in root.iter():
        if node.tag.endswith("}context"):
            if any(t.tag.endswith(("}segment", "}scenario")) for t in node.iter()):
                continue
            dates = {
                local(t.tag): t.text
                for t in node.iter()
                if t.tag.endswith(("}instant", "}startDate", "}endDate"))
            }
            contexts[node.get("id")] = (
                dates.get("startDate"),
                dates.get("endDate", dates.get("instant")),
            )
        elif node.tag.endswith("}unit"):
            measures = [
                local(t.text.strip()).lower()
                for t in node.iter()
                if t.tag.endswith("}measure") and t.text
            ]
            units[node.get("id")] = "/".join(measures)
        elif "Document" in node.get("name", node.tag):
            name = local(node.get("name", node.tag))
            if name in (
                "DocumentFiscalYearFocus",
                "DocumentFiscalPeriodFocus",
                "DocumentPeriodEndDate",
                "DocumentType",
            ):
                headers.setdefault(name, text(node))
    fq = {"Q1": 1, "Q2": 2, "Q3": 3, "FY": 4}[headers["DocumentFiscalPeriodFocus"]]
    fy = int(headers["DocumentFiscalYearFocus"])
    end = iso(headers["DocumentPeriodEndDate"])
    observations = {}
    for node in root.iter():
        unit = units.get(node.get("unitRef"))
        if unit not in ("usd", "usd/shares"):
            continue
        concept = node.get("name", node.tag)
        if not (concept.startswith("us-gaap:") or "/us-gaap/" in concept):
            continue
        context = contexts.get(node.get("contextRef"))
        if not context or context[1] != end:
            continue
        if node.get("{http://www.w3.org/2001/XMLSchema-instance}nil") in ("true", "1"):
            continue
        tag = local(concept)
        if (tag == "EarningsPerShareDiluted") != (unit == "usd/shares"):
            continue
        start = context[0]
        if start:
            days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
            if not (75 <= days <= 106 or abs(days - 91 * fq) <= 16):
                continue
        s = text(node).replace(",", "").replace(" ", "").replace("−", "-")
        if s in ("—", "–", "-") or "zero" in node.get("format", "").lower():
            s = "0"
        try:
            number = Decimal(s).scaleb(int(node.get("scale", "0")))
        except (InvalidOperation, ValueError):
            continue
        if number.is_finite():
            precision = node.get("decimals", "0")
            rank = 100 if precision == "INF" else int(precision)
            bucket = observations.setdefault((tag, start), {})
            bucket.setdefault(rank, set()).add(float(-number if node.get("sign") == "-" else number))
    values = [
        (tag, start, v)
        for (tag, start), levels in observations.items()
        for v in sorted(levels[max(levels)])
    ]
    return dict(doc, form=headers["DocumentType"], fy=fy, fq=fq, fiscal_period=end, values=values)


def attach_periods(documents, calendar):
    from guides import normalize

    for d in documents:
        day = date.fromisoformat(d["available_at"][:10])
        periods = calendar[d["issuer_id"]]
        past = [r for r in periods if r[0] < day.isoformat()]
        upcoming = [r for r in periods if r[0] > day.isoformat()]
        prefix = normalize(d["html"])[:170]
        preliminary = "preliminary" in prefix
        choices = past[-1:] if preliminary else upcoming[:1]
        if not choices:
            continue
        row = dict(d, fiscal_period=choices[0][0])
        if (
            past
            and not preliminary
            and "guidance" not in prefix
            and (day - date.fromisoformat(past[-1][0])).days <= 85
        ):
            row.update(reported_period=past[-1][0], reported_fy=past[-1][1], reported_fq=past[-1][2])
        yield row


def read_raw(archive, cutoff):
    with ZipFile(archive) as z:
        meta = json.loads(z.read("manifest.json"))
        for r in meta["reports"]:
            if r["available_at"] < cutoff:
                yield normalize_report(r, gzip.decompress(z.read("filings/" + r["source_id"] + ".gz")))


def release_rows(meta, cutoff):
    docs = [r for r in meta["releases"] if r["available_at"] < cutoff]
    return list(attach_periods(docs, meta["calendar"]))
