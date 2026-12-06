import os,sys,uuid
from pathlib import Path
from types import SimpleNamespace
from contextlib import ExitStack
base=Path(os.environ.get("REVIEWED_SOURCE_ROOT",Path(__file__).resolve().parents[5]))
sys.path[:0]=list(map(str,(base/'mem0/server',base/'mem0',base/'mem0-platform-sidecar/src',base/'mem0-oss-mcp/src')))
import psycopg,httpx
from psycopg_pool import ConnectionPool
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import auth,db
from models import APIKey,User
from reviewed_http import configure
from reviewed_tx import marker
from mem0_sidecar.core.memory_ops import _operation_marker
from listener import app_listener
from credential import issue,digest
from mem0_sidecar.http_adapter.app import create_app
from mem0_sidecar.config import SidecarSettings
from mem0.memory.main import Memory,MemoryConfig
from mem0.vector_stores.pgvector import PGVector
from psycopg.conninfo import make_conninfo
import server_state
from tempfile import TemporaryDirectory
with ExitStack() as stack:
    tmp=stack.enter_context(TemporaryDirectory())
    operator=stack.enter_context(psycopg.connect(autocommit=True))
    operator.execute('set search_path=reviewed_store,public')
    factory=sessionmaker(create_engine('postgresql+psycopg://',creator=lambda:psycopg.connect(dbname='authfixture')),expire_on_commit=False)
    db.Base.metadata.create_all(factory.kw['bind'])
    db.SessionLocal=auth.SessionLocal=factory
    os.environ.update(JWT_SECRET='x'*48,ADMIN_API_KEY='y'*48)
    auth.JWT_SECRET='x'*48;auth.ADMIN_API_KEY='y'*48
    with factory() as session:
        user=User(name='reader',email='reader@invalid.test',password_hash='unused',role='user')
        session.add(user);session.flush()
        key,prefix,h=auth.generate_api_key()
        session.add(APIKey(created_by=user.id,key_prefix=prefix,key_hash=h,label='fixture'));session.commit()
    store=PGVector('postgres','memories',3,'','',None,None,False,False,connection_string=make_conninfo(host=os.environ['PGHOST'],dbname='postgres',user='core_ordinary'))
    ordinary=object.__new__(Memory)
    ordinary.vector_store=store
    ordinary.embedding_model=SimpleNamespace(embed=lambda *args,**kwargs:[1.,0.,0.])
    ordinary.config=MemoryConfig();ordinary.api_version='v1.1';ordinary.reranker=None;ordinary.retrieval_policy=ordinary.config.retrieval
    server_state.initialize_state=lambda config:None
    server_state.get_memory_instance=lambda:ordinary
    import logging
    original_factory=logging.getLogRecordFactory()
    cl,en=operator.execute('select reviewed_store.cluster_id(),enrollment from installation').fetchone()
    os.environ.update(MEM0_REVIEWED_MODE='pooled',MEM0_REVIEWED_CLUSTER_ID=cl,MEM0_REVIEWED_ENROLLMENT=str(en))
    service_file=Path(tmp)/"service.conf"
    service_file.write_text("[reviewed]\nhost="+os.environ['PGHOST']+"\ndbname=postgres\nuser=reviewed_collection_service\n")
    os.environ.update(PGSERVICEFILE=str(service_file), MEM0_REVIEWED_PG_SERVICE="reviewed",
                      MEM0_ORDINARY_CORE_LOGIN="core_ordinary", MEM0_SHARED_SIDECAR_LOGIN="sidecar_shared", MEM0_INDEX_LOGIN="background_index")
    import main
    binding=('fixture-core','disposable','fixture','A','fixture')
    token=issue(operator,binding,180)
    grant=digest(token)
    refs=[]
    operator.execute('insert into reader_binding values(%s,%s)',(grant,user.id))
    operator.execute("insert into usage(scope,kind,source) values('A','knowledge','review')")
    expected={}
    for i in range(2):
        rid=uuid.uuid4();body='Synthetic knowledge '+str(i);expected[str(rid)]=body
        operator.execute("insert into binding(id,scope,kind,source,invalidated) values(%s,'A','knowledge','review',false)",(rid,))
        operator.execute("insert into reviewed values(%s,1,%s,'[1,0,0]')",(rid,body))
        ref=_operation_marker(project_id="fixture",app_id="fixture",operation="memory.add",idempotency_key=marker("A",rid,1))
        refs.append(ref)
        operator.execute("insert into reviewed_approval values(%s,%s,%s,%s,%s,%s,%s,%s,1,false)",(grant,*binding,digest(ref),rid))
    origin=stack.enter_context(app_listener(main.app))
    logging.setLogRecordFactory(original_factory)
    logging.basicConfig(level=logging.WARNING,force=True)
    cfg=SidecarSettings(database_url='sqlite:///'+tmp+'/side.db',mem0_base_url=origin,mem0_api_key=key,default_project_id='other')
    dedicated=stack.enter_context(app_listener(create_app(cfg.model_copy(update={'reviewed_fixture_enabled':True,'reviewed_dedicated_ingress':True}))))
    import threading
    from http.server import ThreadingHTTPServer
    from mem0_oss_mcp.server import Handler
    os.environ['MEM0_REVIEWED_FIXTURE_URL']=dedicated
    bridge=stack.enter_context(ThreadingHTTPServer(('127.0.0.1',0),Handler))
    threading.Thread(target=bridge.serve_forever,daemon=True).start()
    stack.callback(bridge.shutdown)
    for ref in refs:
        reply=httpx.post(f'http://127.0.0.1:{bridge.server_port}/reviewed-mcp',
            headers={'Authorization':'Bearer '+token},json={'jsonrpc':'2.0','id':1,'method':'tools/call',
            'params':{'name':'submit_reviewed_memory','arguments':{'ref':ref}}},trust_env=False)
        import json
        reply.raise_for_status()
        result=reply.json()['result']
        assert not result.get('isError') and json.loads(result['content'][0]['text'])['state']=='committed'
    print('PASS two bridge MCP submissions committed through Sidecar and Core')
    from concurrent.futures import ThreadPoolExecutor
    def retry_submit(_):
        response=httpx.post(origin+'/reviewed/submit',headers={'X-API-Key':token},json={'ref':refs[0]},trust_env=False)
        response.raise_for_status()
        return response.json()['outcome']
    with ThreadPoolExecutor(max_workers=4) as workers:
        assert list(workers.map(retry_submit, range(8)))==['created']*8
    assert operator.execute('select count(*) from receipt').fetchone()==(2,)
    print('PASS eight concurrent retries returned existing outcome; two total receipts')
    shared_app=create_app(cfg)
    shared=stack.enter_context(app_listener(shared_app))
    for field in ('consolidation_enabled','direct_write_sync_enabled'):
        try:
            create_app(cfg.model_copy(update={'reviewed_fixture_enabled':True,'reviewed_dedicated_ingress':True,field:True}))
        except ValueError as exc:
            assert "Shared index workers" in str(exc)
        else:
            raise AssertionError("Incompatible worker topology accepted")
    cfg=cfg.model_copy(update={'default_project_id':'fixture'})
    dedicated=stack.enter_context(app_listener(create_app(cfg.model_copy(update={'reviewed_fixture_enabled':True,'reviewed_dedicated_ingress':True}))))
    def search(url,body):
        result=httpx.post(url+'/search',headers={'X-API-Key':key},json=body,trust_env=False)
        assert result.status_code==200,(result.status_code,result.text[:120])
        return {x['id']:x['memory'] for x in result.json()['results']}
    query={'query':'knowledge','user_id':'A','rerank':False,'latest_only':True}
    assert search(dedicated,query)==expected
    print('PASS authenticated dedicated Sidecar /search returned two exact synthetic bodies',flush=True)
    assert not search(shared,query)
    assert not search(origin,{'query':'knowledge','filters':{'user_id':'A'},'rerank':False})
    operator.execute('update reviewed_credential set revoked=true where digest=%s',(grant,))
    assert not search(dedicated,query)
    print('PASS shared Sidecar and direct Core /search 0/2; dedicated after revocation 0/2')
    from mem0_sidecar.store.repositories import MemoryIndexRepository
    with shared_app.state.session_factory() as session:
        assert not MemoryIndexRepository(session).list_memories_by_ids(project_id='fixture',app_id='fixture',
            mem0_memory_ids=expected,include_deleted=True,include_shadowed=True)
    print('PASS dedicated direct-sync and consolidation configurations rejected 2/2; shared consolidation source lookup 0/2 including shadow/deleted')

    # Isolate byte accounting from the original search/retry fixture.
    from unittest.mock import patch
    import reviewed_http

    scope = "budget-probe"
    binding = ("fixture-core", "disposable", "fixture", scope, "fixture")
    probe_token = issue(operator, binding, 180)
    rid = uuid.uuid4()
    operator.execute("insert into usage(scope,kind,source,byte_cap) values(%s,'knowledge','review',4)", (scope,))
    operator.execute("insert into binding(id,scope,kind,source,invalidated) values(%s,%s,'knowledge','review',false)", (rid, scope))
    refs = {}
    for version, body in [(1, "蓝"), (2, "蓝紫")]:
        logical_key = marker(scope, rid, version)
        ref = _operation_marker(project_id="fixture", app_id="fixture", operation="memory.add", idempotency_key=logical_key)
        refs[version] = ref
        operator.execute("insert into reviewed values(%s,%s,%s,'[1,0,0]')", (rid, version, body))
        operator.execute("insert into reviewed_approval values(%s,%s,%s,%s,%s,%s,%s,%s,%s,false)",
                         (digest(probe_token), *binding, digest(ref), rid, version))

    def post(action, version):
        return httpx.post(origin + "/reviewed/" + action, headers={"X-API-Key": probe_token},
                          json={"ref": refs[version]}, trust_env=False)

    errors = []
    execute_reviewed = reviewed_http.execute

    def observed_execute(connection, *args):
        # This is the real writer. Request a stats flush at its next idle boundary.
        connection.execute("select pg_stat_force_next_flush()")
        try:
            return execute_reviewed(connection, *args)
        except psycopg.errors.CheckViolation as exc:
            errors.append((exc.sqlstate, exc.diag.message_primary))
            raise

    def sample_activity():
        with psycopg.connect() as observer:
            return observer.execute("select n_tup_ins,n_tup_upd from pg_stat_all_tables "
                                    "where relid='reviewed_vectors.memories'::regclass").fetchone()

    # Run the previous seven migrations until a real version 1 is committed.
    import subprocess
    assert post("submit", 1).json() == {"outcome": "created"}
    assert post("submit", 2).status_code == 500
    assert post("receipt", 2).json()["state"] == "unknown"
    migration = base / "mem0/server/migrations/reviewed/apply.py"
    for expected in ("applied", "verified"):
        assert subprocess.check_output([sys.executable, migration], text=True).strip() == expected
    assert post("receipt", 1).json()["state"] == "committed"
    print("PASS legacy rejection 500, live 007 to 008, migration replay, retained receipt")
    activity = [sample_activity()]
    with patch.object(reviewed_http, "execute", observed_execute):
        for version in (1, 2, 1):
            response = post("submit", version)
            if version == 2:
                assert response.status_code == 409
                assert response.json() == {"detail": {"code": "growth_budget_exceeded", "retryable": False}}
                assert errors == [("23514", "growth budget")]
                missing = post("receipt", 2)
                missing.raise_for_status()
                assert missing.json() == {"state": "unknown", "project": "fixture", "app": "fixture"}
            else:
                response.raise_for_status()
                assert response.json() == {"outcome": "created"}

            current = post("receipt", 1)
            current.raise_for_status()
            proof = current.json()
            assert proof["state"] == "committed"
            assert (proof["record"]["id"], proof["record"]["memory"]) == (str(rid), "蓝")
            assert operator.execute("select n,b,adds,edits,repeats from usage where scope=%s", (scope,)).fetchone() == (1, 3, 1, 0, 0)
            assert operator.execute("select ver from binding where id=%s", (rid,)).fetchone() == (1,)
            assert operator.execute("select token,outcome from receipt where token in (%s,%s)",
                                    (marker(scope,rid,1), marker(scope,rid,2))).fetchall() == [(marker(scope,rid,1), "created")]
            activity.append(sample_activity())
    print("Budget probe: 3 submits, 1 committed receipt; PostgreSQL table activity (ins,upd):", activity)

    # An unrelated 23514 must remain a server error.
    operator.execute("alter table reviewed_vectors.memories add constraint synthetic_other_check "
                     "check (payload->>'data' <> '蓝紫') not valid")
    try:
        assert post("submit", 2).status_code == 500
    finally:
        operator.execute("alter table reviewed_vectors.memories drop constraint synthetic_other_check")
    assert post("receipt", 2).json()["state"] == "unknown"
