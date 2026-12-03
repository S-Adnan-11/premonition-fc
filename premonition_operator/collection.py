"""One scoped request, durably consumed before transport, with no automatic retry."""
from dataclasses import dataclass
from datetime import timedelta
import hashlib
import http.client
import json
import re
import ssl
from urllib.parse import urlencode

from .common import (OperatorError, canonical, file_hash, file_lock, identifier,
    instant, now, object_hash, private_path, read_json, stamp, write_new)
from .store import receipt, transaction, workspace

HOST = 'soccer.highlightly.net'
VARIABLE = 'PREMONITION_FC_HIGHLIGHTLY_API_KEY'
PARAMETERS = {'leagueId', 'season', 'timezone', 'limit', 'offset'}


def validate_plan(value):
    from prospective_trial.contracts import identity
    keys = {'version','source','account_id','purpose','not_before_utc','expires_at_utc',
        'parameters','fixtures','reference_sha256'}
    if not isinstance(value, dict) or set(value) != keys or value['version'] != 1:
        raise OperatorError('Unexpected request plan contract')
    if value['source'] != 'highlightly-direct-basic' or value['purpose'] not in ('due-results','complete-upcoming-slate','measured-coverage-gap'):
        raise OperatorError('Unapproved source or collection purpose')
    identifier(value['account_id'], 'account identity')
    if instant(value['not_before_utc']) >= instant(value['expires_at_utc']):
        raise OperatorError('The request validity interval is empty')
    p = value['parameters']
    if not isinstance(p, dict) or set(p) != PARAMETERS or p['leagueId'] != 33973 or p['timezone'] != 'Etc/UTC' or type(p['season']) is not int or not 2000 <= p['season'] <= 2200:
        raise OperatorError('The direct Basic route or competition differs')
    if type(p['limit']) is not int or p['limit'] != 100 or type(p['offset']) is not int or p['offset'] < 0 or p['offset'] % 100:
        raise OperatorError('A fixed known page is required')
    rows = value['fixtures']
    if not isinstance(rows, list) or not rows or len(rows) > 100:
        raise OperatorError('One page must have an explicit nonempty required census')
    ids, provider_ids = set(), set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'fixture_id','season','home','away','provider_fixture_id','role'}:
            raise OperatorError('Unexpected fixture census fields')
        key = identity(row)
        provider = row['provider_fixture_id']
        if type(provider) is not int or provider <= 0 or key in ids or provider in provider_ids or row['role'] not in ('history','target') or int(row['season'][:4]) != p['season']:
            raise OperatorError('Duplicate, conflicting or invalid fixture census')
        ids.add(key); provider_ids.add(provider)
    if not isinstance(value['reference_sha256'], str) or re.fullmatch('[0-9a-f]{64}', value['reference_sha256']) is None:
        raise OperatorError('Pin the independently reviewed reference')
    return value


def plan(root, value):
    value = validate_plan(value)
    key = object_hash(value)
    with transaction(root) as db:
        if not db.execute('SELECT id FROM plans WHERE id=?',(key,)).fetchone():
            db.execute('INSERT INTO plans VALUES (?,?)',(key,canonical(value)))
            receipt(db, 'planned', key, {'required_ids':len(value['fixtures']), 'requests':1, 'source':value['source']})
    return {'plan_id':key, 'requests':1, 'required_ids':len(value['fixtures']),
        'url':'https://'+HOST+'/matches?'+urlencode(value['parameters']), 'transport_authorized':False}


def load_plan(db, key):
    row = db.execute('SELECT payload FROM plans WHERE id=?',(key,)).fetchone()
    if row is None:
        raise OperatorError('Unknown request plan')
    value = validate_plan(json.loads(row['payload']))
    if object_hash(value) != key:
        raise OperatorError('The stored request plan changed')
    return value


def authority(root, value, planned, key, at):
    required = {'version','allowance_id','approved','approved_by','approved_at_utc','workspace',
        'source','account_id','account_plan','plan_ids','valid_from_utc','valid_until_utc',
        'max_attempts','reserve','budget_usd','quota_max_age_seconds'}
    if not isinstance(value, dict) or set(value) != required or value['version'] != 1 or value['approved'] is not True:
        raise OperatorError('A named approved allowance is required')
    identifier(value['allowance_id'], 'allowance identity'); identifier(value['approved_by'], 'approval identity')
    if private_path(value['workspace']) != workspace(root):
        raise OperatorError('Allowance accounting is bound to another workspace')
    if value['source'] != planned['source'] or value['account_id'] != planned['account_id'] or value['account_plan'] != 'free-basic':
        raise OperatorError('The account or source scope differs')
    if not isinstance(value['plan_ids'], list) or len(value['plan_ids']) != len(set(value['plan_ids'])) or key not in value['plan_ids']:
        raise OperatorError('The request is outside the allowance scope')
    if not instant(value['approved_at_utc']) <= at or not instant(value['valid_from_utc']) <= at < instant(value['valid_until_utc']):
        raise OperatorError('The allowance is not currently valid')
    if type(value['max_attempts']) is not int or not 1 <= value['max_attempts'] <= 100 or type(value['reserve']) is not int or value['reserve'] < 10 or value['budget_usd'] != 0:
        raise OperatorError('A bounded free allowance and ten-request reserve are required')
    if type(value['quota_max_age_seconds']) is not int or not 1 <= value['quota_max_age_seconds'] <= 3600:
        raise OperatorError('Quota observations must be current')


