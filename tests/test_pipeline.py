from collections import defaultdict

from searchbench.config import Settings
from searchbench.models import Acl, SourceDoc
from searchbench.pipeline import ingest, load_manifest_records


def _docx(text: str) -> bytes:
    import io
    from docx import Document
    d = Document()
    d.add_heading("Sección", 1)
    d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


class FakeSink:
    def __init__(self):
        self.calls = defaultdict(list)

    def replace_document(self, doc_id, chunks):
        self.calls["replace"].append(doc_id)

    def update_acl(self, doc_id, acl):
        self.calls["acl"].append(doc_id)

    def delete_document(self, doc_id):
        self.calls["delete"].append(doc_id)


class FakeSource:
    full_enumeration = True

    def __init__(self, docs):
        self.docs = docs

    def documents(self, extensions, incremental=False):
        return iter(self.docs)


def _doc(doc_id, version, acl, text="Texto de prueba."):
    data = _docx(text)
    return SourceDoc(source="azurefiles", doc_id=doc_id, name=f"{doc_id}.docx", path=f"/s/{doc_id}.docx",
                     url="u", modified="", size=len(data), fetch=lambda: data, acl=acl, version=version)


def test_incremental_ingest(tmp_path, monkeypatch):
    import searchbench.embed as emb
    monkeypatch.setattr(emb, "embed", lambda texts, s: [[0.0] for _ in texts])
    s = Settings()
    m1 = str(tmp_path / "m1.jsonl")
    sink = FakeSink()
    docs = [_doc("a" * 32, "v1", Acl({"g:1"})), _doc("b" * 32, "v1", Acl({"g:1"})), _doc("c" * 32, "v1", Acl({"g:1"}))]
    stats = ingest(s, "azurefiles", manifest_path=m1, sinks=[sink], src=FakeSource(docs))
    assert stats["indexed"] == 3 and len(sink.calls["replace"]) == 3
    prev = load_manifest_records(m1)

    # second run: a unchanged, b ACL changed only, c content changed, d new, and one file vanished
    sink2 = FakeSink()
    prev["e" * 32] = {"doc_id": "e" * 32, "source": "azurefiles", "status": "indexed", "version": "v1",
                      "acl": {"allow": ["g:1"]}}
    docs2 = [_doc("a" * 32, "v1", Acl({"g:1"})), _doc("b" * 32, "v1", Acl({"g:2"})),
             _doc("c" * 32, "v2", Acl({"g:1"}), "Nuevo texto."), _doc("d" * 32, "v1", Acl({"g:1"}))]
    m2 = str(tmp_path / "m2.jsonl")
    stats = ingest(s, "azurefiles", manifest_path=m2, sinks=[sink2], src=FakeSource(docs2),
                   incremental=True, previous=prev)
    assert stats["unchanged"] == 1 and stats["acl_updated"] == 1 and stats["indexed"] == 2 and stats["deleted"] == 1
    assert sink2.calls["acl"] == ["b" * 32]
    assert sorted(sink2.calls["replace"]) == ["c" * 32, "d" * 32]
    assert sink2.calls["delete"] == ["e" * 32]
    after = load_manifest_records(m2)
    assert set(after) == {"a" * 32, "b" * 32, "c" * 32, "d" * 32}          # complete manifest
    assert after["b" * 32]["acl"]["allow"] == ["g:2"] and after["a" * 32]["chunks"] == 1


def test_error_keeps_previous_acl_in_oracle(tmp_path):
    def boom():
        raise IOError("network")
    prev = {"a" * 32: {"doc_id": "a" * 32, "source": "azurefiles", "status": "indexed", "version": "v1",
                       "acl": {"allow": ["g:1"]}, "chunks": 2}}
    d = SourceDoc("azurefiles", "a" * 32, "a.docx", "/a.docx", "u", "", 1, fetch=boom, acl=Acl({"g:1"}), version="v2")
    stats = ingest(Settings(), "azurefiles", manifest_path=str(tmp_path / "m.jsonl"), sinks=[FakeSink()],
                   src=FakeSource([d]), incremental=True, previous=prev)
    rec = load_manifest_records(str(tmp_path / "m.jsonl"))["a" * 32]
    assert stats["error"] == 1 and rec["stale_in_index"] and rec["acl"]["allow"] == ["g:1"] and rec["chunks"] == 2
