"""Long-term memory: SQLite + ChromaDB (real local embeddings) and keyword fallback."""
import pytest

from blink.memory.long_term import LongTermMemory


@pytest.fixture(scope="module")
def mem(tmp_path_factory):
    d = tmp_path_factory.mktemp("mem")
    m = LongTermMemory(d / "memory.db", d / "chroma")
    assert m.collection is not None, m.chroma_error
    m.remember("Chad's mom's birthday is March 3rd")
    m.remember("Chad works shifts at the restaurant on weekends")
    m.remember("Chad's favourite coffee is a flat white")
    return m


def test_semantic_recall(mem):
    top = mem.recall("when is my mother's birthday?", 3)[0]
    assert "March 3rd" in top["fact"]


def test_duplicate_updates_instead_of_adding(mem):
    before = len(mem.all_facts())
    r = mem.remember("Chad's favourite coffee is a flat white.")
    assert "updated" in r and len(mem.all_facts()) == before


async def test_relevant_for_prompt_filters_unrelated(mem):
    assert "flat white" in await mem.relevant_for_prompt("grab me my usual coffee order")
    assert await mem.relevant_for_prompt("what is the capital of Peru") == ""


def test_forget(mem, tmp_path):
    r = mem.forget("the restaurant shifts")
    assert "restaurant" in r["forgot"]
    assert all("restaurant" not in f["fact"] for f in mem.all_facts())
    assert "error" in mem.forget("quantum physics lecture notes")


def test_keyword_fallback_without_chroma(tmp_path):
    m = LongTermMemory(tmp_path / "m.db", use_chroma=False)
    m.remember("Chad drives a blue Honda Civic")
    assert "Honda" in m.recall("what car do I drive honda")[0]["fact"]


def test_sqlite_schema(mem):
    cols = [r[1] for r in mem.conn.execute("PRAGMA table_info(facts)")]
    assert cols == ["id", "subject", "fact", "source", "created_at", "updated_at"]