def quota_check(value, auth, at):
    keys = {'version','account_id','source','remaining','limit','observed_at_utc',
        'epoch_start_utc','reset_at_utc','reset_basis','observation_kind'}
    if not isinstance(value, dict) or set(value) != keys or value['version'] != 1:
        raise OperatorError('Unexpected quota observation contract')
    if value['account_id'] != auth['account_id'] or value['source'] != auth['source']:
        raise OperatorError('Quota belongs to another account')
    if type(value['remaining']) is not int or type(value['limit']) is not int or value['limit'] != 100 or not 0 <= value['remaining'] <= 100:
        raise OperatorError('Basic quota observation is invalid')
    observed = instant(value['observed_at_utc'])
    if not instant(value['epoch_start_utc']) <= observed <= at < instant(value['reset_at_utc']) or at-observed > timedelta(seconds=auth['quota_max_age_seconds']):
        raise OperatorError('Quota is stale, future-dated or from another epoch')
    if value['observation_kind'] not in ('user_dashboard_report','independent_dashboard_observation') or not isinstance(value['reset_basis'], str) or not value['reset_basis'].strip():
        raise OperatorError('The actual account reset basis is required')
    return observed


def load_credential(path):
    path = private_path(path)
    matches = []
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        name, separator, value = line.partition('=')
        if name.strip() == VARIABLE and separator:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            matches.append(value)
    if len(matches) != 1 or not re.fullmatch(r'[A-Za-z0-9._-]{12,512}',matches[0]):
        raise OperatorError('The protected project credential is missing or malformed')
    return matches[0]


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict
    body: bytes


def transport(host, route, headers):
    """TLS validation is mandatory; http.client never follows redirects or retries."""
    if host != HOST or not route.startswith('/matches?') or any(c in route for c in '\r\n'):
        raise OperatorError('The transport destination differs')
    connection = http.client.HTTPSConnection(HOST, timeout=30, context=ssl.create_default_context())
    try:
        connection.request('GET', route, headers=headers)
        answer = connection.getresponse()
        body = answer.read(16*1024*1024+1)
        if len(body) > 16*1024*1024:
            raise OperatorError('The response exceeds the private size bound')
        return Response(answer.status, {k.lower():v for k,v in answer.getheaders()}, body)
    finally:
        connection.close()


def export_response(root, attempt_id, destination=None):
    root = workspace(root)
    with transaction(root) as db:
        attempt = db.execute('SELECT * FROM attempts WHERE id=?',(attempt_id,)).fetchone()
        response = db.execute('SELECT * FROM responses WHERE attempt_id=?',(attempt_id,)).fetchone()
        if attempt is None or response is None or attempt['status'] not in ('received','exported'):
            raise OperatorError('No verified retained response exists; do not resend')
        meta = json.loads(response['metadata'])
        if hashlib.sha256(response['body']).hexdigest() != meta['body_sha256']:
            raise OperatorError('Retained response integrity failed')
    target = private_path(destination) if destination else root/'snapshots'/f'attempt-{attempt_id}'
    if target.exists():
        if (target/'body.json').is_file() and (target/'receipt.json').is_file() and file_hash(target/'body.json') == meta['body_sha256'] and read_json(target/'receipt.json') == meta:
            pass
        else:
            raise OperatorError('Use a fresh export directory; retained response is safe')
    else:
        target.mkdir(parents=True, exist_ok=False)
        with (target/'body.json').open('xb') as stream:
            stream.write(response['body']); stream.flush()
            import os
            os.fsync(stream.fileno())
        write_new(target/'receipt.json',meta)
    with transaction(root) as db:
        db.execute('UPDATE attempts SET status=?, snapshot=? WHERE id=?',('exported',str(target),attempt_id))
        receipt(db,'exported',attempt_id,{'body_sha256':meta['body_sha256']})
    return {'attempt_id':attempt_id,'state':'exported','body_sha256':meta['body_sha256'], 'qualification':'not yet qualified for issuance'}


