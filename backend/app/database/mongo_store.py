"""Single-collection MongoDB persistence for all Copilot-owned application state.

The only Oracle writes in production are to the pre-existing UVS_* tables.
"""
from __future__ import annotations

from datetime import datetime
from pymongo import MongoClient, ReturnDocument


class MongoStateStore:
    def __init__(self, uri: str, database: str, collection: str = "copilot_state", client=None):
        if not uri:
            raise ValueError("MONGO_URI is required when APP_STORE_BACKEND=mongodb")
        self.client = client or MongoClient(uri, serverSelectionTimeoutMS=8000)
        self.db = self.client[database]
        self.collection_name = collection
        self.col = self.db[collection]
        self._owns_client = client is None
        # One collection only. This index is inside that collection, not another table/collection.
        self.col.create_index([("kind", 1), ("updated_date", -1)], name="kind_updated_idx")

    def health(self):
        self.client.admin.command("ping")
        return {"status": "ok", "backend": "mongodb", "database": self.db.name,
                "collection": self.collection_name, "collection_exists": self.collection_name in self.db.list_collection_names()}

    def next_id(self, name: str) -> int:
        row = self.col.find_one_and_update({"_id": f"counter:{name}"}, {"$inc": {"value": 1}},
                                           upsert=True, return_document=ReturnDocument.AFTER)
        return int(row["value"])

    def insert(self, kind: str, values: dict, id_field: str | None = None) -> int | str:
        data = dict(values)
        ident = data.get(id_field) if id_field else None
        if id_field and ident is None:
            ident = self.next_id(id_field)
            data[id_field] = ident
        key = f"{kind}:{ident}" if ident is not None else f"{kind}:{self.next_id(kind)}"
        data.update({"_id": key, "kind": kind, "created_date": data.get("created_date", datetime.now())})
        self.col.insert_one(data)
        return ident if ident is not None else key

    def get(self, kind: str, ident, id_field: str | None = None):
        if id_field:
            row = self.col.find_one({"_id": f"{kind}:{ident}"})
        else:
            row = self.col.find_one({"_id": ident, "kind": kind})
        return self.clean(row)

    @staticmethod
    def clean(row):
        if not row:
            return None
        row = dict(row)
        row.pop("_id", None)
        row.pop("kind", None)
        return row

    def update(self, kind: str, ident, id_field: str, values: dict):
        values = dict(values)
        values.pop("_id", None)
        values.pop("kind", None)
        self.col.update_one({"_id": f"{kind}:{ident}"}, {"$set": values})

    def delete(self, kind: str, ident, id_field: str | None = None) -> bool:
        key = f"{kind}:{ident}"
        return self.col.delete_one({"_id": key, "kind": kind}).deleted_count > 0

    def find(self, kind: str, query: dict | None = None, **kwargs):
        q = {"kind": kind}
        if query:
            q.update(query)
        return [self.clean(x) for x in self.col.find(q, **kwargs)]

    def close(self):
        if self._owns_client:
            self.client.close()
