"""Reference extraction for quarterly consolidated guidance, in millions and basis points."""

import re
from html import unescape


def normalize(raw):
    text = unescape(re.sub(r"<[^>]+>", " ", raw)).lower()
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    text = text.replace("two percent", "2%").replace("percent", "%").replace(",", "").replace("–", "-")
    text = re.sub(r"plus or minus|\+/-|\+ / -", "±", text)
    return re.sub(r"\s+", " ", text).replace("$ ", "$").replace(" %", "%")


def amount(v, u):
    return float(v) * (1000 if u.startswith("b") else 1)


def parse(text):
    if "preliminary" in text[:170] or "preannounces" in text[:170]:
        return "preliminary", {}
    if re.search(
        r"(?:withdraws?|withdrawing) (?:its )?(?:quarterly )?(?:revenue )?(?:guidance|outlook)",
        text[:900],
    ):
        return "withdrawal", {}
    if re.search(r"(?:reaffirms?|maintains?) (?:its )?(?:revenue )?(?:guidance|outlook)", text[:350]):
        return "reaffirmed", {}
    if "high end of its previously provided guidance" in text[:1600]:
        return "upper", {}
    if "close to the low end of our original guidance" in text:
        return "lower", {}
    if "now expects consolidated non-gaap net sales" in text:
        return "reference", {}
    if "now expects consolidated net sales" in text:
        text = text[text.index("now expects consolidated net sales") :][:200]
    patterns = [
        r"(?:revenue|revenues|net sales) (?:is |are )?expected to be (?:in (?:the |a )?range of )?",
        r"expects (?:consolidated )?(?:net sales|revenue) (?:for the \w+ quarter )?to be (?:approximately |between )?",
        r"guidance for the \w+ quarter of \d{4} is revenue of ",
        r"revenues? between ",
        r"net sales ",
        r"revenue ",
        r"revenue guidance: ",
    ]
    m = re.search(
        r"(?:"
        + "|".join(patterns)
        + r")\$(\d+(?:\.\d+)?) *(billion|million|m|b)? *(±|to|and|-) *\$?(\d+(?:\.\d+)?) *(billion|million|%|m|b)",
        text,
    )
    if not m:
        point = re.search(
            r"business outlook.{0,330}?q[1-4] 20\d\d (?:gaap non-gaap |approximately ){1,4}revenue \$([\d.]+) billion",
            text,
        )
        if not point:
            return "reference", {}
        return "guidance", {("revenue", "consolidated"): (float(point[1]) * 1000,) * 2}
    a, u, op, b, v = m.groups()
    mid = amount(a, u or v)
    value = mid * float(b) / 100 if v == "%" else amount(b, v)
    bounds = (mid - value, mid + value) if op == "±" else (mid, value)
    if bounds[0] <= 0 or bounds[0] > bounds[1] or bounds[1] > bounds[0] * 2:
        return "reference", {}
    output = {("revenue", "consolidated"): bounds}
    area = text[m.end() : m.end() + 700]
    pair = re.search(
        r"gross margins are expected to be (\d+(?:\.\d+)?)% and (\d+(?:\.\d+)?)%.{0,25}± (\d+) basis points",
        area,
    )
    if pair:
        for i, basis in enumerate(("gaap", "non_gaap"), 1):
            c = float(pair[i]) * 100
            output["gross_margin", basis] = (c - float(pair[3]), c + float(pair[3]))
    else:
        duo = re.search(r"gross margin (\d+(?:\.\d+)?)% (\d+(?:\.\d+)?)%", area)
        if duo:
            for i, basis in enumerate(("gaap", "non_gaap"), 1):
                output["gross_margin", basis] = (float(duo[i]) * 100,) * 2
        for prefix, basis in [(r"(?<!non-)gaap", "gaap"), ("non-gaap", "non_gaap")]:
            part = re.search(
                prefix
                + r" gross margin (?:is expected |is estimated )?to be (?:in (?:the |a )?range of |approximately )?(\d+(?:\.\d+)?)%(?: *(±|to|-) *(\d+(?:\.\d+)?) *(%|bps|basis points))?",
                area,
            )
            if part:
                x = float(part[1]) * 100
                y = float(part[3] or 0) * (100 if part[4] == "%" else 1)
                output["gross_margin", basis] = (
                    (x - y, x + y) if part[2] == "±" else (x, y if part[2] else x)
                )
        block = re.search(r"gross (?:margin|profit)\*? (?:\d )?(.{0,130})", area)
        if block and "gaap gross" not in area:
            pairs = re.findall(r"(\d+(?:\.\d+)?)% *(to|±|-) *(\d+(?:\.\d+)?)%", block[1])
            for basis, (a, op, b) in zip(("gaap", "non_gaap"), pairs[:2]):
                x, y = float(a) * 100, float(b) * 100
                output["gross_margin", basis] = (x - y, x + y) if op == "±" else (x, y)
    pair = re.search(
        r"gaap and non-gaap operating expenses are expected to be (?:approximately )?\$([\d.]+) (million|billion) and \$([\d.]+) (million|billion)",
        area,
    )
    if pair:
        for basis, i in (("gaap", 1), ("non_gaap", 3)):
            output["opex", basis] = (amount(pair[i], pair[i + 1]),) * 2
    for prefix, basis in [(r"(?<!non-)gaap", "gaap"), ("non-gaap", "non_gaap")]:
        op = re.search(
            prefix
            + r" operating expenses are expected to be (?:approximately )?\$(\d+(?:\.\d+)?) (million|billion)",
            area,
        )
        if op:
            output["opex", basis] = (amount(op[1], op[2]),) * 2
        eps = re.search(
            prefix
            + r" (?:net income of |diluted eps (?:are|is) expected to be in (?:the|a) range of )\$(\d+(?:\.\d+)?) to \$(\d+(?:\.\d+)?)(?!\d| million| billion)",
            area,
        )
        if eps:
            output["eps", basis] = (float(eps[1]), float(eps[2]))
    return "guidance", output


