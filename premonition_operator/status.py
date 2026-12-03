"""A small allowlisted status view; never render input payloads or credentials."""
from html import escape
import json
from pathlib import Path
import subprocess

from . import VERSION
from .common import OperatorError, private_path, stamp
from .native import ledger_state
from .store import receipts, transaction


def status(root, ledger=None):
    from prospective_trial.protocol import fingerprints, runtime
    from prospective_v2.protocol import fingerprint
    with transaction(root) as db:
        history = receipts(db)
        attempts = [dict(r) for r in db.execute('SELECT id,allowance_id,plan_id,status,reserved_at FROM attempts ORDER BY id')]
        operations = [dict(r) for r in db.execute('SELECT id,status,after_head,exit_code FROM operations ORDER BY rowid')]
        scheduled = db.execute("SELECT payload FROM settings WHERE key='scheduler'").fetchone()
        scheduler = json.loads(scheduled[0]) if scheduled else None
        plans = db.execute('SELECT count(*) FROM plans').fetchone()[0]
    blocked = [a for a in attempts if a['status'] in ('reserved','sent','uncertain')]
    incomplete = [a for a in attempts if a['status'] == 'received']
    failed = [o for o in operations if o['status'] not in ('committed','exported','validated')]
    last_stop = next((r for r in reversed(history) if r['kind'] in ('stopped','uncertain','interrupted','scheduler-missed')),None)
    next_action = ('reconcile consumed send; never retry transport' if blocked else
        'resume retained response export without transport' if incomplete else
        'reconcile native operation; preserve any committed event' if failed else
        'prepare named plan and scoped authority; no collection is authorized by status')
    state = ledger_state(ledger) if ledger else {'exists':False,'version':None,'mode':None,'events':0,'head':None}
    try:
        sha = subprocess.check_output(['git','rev-parse','HEAD'],cwd=Path(__file__).resolve().parent.parent,text=True,stderr=subprocess.DEVNULL).strip()
    except (OSError,subprocess.CalledProcessError):
        sha = None
    scheduled_view = ({k:scheduler[k] for k in ('id','enabled','state','os_task_installed')} if scheduler else
        {'enabled':False,'state':'not-configured','os_task_installed':False})
    return {'schema_version':VERSION,'observed_at_utc':stamp(),'source':{'git_sha':sha,'native_v1':fingerprints(),'native_v2':fingerprint()},
        'runtime':runtime(),'ledger':state,'plans':plans,'attempts':attempts,'operations':operations,
        'allowance':{'recorded_allowances':len({a['allowance_id'] for a in attempts}),'attempts_consumed':len(attempts),
            'current_quota':'requires a current account-bound observation; no balance inferred'},
        'scheduler':scheduled_view,'readiness':'paused' if blocked or failed else 'offline preparation available',
        'missing_inputs':['current scoped authority and quota observation for transport'] if not attempts else [],
        'last_successful_event':next((r for r in reversed(history) if r['kind'] in ('committed','exported','validated')),None),
        'last_pause':last_stop,'receipt_count':len(history),'receipt_head':history[-1]['receipt_hash'] if history else None,'next_action':next_action}


def html_status(value, path):
    target = private_path(path)
    target.parent.mkdir(parents=True,exist_ok=True)
    safe = escape(json.dumps(value,indent=2,ensure_ascii=False))
    text = '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; base-uri \'none\'; form-action \'none\'"><title>Premonition private operator status</title><body><main><h1>Premonition private operator status</h1><p>Local receipt view. Operations run through the authenticated workstation CLI.</p><pre>'+safe+'</pre></main></body></html>\n'
    with target.open('x',encoding='utf-8') as stream:
        stream.write(text)
    return {'private_status_written':True,'public_output':False}