def collect(root, key, auth, quota, credential, *, send=transport, at=None, destination=None):
    at = at or now()
    root = workspace(root)
    # One workspace is bound in the authority; the account lock spans reservation and transport.
    with file_lock(root/'collection.lock'):
        with transaction(root) as db:
            planned = load_plan(db,key)
            authority(root, auth, planned, key, at)
            observed = quota_check(quota,auth,at)
            if not instant(planned['not_before_utc']) <= at < instant(planned['expires_at_utc']):
                raise OperatorError('The planned collection is not due or has expired')
            allowance_id = auth['allowance_id']
            auth_hash = object_hash(auth)
            registered = db.execute('SELECT payload_hash FROM allowances WHERE id=?',(allowance_id,)).fetchone()
            if registered and registered['payload_hash'] != auth_hash:
                raise OperatorError('An existing allowance cannot be edited or reset')
            existing = db.execute('SELECT id,status FROM attempts WHERE allowance_id=? AND plan_id=?',(allowance_id,key)).fetchone()
            if existing:
                raise OperatorError('This request was already consumed; use resume without transport')
            if db.execute("SELECT 1 FROM attempts WHERE status NOT IN ('exported','received')").fetchone():
                raise OperatorError('An uncertain or stopped attempt requires reconciliation; transport is halted')
            used = db.execute('SELECT count(*) FROM attempts WHERE allowance_id=?',(allowance_id,)).fetchone()[0]
            since_observation = sum(instant(r[0]) >= observed for r in db.execute('SELECT reserved_at FROM attempts'))
            expected = quota['remaining']-since_observation-1
            if used >= auth['max_attempts'] or expected < auth['reserve']:
                raise OperatorError('The allowance is exhausted or the reserve would be spent')
            if not isinstance(credential,str) or not re.fullmatch(r'[A-Za-z0-9._-]{12,512}',credential):
                raise OperatorError('The project credential is malformed')
            if not registered:
                db.execute('INSERT INTO allowances VALUES (?,?)',(allowance_id,auth_hash))
            cursor = db.execute('INSERT INTO attempts (allowance_id,plan_id,status,request_hash,quota_hash,reserved_at) VALUES (?,?,?,?,?,?)',
                (allowance_id,key,'reserved',object_hash(planned['parameters']),object_hash(quota),stamp(at)))
            attempt_id = cursor.lastrowid
            receipt(db,'reserved',attempt_id,{'allowance_id':allowance_id,'plan_id':key,'attempts_used':used+1},at)
        route = '/matches?'+urlencode(planned['parameters'])
        with transaction(root) as db:
            db.execute('UPDATE attempts SET status=? WHERE id=?',('sent',attempt_id))
            receipt(db,'sent',attempt_id,{'host':HOST,'route':'/matches'},at)
        try:
            answer = send(HOST,route,{'x-rapidapi-key':credential,'Accept':'application/json','Cache-Control':'no-cache'})
            if answer.status != 200:
                raise OperatorError('The provider did not return HTTP 200')
            safe = {k:answer.headers[k] for k in ('x-ratelimit-requests-limit','x-ratelimit-requests-remaining','date','content-type') if k in answer.headers}
            if credential.encode() in answer.body or any(credential in str(v) for v in safe.values()):
                raise OperatorError('The response echoed a credential and was withheld')
            if int(safe.get('x-ratelimit-requests-limit','-1')) != quota['limit'] or int(safe.get('x-ratelimit-requests-remaining','-1')) != expected:
                raise OperatorError('The observed response quota differs; transport is halted')
            # A response cannot extend authorization across an actual quota reset.
            if send is transport and now() >= instant(quota['reset_at_utc']):
                raise OperatorError('The quota epoch ended during transport')
            payload = json.loads(answer.body)
            rows = payload.get('data') if isinstance(payload,dict) else None
            if not isinstance(rows,list):
                raise OperatorError('The response has no fixture array')
            delivered = [row.get('id') for row in rows if isinstance(row,dict)]
            required = {r['provider_fixture_id'] for r in planned['fixtures']}
            if len(delivered) != len(rows) or len(set(delivered)) != len(delivered) or not required <= set(delivered):
                raise OperatorError('The response is duplicate or lacks required fixture identities')
            metadata = {'attempt_id':attempt_id,'plan_id':key,'received_at_utc':stamp(now() if send is transport else at),
                'http_status':answer.status,'headers':safe,'body_sha256':hashlib.sha256(answer.body).hexdigest(),
                'required_ids':len(required),'qualification':'not yet qualified for issuance'}
            with transaction(root) as db:
                db.execute('INSERT INTO responses VALUES (?,?,?)',(attempt_id,answer.body,canonical(metadata)))
                db.execute('UPDATE attempts SET status=? WHERE id=?',('received',attempt_id))
                receipt(db,'received',attempt_id,{'body_sha256':metadata['body_sha256'],'remaining':expected})
        except BaseException as exc:
            with transaction(root) as db:
                db.execute('UPDATE attempts SET status=? WHERE id=?',('uncertain',attempt_id))
                receipt(db,'uncertain',attempt_id,{'action':'halt; reconcile the consumed send without retry'})
            if isinstance(exc, (KeyboardInterrupt,SystemExit)):
                raise
            raise OperatorError('The consumed send stopped; inspect status and do not retry transport') from None
        return export_response(root,attempt_id,destination)
