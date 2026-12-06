"""Private router, registered only by the disposable composition."""
from fastapi import APIRouter,Depends,HTTPException,Request
from auth import require_auth
from reviewed_tx import execute,marker,scope_payload
from psycopg.errors import CheckViolation
from psycopg.types.json import Jsonb

from pydantic import BaseModel, Field, ConfigDict
class Reference(BaseModel):
    model_config=ConfigDict(extra="forbid")
    ref:str=Field(pattern="^[a-f0-9]{64}$")

class ReaderItem(Reference):
    record: str = Field(min_length=1,max_length=64)
    body_hash: str = Field(pattern="^[a-f0-9]{64}$")

class ReaderCheck(BaseModel):
    model_config=ConfigDict(extra="forbid")
    user_id: str = Field(min_length=1,max_length=256)
    project: str = Field(min_length=1,max_length=256)
    app: str = Field(min_length=1,max_length=256)
    items: list[ReaderItem] = Field(min_length=1,max_length=32)

class ReviewedSearch(BaseModel):
    model_config=ConfigDict(extra="forbid")
    query: str = Field(min_length=1,max_length=1024)
    user_id: str = Field(min_length=1,max_length=256)
    project: str = Field(min_length=1,max_length=256)
    app: str = Field(min_length=1,max_length=256)
    top_k: int = Field(default=5,ge=1,le=32)

