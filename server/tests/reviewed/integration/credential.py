"""Management-only issuance and transactional reviewed authorization. No HTTP issuer."""
import hashlib
import re
import secrets

ACTIONS = frozenset({"submit_reviewed_memory", "read_reviewed_receipt"})

def digest(value):
    return hashlib.sha256(value.encode("ascii")).digest()

def issue(conn, binding, ttl):
    # The caller is a privileged provisioner, never an MCP tool.
    if type(ttl) is not int or not 0 < ttl <= 900 or len(binding) != 5 or not all(binding):
        raise ValueError("invalid grant")
    token = "rvw1_" + secrets.token_urlsafe(32)
    conn.execute("""insert into reviewed_credential
        (digest,backend,environment,app,subject,project,expires)
        values (%s,%s,%s,%s,%s,%s,clock_timestamp()+%s*interval '1 second')""",
        (digest(token), *binding, ttl))
    return token

def authorize(conn, token, action, reference, destination):
    # Call inside the same transaction as the protected write/disclosure.
    if conn.autocommit and not conn.info.transaction_status:
        raise RuntimeError("active transaction required")
    if action not in ACTIONS or not isinstance(token,str) or not re.fullmatch(r"rvw1_[A-Za-z0-9_-]{43}",token):
        raise PermissionError("denied")
    if not isinstance(reference,str) or not re.fullmatch("[0-9a-f]{64}",reference):
        raise PermissionError("denied")
    row = conn.execute("""select g.record,g.version,c.app,c.subject,c.project
        from reviewed_credential c join reviewed_approval g
        using(digest,backend,environment,app,subject,project)
        where c.digest=%s and c.backend=%s and c.environment=%s
        and g.reference_digest=%s and not c.revoked and not g.revoked
        and c.expires>clock_timestamp() for share of c,g""",
        (digest(token), *destination, digest(reference))).fetchone()
    if row is None:
        raise PermissionError("denied")
    return row
