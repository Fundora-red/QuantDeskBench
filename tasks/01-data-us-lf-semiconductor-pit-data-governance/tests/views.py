"""Allowlisted, as-of-only raw sources. No normalized reports or target assignments."""

import json
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

REPORT = {"source_id", "issuer_id", "available_at", "sector", "form"}
RELEASE = {"source_id", "issuer_id", "available_at", "sector", "html"}


def manifest(archive):
    with ZipFile(archive) as z:
        return json.loads(z.read("manifest.json"))


def validate(meta):
    for group, fields in (("reports", REPORT), ("releases", RELEASE)):
        for row in meta[group]:
            if set(row) != fields:
                raise ValueError("Unexpected public input field in " + group)
    if set(meta) != {"reports", "releases", "calendar"}:
        raise ValueError("Unexpected archive metadata")


def emit(path, meta, get_member):
    validate(meta)
    with ZipFile(path, "w") as out:
        out.writestr(
            ZipInfo("manifest.json"),
            json.dumps(meta, separators=(",", ":"), ensure_ascii=False).encode(),
            compress_type=ZIP_DEFLATED,
        )
        for item in meta["reports"]:
            key = item["source_id"]
            out.writestr(ZipInfo("filings/" + key + ".gz"), get_member(key), compress_type=ZIP_STORED)


def write_prefix(path, raw):
    from contextlib import ExitStack

    with ExitStack() as stack:
        readers = [stack.enter_context(ZipFile(p)) for p in raw["archives"]]
        index = {n: z for z in readers for n in z.namelist() if n.startswith("filings/")}

        def source(sid):
            name = "filings/" + sid + ".gz"
            return index[name].read(name)

        emit(path, {k: raw[k] for k in ("reports", "releases", "calendar")}, source)
