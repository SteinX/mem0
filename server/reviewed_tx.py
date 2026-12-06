"""Private transaction adapter. Inputs come from an operator registry, not MCP payload."""
import hashlib,json
from psycopg.types.json import Jsonb

def marker(scope, rid, version):
    return hashlib.sha256(json.dumps([scope,str(rid),version],separators=(',',':')).encode()).hexdigest()

def scope_payload(subject, project, app):
    if not all(isinstance(value, str) and value.strip() for value in (subject, project, app)):
        raise ValueError("incomplete reviewed scope")
    return {"user_id": subject, "app_id": app,
            "_mem0_sidecar_project_id": project, "_mem0_sidecar_app_id": app}


def execute(c, scope, rid, version, project, app):
    with c.transaction():
        owner=c.execute("select scope,ver from binding where id=%s for update",(rid,)).fetchone()
        if not owner or owner[0]!=scope: raise ValueError("unbound")
        m=marker(scope,rid,version)
        fields = scope_payload(scope, project, app)
        old=c.execute("select payload,vector::text from reviewed_vectors.memories where id=%s for update",(rid,)).fetchone()
        if bool(old)!=bool(owner[1]):raise ValueError("unreconciled inventory")
        if old and any(old[0].get(key) != value for key, value in fields.items()):
            raise ValueError("unreconciled record scope")
        receipt=c.execute("select outcome from receipt where token=%s",(m,)).fetchone()
        if receipt:
            if owner[1] != version:
                raise ValueError("obsolete approval")
            return receipt[0]
        approval=c.execute("select body,embedding::text from reviewed where id=%s and ver=%s",(rid,version)).fetchone()
        if not approval or version!=owner[1]+1:raise ValueError("unapproved or nonsequential")
        body,vector=approval
        if not old:
            c.execute("insert into reviewed_vectors.memories values(%s,%s::public.vector,%s)",(rid,vector,Jsonb({**fields, 'data':body})))
            outcome="created"
        elif old[0].get('data')==body and old[1]==vector:
            outcome="unchanged"
        else:
            c.execute("update reviewed_vectors.memories set payload=jsonb_set(payload,'{data}',to_jsonb(%s::text)),vector=%s::public.vector where id=%s",(body,vector,rid))
            outcome="updated"
        c.execute("update binding set ver=%s where id=%s",(version,rid))
        c.execute("insert into receipt values(%s,%s)",(m,outcome))
        return outcome
