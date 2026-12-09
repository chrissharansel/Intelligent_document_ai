"""MongoDB repositories for Copilot-owned state. All records share one collection."""
from __future__ import annotations
import re
import uuid
from datetime import datetime, timedelta


class _Base:
    def __init__(self, store): self.store = store


class MongoTermRepository(_Base):
    def list(self, *, status=None, term_type=None, source=None, search=None, document_id=None, global_only=False, offset=0, limit=200):
        q = {}
        for k,v in (("status",status),("term_type",term_type),("source",source)):
            if v: q[k]=v
        if document_id is not None: q["document_id"] = int(document_id)
        if global_only: q["document_id"] = None
        rows = self.store.find("term", q)
        if search:
            s=search.casefold(); rows=[r for r in rows if s in str(r.get("original_term","")).casefold() or s in str(r.get("expanded_term","")).casefold()]
        rows.sort(key=lambda r:(str(r.get("original_term","")).casefold(),r.get("term_id",0)))
        page = rows[offset:offset+limit]
        ids = sorted({r.get("document_id") for r in page if isinstance(r.get("document_id"), int) and r.get("document_id") >= 0})
        docs = {d["document_id"]: d.get("document_name") for d in
                self.store.find("document", {"document_id": {"$in": ids}}, projection={"document_id": 1, "document_name": 1})} if ids else {}
        for r in page: r["document_name"] = docs.get(r.get("document_id"))
        return page, len(rows)
    def active_terms(self): return self.store.find("term", {"status":"APPROVED"})
    def fingerprint(self):
        # Aggregate in MongoDB instead of loading every term into Python every few seconds.
        r = self.store.aggregate("term", [{"$group": {"_id": None, "n": {"$sum": 1}, "latest": {"$max": "$updated_date"},
                                                     "ids": {"$sum": "$term_id"}}}])
        return (r[0]["n"], r[0]["latest"], r[0]["ids"]) if r else (0, None, 0)
    def get(self, term_id): return self.store.get("term",int(term_id),"term_id")
    def find(self, original, expanded, document_id):
        for r in self.store.find("term", {"document_id":document_id}):
            if str(r.get("original_term","")).upper()==original.upper() and str(r.get("expanded_term","")).lower()==expanded.lower(): return r
        return None
    def create(self, **values):
        now=datetime.now(); values.setdefault("created_date",now); values.setdefault("updated_date",now)
        return int(self.store.insert("term",values,"term_id"))
    def update(self, term_id, **values): values["updated_date"]=datetime.now(); self.store.update("term",int(term_id),"term_id",values); return self.get(term_id) is not None
    def delete(self, term_id): return self.store.delete("term",int(term_id),"term_id")


class MongoIngestionLogRepository(_Base):
    def start(self, stage, source_document_id, document_id=None, job_id=None):
        return int(self.store.insert("ingestion_log",{"job_id":job_id,"source_document_id":source_document_id,"document_id":document_id,"processing_stage":stage,"status":"PROCESSING","started_at":datetime.now()},"log_id"))
    def finish(self, log_id, status, error=None, document_id=None):
        v={"status":status,"completed_at":datetime.now(),"error_message":(str(error)[:4000] if error else None)}
        if document_id is not None:v["document_id"]=document_id
        self.store.update("ingestion_log",int(log_id),"log_id",v)
    def list(self, *, status=None, source_document_id=None, job_id=None, limit=200):
        q={}
        if status:q["status"]=status
        if source_document_id:q["source_document_id"]=source_document_id
        if job_id:q["job_id"]=job_id
        return self.store.find("ingestion_log",q,sort=[("log_id",-1)],limit=limit)
    def create_job(self, job_type, scope, started_by):
        return int(self.store.insert("ingestion_job",{"job_type":job_type,"scope":scope,"status":"PENDING","total_documents":0,"processed_documents":0,"succeeded":0,"failed":0,"skipped":0,"started_by":started_by,"started_at":datetime.now()},"job_id"))
    def update_job(self, job_id, **values): self.store.update("ingestion_job",int(job_id),"job_id",values)
    def get_job(self, job_id): return self.store.get("ingestion_job",int(job_id),"job_id")
    def recent_jobs(self, limit=10): return self.store.find("ingestion_job",sort=[("job_id",-1)],limit=limit)
    def mark_stale_jobs(self):
        for j in self.store.find("ingestion_job", {"status":{"$in":["PENDING","RUNNING"]}}):
            self.update_job(j["job_id"],status="INTERRUPTED",completed_at=datetime.now())
        for d in self.store.find("document", {"ingestion_status":"PROCESSING"}):
            self.store.update("document",d["document_id"],"document_id",{"ingestion_status":"FAILED","error_message":"Interrupted by application restart","updated_date":datetime.now()})


class MongoAccessLogRepository(_Base):
    def __init__(self, store, documents=None):
        super().__init__(store)
        self.documents = documents      # document repository: resolves Copilot and UVS-only (-id) documents

    def log(self, document_id, action, user_id, username, ip):
        self.store.insert("access_log",{"document_id":int(document_id),"action":action,"user_id":user_id,"username":username,"client_ip":ip,"accessed_at":datetime.now()})

    def recent_documents(self,user_id=None,limit=10):
        # Latest access per document, computed in MongoDB and capped (the old code read every access log).
        match = {} if user_id is None else {"user_id": user_id}
        rows = self.store.aggregate("access_log", [
            {"$match": match}, {"$sort": {"accessed_at": -1}}, {"$limit": 2000},
            {"$group": {"_id": "$document_id", "last": {"$first": "$accessed_at"}}},
            {"$sort": {"last": -1}}, {"$limit": int(limit) * 2}])
        latest = [(r["_id"], r["last"]) for r in rows]
        if self.documents is not None:
            docs = self.documents.get_many([d for d, _ in latest])
        else:
            docs = {d["document_id"]: d for d in self.store.find("document", {"document_id": {"$in": [d for d, _ in latest]}})}
        out=[]
        for did, dt in latest:
            d = docs.get(did)
            if d: out.append({"document_id":did,"document_name":d.get("document_name"),"document_title":d.get("document_title"),"file_extension":d.get("file_extension"),"last_accessed":dt})
            if len(out) >= limit: break
        return out