def extract_guides(docs):
    latest = {}
    out = []
    flags = set()
    seen = set()
    for doc in sorted(docs, key=lambda d: (d["available_at"], d["source_id"])):
        sid = doc["source_id"]
        if sid in seen:
            flags.add((sid, "duplicate"))
            continue
        seen.add(sid)
        event, values = parse(normalize(doc["html"]))
        co, period = doc["issuer_id"], doc["fiscal_period"]
        if event in ("lower", "upper"):
            last = latest.get((co, period, "revenue", "consolidated"))
            if last:
                values["revenue", "consolidated"] = (last["low" if event == "lower" else "high"],) * 2
            else:
                event = "reference"
        if event == "withdrawal":
            values = {k[2:]: (None, None) for k in latest if k[:2] == (co, period)}
        if not values:
            flags.add((sid, event))
        if ("gross_margin", "gaap") in values and ("gross_margin", "non_gaap") in values:
            flags.add((sid, "parallel_bases"))
        for (metric, basis), (lo, hi) in values.items():
            key = co, period, metric, basis
            prev = latest.get(key)
            action = "withdrawal" if lo is None else "initial" if not prev else "revision"
            if prev and (prev["low"], prev["high"]) == (lo, hi):
                flags.add((sid, "reaffirmed"))
                continue
            row = dict(
                issuer_id=co,
                fiscal_period=period,
                metric=metric,
                basis=basis,
                source_id=sid,
                available_at=doc["available_at"],
                effective_at=doc["available_at"],
                previous_id=prev["source_id"] if prev else None,
                action=action,
                low=lo,
                high=hi,
                mid=(lo + hi) / 2 if lo is not None else None,
            )
            latest[key] = row
            out.append(row)
    return out, flags


def reconciliations(docs):
    """Only accept the first current-vs-prior percentage row of an explicit non-GAAP reconciliation."""
    found = set()
    for d in docs:
        if not d.get("reported_period") or d["source_id"] in found:
            continue
        found.add(d["source_id"])
        for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", d["html"], re.I | re.S):
            text = normalize(tr).strip()
            m = re.match(
                r"non-gaap gross (?:margin|profit)(?: percentage| - % of revenue)? (\d+(?:\.\d+)?)% [\d.]+%",
                text,
            )
            if m:
                yield dict(
                    issuer_id=d["issuer_id"],
                    fiscal_period=d["reported_period"],
                    fy=d["reported_fy"],
                    fq=d["reported_fq"],
                    source_id=d["source_id"],
                    available_at=d["available_at"],
                    tag="IRGrossMargin",
                    metric="adjusted_margin_bp",
                    span="quarter",
                    start=None,
                    value=float(m[1]) * 100,
                )
                break
