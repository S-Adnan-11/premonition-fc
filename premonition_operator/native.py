"""Normal native command dispatch with receipts and conservative restart reconciliation."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing

from .common import (OperatorError, canonical, file_hash, file_lock, instant, now,
    object_hash, private_path, stamp)
from .store import receipt, transaction, workspace

COMMANDS = {
    'v1': {'freeze','issue','qualify','settle','review','export','display-reissue'},
    'v2': {'draft','register','issue','settle','review','corrected-review','export'},
}
FILE_FLAGS = {'--history','--fixtures','--reference','--approval','--draft','--parent','--snapshot'}
FLAGS = FILE_FLAGS | {'--ledger','--decisions','--output','--cutoff','--mode','--clock','--parent-sha256','--reason','--fixture-id','--kickoff'}
READ_COMMANDS = {'draft','export'}


def ledger_state(path):
    """Use a quiescent immutable read; never create a live journal or SHM file."""
    from prospective_trial.workflow import frozen, progress as v1_progress
    from prospective_v2.workflow import metadata, progress as v2_progress
    path = private_path(path)
    if not path.exists():
        return {'exists':False, 'head':None, 'events':0, 'version':None, 'mode':None}
    if any(Path(str(path)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
        raise OperatorError('The ledger has journal state; inspect a consistent native backup instead')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        events, previous = [], '0'*64
        try:
            for seq,key,kind,raw,parent,checksum in db.execute('SELECT * FROM events ORDER BY seq'):
                payload = json.loads(raw)
                event = {'seq':seq,'key':key,'kind':kind,'payload':payload,'previous_hash':parent}
                if seq != len(events)+1 or parent != previous or canonical(payload) != raw or object_hash(event) != checksum:
                    # The native canonical hash uses ASCII JSON escaping; delegate its exact implementation.
                    from premonition_fc.storage import object_digest
                    if seq != len(events)+1 or parent != previous or canonical(payload) != raw or object_digest(event) != checksum:
                        raise OperatorError('Native event chain verification failed')
                events.append(dict(event,event_hash=checksum)); previous = checksum
        except sqlite3.Error as exc:
            raise OperatorError('Not a native event ledger') from exc
    if not events:
        raise OperatorError('The native ledger has no registration or freeze event')
    if events[0]['kind'] == 'qualification':
        if any(e['kind'] != 'qualification' for e in events):
            raise OperatorError('The qualification decision ledger mixes event kinds')
        return {'exists':True,'version':1,'kind':'qualification-decisions','head':previous,'events':len(events),
            'mode':events[0]['payload']['mode'],'last_successful_event':{'kind':'qualification','event_hash':previous},
            'decision':{k:events[-1]['payload'][k] for k in ('status','reason_code','recorded_at_utc')}}
    version = events[0]['payload'].get('protocol_version',1)
    meta = metadata(events) if version == 2 else frozen(events)
    progress = v2_progress(events) if version == 2 else v1_progress(events)
    return {'exists':True, 'version':version, 'head':previous, 'events':len(events), 'mode':meta['mode'],
        'last_successful_event':{'kind':events[-1]['kind'],'event_hash':previous}, 'progress':progress}


def arguments(engine, args, mode):
    if engine not in COMMANDS or not args or args[0] not in COMMANDS[engine] or mode not in ('real','synthetic'):
        raise OperatorError('Unknown native engine, mode or command')
    options = {}
    rest = args[1:]
    if len(rest) % 2:
        raise OperatorError('Use explicit native flag/value arguments')
    for flag,value in zip(rest[::2],rest[1::2]):
        if flag not in FLAGS or flag in options or not isinstance(value,str) or not value or value.startswith('--') or '\x00' in value:
            raise OperatorError('Unexpected or duplicate native flag')
        options[flag] = value
    if mode == 'real' and '--clock' in options:
        raise OperatorError('Real operations use the actual clock')
    if '--mode' in options and options['--mode'] != mode:
        raise OperatorError('Native mode differs from the operator mode')
    ledgers = [private_path(options[f]) for f in ('--ledger','--decisions') if f in options]
    ledger = ledgers[0] if ledgers else None
    for path in ledgers:
        if path.exists() and ledger_state(path)['mode'] != mode:
            raise OperatorError('The existing ledger mode differs')
    if args[0] in ('freeze','qualify','draft') and options.get('--mode') != mode:
        raise OperatorError('The native preparation mode must be explicit')
    if mode == 'synthetic' and args[0] != 'export' and '--clock' not in options:
        raise OperatorError('Synthetic native operations require an explicit controlled clock')
    pinned = {}
    for flag,path in options.items():
        if flag in FILE_FLAGS:
            target = private_path(path)
            if not target.is_file():
                raise OperatorError('A required native input file is missing')
            pinned[flag] = file_hash(target)
        elif flag == '--output':
            private_path(path)
    from prospective_trial.protocol import fingerprints, runtime
    from prospective_v2.protocol import fingerprint
    payload = {'engine':engine,'args':list(args),'mode':mode,'inputs':pinned,
        'source':{'v1':fingerprints(),'v2':fingerprint(),'runtime':runtime()},
        'ledger':str(ledger) if ledger else None,'additional_ledgers':[str(p) for p in ledgers[1:]]}
    return payload, object_hash(payload)


def operation_state(payload):
    paths = ([payload['ledger']] if payload['ledger'] else [])+payload.get('additional_ledgers',[])
    if not paths:
        return {'head':None,'exists':False}
    states = {path:ledger_state(path) for path in paths}
    if len(states) == 1:
        return states[paths[0]]
    return {'head':object_hash({path:state['head'] for path,state in states.items()}),
        'exists':any(state['exists'] for state in states.values())}


def output_hashes(payload):
    args = payload['args']
    if '--output' not in args:
        return None
    target = private_path(args[args.index('--output')+1])
    if target.is_file():
        return {'file':file_hash(target)}
    if target.is_dir():
        result = {}
        for path in sorted(target.rglob('*')):
            path = private_path(path)
            if path.is_file():
                result[path.relative_to(target).as_posix()] = file_hash(path)
        return result or None
    return None


def authorize(root, auth, key, at):
    fields = {'version','approved','approved_by','operation_id','workspace','valid_from_utc','valid_until_utc'}
    if not isinstance(auth,dict) or set(auth) != fields or auth['version'] != 1 or auth['approved'] is not True or not isinstance(auth['approved_by'],str) or not auth['approved_by'].strip():
        raise OperatorError('A scoped real native-operation approval is required')
    if auth['operation_id'] != key or private_path(auth['workspace']) != workspace(root) or not instant(auth['valid_from_utc']) <= at < instant(auth['valid_until_utc']):
        raise OperatorError('Native-operation approval is expired or has different scope')


def dispatch(root, engine, args, mode, *, auth=None, runner=subprocess.run):
    root = workspace(root)
    payload,key = arguments(engine,args,mode)
    command = args[0]
    # Draft preparation and exports do not authorize any event mutation.
    if mode == 'real' and command not in READ_COMMANDS:
        authorize(root,auth,key,now())
    paths = ([payload['ledger']] if payload['ledger'] else [])+payload.get('additional_ledgers',[])
    locks = [Path(p+'.operator.lock') for p in sorted(paths)] if paths else [root/'native-preparation.lock']
    with ExitStack() as stack:
        for lock in locks:
            stack.enter_context(file_lock(lock))
        before = operation_state(payload)
        with transaction(root) as db:
            old = db.execute('SELECT * FROM operations WHERE id=?',(key,)).fetchone()
            if old:
                if old['status'] in ('committed','exported','validated'):
                    expected = json.loads(old['output_hashes']) if old['output_hashes'] else None
                    if '--output' in args and (expected is None or output_hashes(payload) != expected):
                        raise OperatorError('The retained native output changed; recover into a fresh output without repeating mutation')
                    return {'operation_id':key,'state':old['status'],'replayed':True,'ledger_head':old['after_head']}
                if old['status'] == 'reserved':
                    if old['before_head'] != before['head']:
                        db.execute('UPDATE operations SET status=?, after_head=? WHERE id=?',('reconcile-committed',before['head'],key))
                        receipt(db,'reconciled',key,{'state':'ledger changed; preserve it and export; never repeat mutation'})
                        return {'operation_id':key,'state':'reconcile-committed','ledger_head':before['head'], 'next_action':'inspect native event and export; no mutation replay'}
                    raise OperatorError('An interrupted native operation needs explicit resume after its process has stopped')
                if old['status'] == 'reconcile-committed':
                    raise OperatorError('Preserve the committed ledger; export without repeating mutation')
                if old['status'] != 'retry-ready':
                    raise OperatorError('Inspect the failed native stage before explicit resume')
                if old['before_head'] != before['head']:
                    db.execute('UPDATE operations SET status=?,after_head=? WHERE id=?',('reconcile-committed',before['head'],key))
                    receipt(db,'reconciled',key,{'state':'ledger advanced before resume; preserve events and inspect'})
                    return {'operation_id':key,'state':'reconcile-committed','next_action':'inspect native event; do not repeat mutation'}
                db.execute('UPDATE operations SET status=? WHERE id=?',('reserved',key))
            else:
                db.execute('INSERT INTO operations (id,payload,status,before_head) VALUES (?,?,?,?)',(key,canonical(payload),'reserved',before['head']))
            receipt(db,'reserved',key,{'engine':engine,'command':command,'input_hashes':payload['inputs']})
        module = 'prospective_trial' if engine == 'v1' else 'prospective_v2'
        try:
            result = runner([sys.executable,'-B','-m',module,*args],cwd=Path(__file__).resolve().parent.parent,
                capture_output=True,text=True,check=False)
            after = operation_state(payload)
        except BaseException:
            # Reservation survives process failure; no exception text or source payload is logged.
            with transaction(root) as db:
                receipt(db,'interrupted',key,{'next_action':'stop any surviving process, then resume to reconcile'})
            raise
        changed = before['head'] != after['head']
        outputs = output_hashes(payload) if result.returncode == 0 else None
        if result.returncode == 0 and '--output' in args and outputs is None:
            raise OperatorError('The native command did not leave a complete output; inspect the retained operation')
        state = ('exported' if command == 'export' else 'validated' if command in READ_COMMANDS else 'committed') if result.returncode == 0 else ('reconcile-committed' if changed else 'failed')
        with transaction(root) as db:
            db.execute('UPDATE operations SET status=?,after_head=?,exit_code=?,output_hashes=? WHERE id=?',(state,after['head'],result.returncode,canonical(outputs) if outputs else None,key))
            receipt(db,state,key,{'engine':engine,'command':command,'exit_code':result.returncode,'ledger_head':after['head']})
        return {'operation_id':key,'state':state,'exit_code':result.returncode,'ledger_head':after['head'],
            'next_action':'export from committed events' if state in ('committed','reconcile-committed') else 'inspect status'}


def resume_native(root, key, *, process_stopped=False, auth=None):
    if process_stopped is not True:
        raise OperatorError('Confirm the previous local native process has stopped before resuming')
    with transaction(root) as db:
        row = db.execute('SELECT * FROM operations WHERE id=?',(key,)).fetchone()
        if row is None:
            raise OperatorError('Unknown native operation')
        payload = json.loads(row['payload'])
        state = operation_state(payload)
        if row['status'] in ('committed','exported','validated','reconcile-committed'):
            expected = json.loads(row['output_hashes']) if row['output_hashes'] else None
            if row['status'] != 'reconcile-committed' and '--output' in payload['args'] and (expected is None or output_hashes(payload) != expected):
                raise OperatorError('The retained native output changed; recover into a fresh output without repeating mutation')
            return {'operation_id':key,'state':row['status'],'next_action':'export only if required'}
        if state['head'] != row['before_head']:
            db.execute('UPDATE operations SET status=?,after_head=? WHERE id=?',('reconcile-committed',state['head'],key))
            receipt(db,'reconciled',key,{'state':'ledger changed; export without repeating mutation'})
            return {'operation_id':key,'state':'reconcile-committed','next_action':'inspect native events and export only'}
        current,current_key = arguments(payload['engine'],payload['args'],payload['mode'])
        if current_key != key or current != payload:
            raise OperatorError('The pinned native inputs or source changed; do not replay this operation')
        db.execute('UPDATE operations SET status=? WHERE id=?',('retry-ready',key))
        receipt(db,'resume-ready',key,{'reason':'unchanged native ledger and pinned inputs; prior process stopped'})
    return dispatch(root,payload['engine'],payload['args'],payload['mode'],auth=auth)
