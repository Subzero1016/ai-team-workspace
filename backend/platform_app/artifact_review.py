import codecs
import csv
from difflib import unified_diff
from io import StringIO
from itertools import islice
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field

from .access import audit, get
from .api import DB, Org, app, list_kind
from .db import put, view
from .project_api import store_artifact
from .storage import store


def sample(org, row):
    raw = store.read(org, row.id, 24_000)
    if b"\0" in raw:
        return None
    try:
        return codecs.getincrementaldecoder("utf-8-sig")().decode(raw, final=len(raw) < 24000)
    except UnicodeDecodeError:
        return None


@app.get("/artifacts/{key}/review")
def review(key: str, db: DB, org: Org):
    row = get(db, org, "artifact", key)
    body = sample(org, row)
    diff = ""
    if body is not None and row.data.get("previous"):
        previous = get(db, org, "artifact", row.data["previous"], project=row.project, agent=row.agent)
        old = sample(org, previous)
        if old is not None:
            diff = "\n".join(
                islice(
                    unified_diff(
                        old.splitlines(), body.splitlines(), fromfile="上一版", tofile="当前版", lineterm=""
                    ),
                    250,
                )
            )
    table = []
    suffix = Path(row.data["name"]).suffix.lower()
    if suffix in (".docx", ".xlsx"):
        body, table = office_preview(store.read(org, key, 8_000_001), suffix)
    if body and suffix in (".csv", ".tsv"):
        table = [
            r[:16]
            for r in islice(csv.reader(StringIO(body), delimiter="," if suffix == ".csv" else "\t"), 30)
        ]
    return {
        "text": body,
        "diff": diff,
        "table": table,
        "truncated": row.data["size"] > 24000,
        "comments": list_kind(db, org, "artifact_comment", project=row.project, agent=row.agent, parent=key),
    }


class Comment(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@app.post("/artifacts/{key}/comments")
def comment(key: str, value: Comment, db: DB, org: Org):
    row = get(db, org, "artifact", key)
    return view(
        put(
            db,
            org,
            "artifact_comment",
            {"text": value.text},
            parent=key,
            agent=row.agent,
            project=row.project,
        )
    )


@app.post("/artifacts/{key}/restore")
def restore(key: str, db: DB, org: Org):
    row = get(db, org, "artifact", key)
    if not row.data.get("previous"):
        raise HTTPException(409, "此文件没有前一版")
    old = get(db, org, "artifact", row.data["previous"], agent=row.agent, project=row.project)
    # A repeated click on the same reviewed version reuses its restoration.
    db.refresh(row, with_for_update=True)
    if row.data.get("restored_as"):
        return view(get(db, org, "artifact", row.data["restored_as"]))
    result = store_artifact(
        db, org, row.project, row.agent, row.data["name"], store.read(org, old.id, 8_000_001), row.parent
    )
    row.data = {**row.data, "restored_as": result.id}
    audit(db, org, "artifact.restore", target=result.id, source=old.id, project=row.project, agent=row.agent)
    return view(result)


def office_preview(raw, suffix):
    """Read only bounded XML parts, without rendering external links or embedded objects."""
    import re
    from io import BytesIO
    from xml.etree import ElementTree
    from zipfile import BadZipFile, ZipFile

    try:
        with ZipFile(BytesIO(raw)) as package:

            def xml(part):
                info = package.getinfo(part)
                if info.file_size > 2_000_000:
                    raise ValueError("oversized XML")
                with package.open(info) as stream:
                    body = stream.read(2_000_001)
                source = body.decode("utf-8-sig")
                if len(body) > 2_000_000 or "<!DOCTYPE" in source or "<!ENTITY" in source or "\x00" in source:
                    raise ValueError("unsupported XML")
                return ElementTree.fromstring(source)

            if suffix == ".docx":
                root = xml("word/document.xml")
                paragraphs = (
                    "".join(x.text or "" for x in p.iterfind(".//{*}t")) for p in root.iterfind(".//{*}p")
                )
                return "\n".join(islice(paragraphs, 200))[:24000], []
            sheets = sorted(n for n in package.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
            if not sheets:
                return None, []
            shared = []
            if "xl/sharedStrings.xml" in package.namelist():
                shared = [
                    "".join(x.text or "" for x in item.iterfind(".//{*}t"))
                    for item in xml("xl/sharedStrings.xml").iterfind("{*}si")
                ]
            table = []
            for row in islice(xml(sheets[0]).iterfind(".//{*}sheetData/{*}row"), 30):
                values = [""] * 16
                for cell in row.iterfind("{*}c"):
                    col = re.match(r"[A-Z]+", cell.get("r", ""))
                    if not col:
                        continue
                    n = 0
                    for letter in col[0]:
                        n = n * 26 + ord(letter) - 64
                    if n > 16:
                        continue
                    value = cell.findtext("{*}v", "")
                    if cell.get("t") == "s":
                        value = shared[int(value)] if value.isdecimal() and int(value) < len(shared) else ""
                    if cell.get("t") == "inlineStr":
                        value = "".join(t.text or "" for t in cell.iterfind(".//{*}t"))
                    values[n - 1] = value[:1000]
                while values and not values[-1]:
                    values.pop()
                table.append(values)
            return None, table
    except (
        BadZipFile,
        KeyError,
        ValueError,
        RuntimeError,
        ElementTree.ParseError,
        OSError,
        NotImplementedError,
    ):
        return None, []
