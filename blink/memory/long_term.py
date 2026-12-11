"""
Long-term memory — everything stays on this Mac.

  SQLite  `facts` table: id, subject, fact, source, created_at, updated_at   (the source of truth)
  ChromaDB collection "facts" with local MiniLM embeddings                   (semantic search)

remember() de-duplicates: a fact that's nearly identical to an existing one updates it
instead of adding a copy ("my favourite colour is green" replaces "...is blue" only if the
embeddings are very close; otherwise both are kept and the newer one wins on recall).
If ChromaDB can't load, recall falls back to keyword search in SQLite.

Each turn the agent calls relevant_for_prompt(user_text) and the best matches are added
to the system prompt automatically.
"""
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path

from blink.config import settings

log = logging.getLogger("blink.memory")

DUPLICATE_DISTANCE = 0.12      # cosine distance below which two facts count as the same
RELEVANT_DISTANCE = 0.70       # measured: related 0.36-0.63, unrelated >= 0.79
FORGET_DISTANCE = 0.6


class LongTermMemory:
    def __init__(self, db_path: Path | str | None = None, chroma_dir: Path | str | None = None,
                 use_chroma: bool = True) -> None:
        self.db_path = str(db_path or settings.data_dir / "memory.db")
        self.chroma_dir = str(chroma_dir or settings.data_dir / "chroma")
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.execute("""CREATE TABLE IF NOT EXISTS facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject TEXT NOT NULL DEFAULT 'Chad',
            fact TEXT NOT NULL,
            source TEXT DEFAULT 'conversation',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL)""")
        self.conn.commit()
        self.collection = None
        self.chroma_error = ""
        if use_chroma:
            self._init_chroma()

    # ------------------------------------------------------------------ chroma
    def _init_chroma(self) -> None:
        try:
            import chromadb
            from chromadb.config import Settings as ChromaSettings
            client = chromadb.PersistentClient(path=self.chroma_dir,
                                               settings=ChromaSettings(anonymized_telemetry=False))
            self.collection = client.get_or_create_collection("facts", metadata={"hnsw:space": "cosine"})
            # Re-index anything in SQLite that Chroma doesn't have (e.g. after deleting the chroma folder).
            ids = set(self.collection.get(include=[])["ids"])
            rows = self.conn.execute("SELECT id, subject, fact FROM facts").fetchall()
            missing = [r for r in rows if str(r[0]) not in ids]
            if missing:
                self.collection.add(ids=[str(r[0]) for r in missing], documents=[r[2] for r in missing],
                                    metadatas=[{"subject": r[1]} for r in missing])
        except Exception as e:
            self.chroma_error = str(e)
            self.collection = None
            log.warning("ChromaDB unavailable, using keyword recall: %s", e)

    def _semantic(self, query: str, k: int) -> list[tuple[int, str, float]]:
        if self.collection is None or self.collection.count() == 0:
            return []
        res = self.collection.query(query_texts=[query], n_results=min(k, self.collection.count()))
        return [(int(i), doc, dist) for i, doc, dist in zip(res["ids"][0], res["documents"][0], res["distances"][0])]

    def _keyword(self, query: str, k: int) -> list[tuple[int, str, float]]:
        words = [w for w in re.findall(r"[a-z0-9']+", query.lower()) if len(w) > 2]
        rows = self.conn.execute("SELECT id, fact FROM facts ORDER BY updated_at DESC").fetchall()
        scored = []
        for fid, fact in rows:
            hits = sum(1 for w in words if w in fact.lower())
            if hits:
                scored.append((fid, fact, 1.0 - hits / max(1, len(words))))
        return sorted(scored, key=lambda x: x[2])[:k]

    # ------------------------------------------------------------------ API (sync)
    def remember(self, fact: str, subject: str = "Chad", source: str = "conversation") -> dict:
        fact = fact.strip()
        if not fact:
            return {"error": "empty fact"}
        now = time.time()
        with self._lock:
            dup = next((m for m in self._semantic(fact, 1) if m[2] < DUPLICATE_DISTANCE), None)
            if dup is None:
                exact = self.conn.execute("SELECT id FROM facts WHERE lower(fact)=lower(?)", (fact,)).fetchone()
                dup = (exact[0], fact, 0.0) if exact else None
            if dup:
                self.conn.execute("UPDATE facts SET fact=?, subject=?, updated_at=? WHERE id=?", (fact, subject, now, dup[0]))
                self.conn.commit()
                if self.collection is not None:
                    self.collection.upsert(ids=[str(dup[0])], documents=[fact], metadatas=[{"subject": subject}])
                return {"updated": dup[0], "fact": fact}
            cur = self.conn.execute("INSERT INTO facts (subject, fact, source, created_at, updated_at) VALUES (?,?,?,?,?)",
                                    (subject, fact, source, now, now))
            self.conn.commit()
            fid = cur.lastrowid
            if self.collection is not None:
                self.collection.add(ids=[str(fid)], documents=[fact], metadatas=[{"subject": subject}])
        return {"remembered": fid, "fact": fact}

    def recall(self, query: str, k: int = 5) -> list[dict]:
        with self._lock:
            matches = self._semantic(query, k) or self._keyword(query, k)
        return [{"id": i, "fact": f, "distance": round(d, 3)} for i, f, d in matches]

    def forget(self, what: str) -> dict:
        with self._lock:
            matches = self._semantic(what, 1) or self._keyword(what, 1)
            if not matches or matches[0][2] > FORGET_DISTANCE:
                return {"error": "I don't have anything like that remembered"}
            fid, fact, _ = matches[0]
            self.conn.execute("DELETE FROM facts WHERE id=?", (fid,))
            self.conn.commit()
            if self.collection is not None:
                self.collection.delete(ids=[str(fid)])
        return {"forgot": fact}

    def all_facts(self) -> list[dict]:
        rows = self.conn.execute("SELECT id, subject, fact, source, created_at, updated_at FROM facts ORDER BY updated_at DESC").fetchall()
        keys = ("id", "subject", "fact", "source", "created_at", "updated_at")
        return [dict(zip(keys, r)) for r in rows]

    # ------------------------------------------------------------------ per-turn retrieval
    async def relevant_for_prompt(self, text: str, k: int = 4) -> str:
        matches = await asyncio.to_thread(self.recall, text, k)
        good = [m for m in matches if m["distance"] <= RELEVANT_DISTANCE]
        return "\n".join(f"- {m['fact']}" for m in good)


_memory: LongTermMemory | None = None


def get_long_term() -> LongTermMemory:
    global _memory
    if _memory is None:
        _memory = LongTermMemory()
    return _memory