class MongoChatRepository(_Base):
    def create_session(self,user_id,document_ids,title):
        sid=str(uuid.uuid4()); now=datetime.now()
        self.store.insert("chat_session",{"session_id":sid,"user_id":int(user_id),"document_id":document_ids[0] if len(document_ids)==1 else None,"document_ids":document_ids,"session_title":title[:500],"created_date":now,"updated_date":now},"session_id")
        return sid
    def get_session(self,session_id):
        rows=self.store.find("chat_session",{"session_id":session_id},limit=1); return rows[0] if rows else None
    def list_sessions(self,user_id,limit=50): return self.store.find("chat_session",{"user_id":int(user_id)},sort=[("updated_date",-1)],limit=limit)
    def add_message(self,session_id,role,content,citations=None):
        mid=self.store.insert("chat_message",{"session_id":session_id,"role":role,"message_content":content,"citations":citations,"created_date":datetime.now()},"message_id")
        self.store.col.update_one({"_id":f"chat_session:{session_id}"},{"$set":{"updated_date":datetime.now()}})
        return int(mid)
    def messages(self,session_id,limit=None):
        # With a limit, return the LAST `limit` messages in chronological order (the old query
        # returned the first ones, so long conversations sent stale history to Gemini).
        if limit:
            rows=self.store.find("chat_message",{"session_id":session_id},sort=[("message_id",-1)],limit=int(limit))
            return list(reversed(rows))
        return self.store.find("chat_message",{"session_id":session_id},sort=[("message_id",1)])
    def delete_session(self,session_id):
        self.store.col.delete_many({"kind":"chat_message","session_id":session_id})
        return self.store.delete("chat_session",session_id)


class MongoUserRepository(_Base):
    def get_by_username(self,username):
        rows=self.store.find("user",{"username_ci":username.casefold()},limit=1); return rows[0] if rows else None
    def get(self,user_id): return self.store.get("user",int(user_id),"user_id")
    def count(self): return self.store.col.count_documents({"kind":"user"})
    def create(self,username,password_hash,role="USER",full_name=None,departments=None):
        return int(self.store.insert("user",{"username":username,"username_ci":username.casefold(),"password_hash":password_hash,"role":role,"full_name":full_name,"departments":departments,"active":"Y","created_date":datetime.now()},"user_id"))
    def update(self,user_id,**values):
        if "username" in values: values["username_ci"]=values["username"].casefold()
        self.store.update("user",int(user_id),"user_id",values)
    def list(self):
        return [{k:r.get(k) for k in ("user_id","username","full_name","role","departments","active")} for r in self.store.find("user",sort=[("username",1)])]


class MongoSearchHistoryRepository(_Base):
    def add(self,user_id,query,expanded,filters,count,duration_ms):
        self.store.insert("search_history",{"user_id":user_id,"query_text":query[:1000],"expanded_query":(expanded or "")[:4000],"filters":filters,"result_count":count,"duration_ms":duration_ms,"created_date":datetime.now()},"search_id")
    def for_user(self,user_id,limit=20): return self.store.find("search_history",{"user_id":int(user_id)},sort=[("search_id",-1)],limit=limit)
    def popular(self,prefix=None,limit=8):
        match = {"result_count": {"$gt": 0}}
        if prefix:
            match["query_text"] = {"$regex": "^" + re.escape(prefix), "$options": "i"}
        rows = self.store.aggregate("search_history", [
            {"$match": match}, {"$group": {"_id": "$query_text", "n": {"$sum": 1}}},
            {"$sort": {"n": -1, "_id": 1}}, {"$limit": int(limit)}])
        return [r["_id"] for r in rows if r.get("_id")]
    def activity(self,days=14):
        # Only the creation dates of the last `days` days are read (indexed on kind + created_date).
        since=datetime.now()-timedelta(days=days); counts={}
        for r in self.store.col.find({"kind":"search_history","created_date":{"$gte":since}},{"created_date":1,"_id":0}):
            d=r.get("created_date"); key=d.strftime("%Y-%m-%d") if hasattr(d,"strftime") else str(d)[:10]; counts[key]=counts.get(key,0)+1
        return [{"date":(datetime.now()-timedelta(days=i)).strftime("%Y-%m-%d"),"searches":counts.get((datetime.now()-timedelta(days=i)).strftime("%Y-%m-%d"),0)} for i in range(days-1,-1,-1)]
    def total(self): return self.store.col.count_documents({"kind":"search_history"})


class MongoSettingsRepository(_Base):
    def get(self,key):
        rows=self.store.find("setting",{"setting_key":key},limit=1); return rows[0].get("setting_value") if rows else None
    def set(self,key,value,updated_by):
        self.store.col.update_one({"_id":f"setting:{key}"},{"$set":{"kind":"setting","setting_key":key,"setting_value":value,"updated_by":updated_by,"updated_date":datetime.now()}},upsert=True)