def router(connect,registry,embed):
    routes=APIRouter()
    def resolve(c,request,ref, *, submitting=False):
        import hashlib,json,re
        keys=request.headers.getlist("x-api-key")
        if len(keys)!=1 or not re.fullmatch(r"rvw1_[A-Za-z0-9_-]{43}",keys[0]) or request.headers.get("authorization"):
            raise HTTPException(403)
        digest=lambda value:hashlib.sha256(value.encode("ascii")).digest()
        item=c.execute("select * from reviewed_store.resolve_reviewed(%s,%s,%s,%s)",
                       (digest(keys[0]),digest(ref),"fixture-core","disposable")).fetchone()
        if not item:raise HTTPException(404)
        scope,rid,version,project,app=item
        lock = "FOR UPDATE" if submitting else "FOR SHARE"
        if not c.execute("select 1 from binding where id=%s and scope=%s and not invalidated " + lock,(rid,scope)).fetchone():
            raise HTTPException(404)
        data={"project_id":project,"app_id":app,"operation":"memory.add","logical_key":marker(scope,rid,version)}
        expected=hashlib.sha256(json.dumps(data,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
        if expected!=ref:raise HTTPException(404)
        return (*item,ref)
    @routes.post("/reviewed/submit")
    def submit(body:Reference,request:Request):
        try:
            with connect() as c, c.transaction():
                scope,rid,version,project,app,mark=resolve(c,request,body.ref,submitting=True)
                outcome=execute(c,scope,rid,version,project,app)
        except CheckViolation as exc:
            if (exc.diag.schema_name, exc.diag.constraint_name) != ("reviewed_store", "reviewed_growth_budget"):
                raise
            raise HTTPException(409, {"code": "growth_budget_exceeded", "retryable": False}) from None
        return {"outcome":outcome}
    @routes.post("/reviewed/receipt")
    def confirm(body:Reference,request:Request):
        with connect() as c, c.transaction():
            scope,rid,version,project,app,mark=resolve(c,request,body.ref)
            row=c.execute("""select f.payload->>'data' from receipt r join binding b on b.id=%s
            join reviewed_vectors.memories f on f.id=b.id where r.token=%s and b.scope=%s and b.ver=%s and f.payload @> %s""",
            (rid,marker(scope,rid,version),scope,version,Jsonb(scope_payload(scope,project,app)))).fetchone()
        if not row:return {"state":"unknown","project":project,"app":app}
        return {"state":"committed","project":project,"app":app,"record":{"id":str(rid),"memory":row[0],"app_id":app,"metadata":{
        "_mem0_sidecar_mutation_id":mark,"_mem0_sidecar_project_id":project,"_mem0_sidecar_app_id":app}}}
    @routes.post("/reviewed/discover")
    def discover(request:Request):
        import hashlib,re
        keys=request.headers.getlist("x-api-key")
        if len(keys)!=1 or not re.fullmatch(r"rvw1_[A-Za-z0-9_-]{43}",keys[0]) or request.headers.get("authorization"):
            raise HTTPException(403)
        with connect() as c:
            ok=c.execute("select reviewed_store.reviewed_live(%s,%s,%s)",(hashlib.sha256(keys[0].encode()).digest(),"fixture-core","disposable")).fetchone()[0]
        if not ok:raise HTTPException(403)
        return {"active":True}
    @routes.post("/reviewed/search")
    def search(body:ReviewedSearch, request:Request, user=Depends(require_auth)):
        if getattr(request.state,"credential",{}).get("kind")!="core_api_key":
            raise HTTPException(403)
        vector=embed(body.query)
        expected=scope_payload(body.user_id,body.project,body.app)
        scope=(user.id,body.user_id,body.project,body.app)
        with connect() as c:
            c.execute("set local statement_timeout='1200ms'")
            rows=c.execute("""select distinct m.id,m.payload->>'data',
                m.vector operator(public.<=>) %s::public.vector as distance
                from reviewed_store.reader_references(%s,%s,%s,%s) r
                cross join lateral reviewed_store.current_reader(%s,r.ref) g
                join reviewed_vectors.memories m on m.id=g.record
                where g.subject=%s and g.project=%s and g.app=%s
                and m.payload-'data'=%s and jsonb_typeof(m.payload->'data')='string'
                order by distance,m.id limit %s""",
                (str(vector),*scope,*scope,Jsonb(expected),body.top_k)).fetchall()
        return {"results":[{"id":str(mid),"memory":body_text} for mid,body_text,_ in rows]}
    @routes.post("/reviewed/current-reader")
    def current_reader(body:ReaderCheck, request:Request, user=Depends(require_auth)):
        import hashlib
        if getattr(request.state,"credential",{}).get("kind")!="core_api_key":
            raise HTTPException(403)
        hashes=[hashlib.sha256(item.ref.encode("ascii")).digest() for item in body.items]
        decisions=[False]*len(hashes)
        expected=scope_payload(body.user_id,body.project,body.app)
        with connect() as c:
            c.execute("set local statement_timeout='1200ms'")
            rows=c.execute("""select i.n,g.record,m.payload from
              unnest(%s::bytea[]) with ordinality as i(ref,n)
              cross join lateral reviewed_store.current_reader(%s,i.ref) g
              join reviewed_vectors.memories m on m.id=g.record
              where g.subject=%s and g.project=%s and g.app=%s""",
              (hashes,user.id,body.user_id,body.project,body.app)).fetchall()
            seen=set()
            for n,rid,payload in rows:
                if n in seen:raise HTTPException(503,"Ambiguous reviewed binding")
                seen.add(n)
                item=body.items[n-1]
                if str(rid)!=item.record or set(payload)!=set(expected)|{"data"}:continue
                if not all(payload[k]==v for k,v in expected.items()):continue
                text=payload.get("data")
                decisions[n-1]=isinstance(text,str) and hashlib.sha256(text.encode()).hexdigest()==item.body_hash
        return {"decisions":decisions}
    return routes

def configure(app, get_memory, *, reviewed_pool=None, ordinary_logins=()):
    import os
    from contextlib import contextmanager
    from mem0.vector_stores.pgvector import PGVector, PSYCOPG_VERSION
    mode=os.environ.get("MEM0_REVIEWED_MODE","off")
    if mode=="off":return
    expected=os.environ.get("MEM0_REVIEWED_CLUSTER_ID","")
    from uuid import UUID
    enrollment=UUID(os.environ["MEM0_REVIEWED_ENROLLMENT"])
    if (mode!="pooled" or not expected.isdecimal() or PSYCOPG_VERSION!=3
            or os.environ.get("MEM0_REVIEWED_FIXTURE_DSN")
            or os.environ.get("AUTH_DISABLED","").lower() in ("true","1","yes","on")):
        raise RuntimeError("unsupported reviewed configuration")
    owns_pool = reviewed_pool is None
    if owns_pool:
        from psycopg_pool import ConnectionPool
        service = os.environ["MEM0_REVIEWED_PG_SERVICE"]
        if not service.isascii() or not service.isidentifier():
            raise RuntimeError("Invalid dedicated libpq service name")
        ordinary_logins = tuple(os.environ[key] for key in (
            "MEM0_ORDINARY_CORE_LOGIN", "MEM0_SHARED_SIDECAR_LOGIN", "MEM0_INDEX_LOGIN"))
        with get_memory().vector_store.connection_pool.connection() as ordinary:
            if ordinary.execute("select session_user,current_database()").fetchone() != (
                    ordinary_logins[0], os.environ["POSTGRES_DB"]):
                raise RuntimeError("Unexpected ordinary Core connection")
        reviewed_pool = ConnectionPool(
            kwargs={"service": service, "connect_timeout": 3, "options":
                    "-c statement_timeout=1500 -c lock_timeout=1000"},
            min_size=1, max_size=4, timeout=3, open=False)
        reviewed_pool.open(wait=True, timeout=3)
    @contextmanager
    def connect():
        if reviewed_pool is None or reviewed_pool is get_memory().vector_store.connection_pool:
            raise HTTPException(503,"Separate reviewed pool required")
        with reviewed_pool.connection() as c, c.transaction():
            role=c.execute("""select session_user=current_user and current_user='reviewed_collection_service'
                and not (rolsuper or rolbypassrls or rolcreaterole or rolcreatedb or rolreplication)
                and not exists(select 1 from pg_auth_members where member=r.oid)
                and not has_table_privilege(current_user,'public.memories','SELECT,INSERT,UPDATE,DELETE')
                and not has_schema_privilege(current_user,'reviewed_vectors','CREATE')
                from pg_roles r where rolname=current_user""").fetchone()
            if role != (True,):
                raise HTTPException(503,"Reviewed role unavailable")
            from reader_topology import require_reader_isolation
            require_reader_isolation(c, ordinary_logins)
            current=c.execute("select to_regclass('reviewed_vectors.memories')::oid").fetchone()[0]
            c.execute("set local search_path=reviewed_store,pg_catalog")
            identity=c.execute("select reviewed_store.cluster_id(),collection::oid,enrollment from reviewed_store.installation where singleton").fetchone()
            if identity!=(expected,current,enrollment):
                raise HTTPException(503,"Reviewed store unavailable")
            yield c
    try:
        with connect() as connection:
            if owns_pool and connection.execute("select current_database()").fetchone()[0] != os.environ["POSTGRES_DB"]:
                raise RuntimeError("Unexpected dedicated database")
    except BaseException:
        if owns_pool:
            reviewed_pool.close()
        raise
    if owns_pool:
        app.add_event_handler("shutdown", reviewed_pool.close)
    app.include_router(router(connect,None,lambda query:get_memory().embedding_model.embed(query,"search")))
