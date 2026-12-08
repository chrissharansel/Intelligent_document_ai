from types import SimpleNamespace

from app.repositories.mongo_document_repository import MongoDocumentRepository


class EmptyMongoStore:
    def find(self, kind, query=None, **kwargs):
        return []

    def distinct(self, kind, field, query=None):
        return []

    def aggregate(self, kind, pipeline):
        return []


class ExistingUVS:
    def completed_documents(self):
        return [{
            "uvs_doc_id": 731,
            "source_key": "UVS:existing:731",
            "source_document_id": None,
            "document_name": "Existing-UVS-Document.pdf",
            "document_title": "Existing UVS Document",
            "document_type": "pdf",
            "file_extension": "pdf",
            "department": "Finance",
            "category": "AP",
            "metadata": {},
            "total_chunks": 2,
            "embedding_model": "test-model",
            "embedding_dimension": 384,
        }]

    def iter_index_rows(self, embedding_model, batch_size):
        yield [SimpleNamespace(
            chunk_id=9001,
            document_id=731,
            chunk_text="Invoice approval workflow",
            page_number=1,
            section_heading="Approval",
            embedding_vector=b"\x00" * (384 * 4),
        )]

    def embedding_stamp(self, embedding_model):
        return (1, 9001, 9001)

    def get_documents(self, doc_ids):
        return {r["uvs_doc_id"]: r for r in self.completed_documents() if r["uvs_doc_id"] in set(doc_ids)}

    def get_chunks_for_doc(self, doc_id, page_number=None):
        return [{"chunk_id": 9001, "uvs_doc_id": doc_id, "chunk_text": "Invoice approval workflow"}]


def test_unmapped_existing_uvs_documents_are_not_discarded():
    repo = MongoDocumentRepository(EmptyMongoStore(), ExistingUVS())

    rows = list(repo.iter_index_rows("test-model", batch_size=2000))

    assert len(rows) == 1
    assert rows[0][0].chunk_id == 9001
    assert rows[0][0].document_id == -731

    docs = repo.completed_documents()
    assert len(docs) == 1
    assert docs[0]["document_id"] == -731
    assert docs[0]["uvs_doc_id"] == 731
    assert repo.get(-731)["document_name"] == "Existing-UVS-Document.pdf"
    assert repo.get_chunks(-731)[0]["chunk_id"] == 9001
    # The fingerprint works with no Mongo mapping at all (aggregates only).
    assert repo.index_fingerprint("test-model")[:3] == (1, 9001, 9001)
