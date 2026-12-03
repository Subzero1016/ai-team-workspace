"""Bounded vector recall with authoritative PostgreSQL scope and version filtering."""

import hashlib
import math
import os
from collections import Counter

from sqlalchemy import func, select, text

from .access import audit
from .db import DATA, Record


def hash_embed(value):
    value = " ".join(value.casefold().split())
    slots = [0.0] * 256
    for length in (1, 2, 3):
        for piece, count in Counter(value[i : i + length] for i in range(len(value) - length + 1)).items():
            digest = hashlib.blake2b(piece.encode(), digest_size=4).digest()
            index = int.from_bytes(digest[:2], "little") % len(slots)
            slots[index] += (1 if digest[2] & 1 else -1) * math.log1p(count)
    norm = math.sqrt(sum(part * part for part in slots)) or 1
    return [part / norm for part in slots]


def embedding():
    model = os.getenv("EMBEDDING_MODEL")
    if not model:
        return "hash-v1", lambda values: [hash_embed(value) for value in values]
    from openai import OpenAI

    address = os.getenv("EMBEDDING_BASE_URL", "https://api.openai.com/v1")
    key = os.getenv("EMBEDDING_API_KEY")
    if not key:
        raise ValueError("Embedding 配置缺少独立密钥")
    profile = hashlib.sha256(f"{address}|{model}".encode()).hexdigest()[:20]

    def embed(values):
        with OpenAI(api_key=key, base_url=address, timeout=8, max_retries=0) as client:
            reply = client.embeddings.create(model=model, input=[value[:6000] for value in values])
            return [item.embedding for item in sorted(reply.data, key=lambda item: item.index)]

    return profile, embed


def recall_scope(db, org, project, agent, query, *, conversation=None):
    active = (
        select(Record)
        .filter_by(org=org, kind="chat_summary" if conversation else "memory", project=project, agent=agent)
        .where(func.coalesce(Record.data["active"].as_boolean(), True))
    )
    if conversation:
        active = active.filter_by(parent=conversation)
    if not db.scalar(active.with_only_columns(Record.id).limit(1)):
        return []
    from crewai.memory.storage.lancedb_storage import LanceDBStorage
    from crewai.memory.types import MemoryRecord

    profile, embed = embedding()
    scope = f"{org}/{project or 'personal'}/{agent or 'shared'}/{profile}"
    if conversation:
        scope += "/chat/" + conversation
    lock = int.from_bytes(hashlib.sha256(scope.encode()).digest()[:8], "big", signed=True)
    db.execute(text("select pg_advisory_xact_lock(:lock)"), {"lock": lock})
    metadata = active.with_only_columns(Record.id, Record.data["version"].as_integer()).order_by(Record.id)
    versions = {f"{ident}-{version or 1}": ident for ident, version in db.execute(metadata)}
    if not versions:
        return []
    path = DATA / "vectors" / scope
    storage = LanceDBStorage(path=path, compact_every=0)
    # A stamp accelerates reconciliation only. PostgreSQL authorizes every returned version.
    digest = hashlib.sha256("\n".join(versions).encode()).hexdigest()
    stamp = path / "indexed-versions"
    if not stamp.exists() or stamp.read_text() != digest or storage.count("/authorized") != len(versions):
        stamp.unlink(missing_ok=True)
        indexed = set()
        offset = 0
        while batch := storage.list_records(scope_prefix="/authorized", limit=500, offset=offset):
            indexed.update(item.id for item in batch)
            offset += len(batch)
            if len(batch) < 500:
                break
        obsolete = indexed - versions.keys()
        if obsolete:
            storage.delete(record_ids=sorted(obsolete))
        missing = [key for key in versions if key not in indexed]
        for offset in range(0, len(missing), 64):
            keys = missing[offset : offset + 64]
            rows = {
                row.id: row
                for row in db.scalars(active.where(Record.id.in_([versions[key] for key in keys])))
            }
            # A concurrent correction can change a version after metadata was read.
            keys = [
                key
                for key in keys
                if versions[key] in rows
                and key == f"{versions[key]}-{rows[versions[key]].data.get('version', 1)}"
            ]
            if keys:
                vectors = embed([rows[versions[key]].data["text"] for key in keys])
                storage.save(
                    [
                        MemoryRecord(id=key, content=versions[key], scope="/authorized", embedding=vector)
                        for key, vector in zip(keys, vectors, strict=True)
                    ]
                )
        temporary = stamp.with_suffix(".tmp")
        temporary.write_text(digest)
        temporary.replace(stamp)
    hits = storage.search(embed([query])[0], scope_prefix="/authorized", limit=6)
    ranked = [hit.id for hit, _ in hits if hit.id in versions]
    rows = {
        f"{row.id}-{row.data.get('version', 1)}": row
        for row in db.scalars(
            active.where(Record.id.in_([versions[key] for key in ranked])).execution_options(
                populate_existing=True
            )
        )
    }
    result = [rows[key] for key in ranked if key in rows]
    if conversation:
        import re

        # Search source text too, so exact identifiers do not depend on vector top-k.
        terms = re.findall(r"[a-zA-Z0-9_-]{2,64}|[一-龥]{2,}", query)[:8]
        words = list(
            dict.fromkeys(t[i : i + 2] for t in terms if re.search("[一-龥]", t) for i in range(len(t) - 1))
        )[:20]
        keywords = [*terms, *words]
        from sqlalchemy import or_

        clauses = [
            Record.data["pinned"].as_boolean().is_(True),
            *(Record.data["text"].as_string().icontains(t, autoescape=True) for t in keywords),
        ]
        lexical = db.scalars(
            active.where(or_(*clauses))
            .order_by(Record.data["pinned"].as_boolean().desc(), Record.created.desc())
            .limit(32)
        ).all()
        scores = {hit.id: score for hit, score in hits}
        candidates = {r.id: r for r in [*result, *lexical]}

        def rank(r):
            content = r.data["text"].casefold()
            overlap = sum(min(len(t), 8) for t in keywords if t.casefold() in content)
            similarity = scores.get(f"{r.id}-{r.data['version']}", 0)
            return (bool(r.data.get("pinned")), overlap, similarity)

        result = sorted(
            (r for r in candidates.values() if any(rank(r)[:2]) or rank(r)[2] >= 0.58), key=rank, reverse=True
        )[:3]
    audit(db, org, "memory.recall", project=project, agent=agent, matches=[row.id for row in result])
    return result


def runtime_memory(db, run, query, private, membership):
    scopes = []
    if private:
        scopes.append((run.project, run.agent))
    if run.project and membership.get("knowledge"):
        scopes.append((run.project, ""))
    if membership.get("org_knowledge"):
        scopes.append(("", ""))
    return [
        {
            "id": row.id,
            "text": row.data["text"][:4000],
            "private": bool(agent),
            "version": row.data.get("version", 1),
            "source": row.data.get("source", "publication"),
        }
        for project, agent in scopes
        for row in recall_scope(db, run.org, project, agent, query)
    ]
