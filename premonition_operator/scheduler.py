"""A bounded one-shot local worker; preparation never activates collection."""
import json
from pathlib import Path
import subprocess
import sys
from xml.sax.saxutils import escape

from .collection import authority, collect, load_credential, load_plan
from .common import OperatorError, canonical, file_lock, instant, now, object_hash, private_path, read_json, stamp
from .store import receipt, transaction, workspace


def configure(root, value, *, enable=False, at=None):
    at = at or now()
    required = {'version','plan_id','not_before_utc','latest_start_utc','authorization_file',
        'quota_file','credential_file','power_requirement','login_requirement'}
    if not isinstance(value,dict) or set(value) != required or value['version'] != 1:
        raise OperatorError('Unexpected scheduler contract')
    if instant(value['not_before_utc']) >= instant(value['latest_start_utc']):
        raise OperatorError('Scheduler window is empty')
    if value['power_requirement'] != 'workstation-awake' or value['login_requirement'] != 'interactive-user':
        raise OperatorError('This local worker requires an awake workstation and logged-in user')
    for field in ('authorization_file','quota_file','credential_file'):
        private_path(value[field])
    key = object_hash(value)
    with transaction(root) as db:
        planned = load_plan(db,value['plan_id'])
        if not instant(planned['not_before_utc']) <= instant(value['not_before_utc']) < instant(value['latest_start_utc']) <= instant(planned['expires_at_utc']):
            raise OperatorError('Scheduler timing is outside the named request plan')
        if enable:
            authority(root,read_json(value['authorization_file']),planned,value['plan_id'],at)
            if at >= instant(value['latest_start_utc']):
                raise OperatorError('The scheduler window has already closed')
        previous = db.execute("SELECT payload FROM settings WHERE key='scheduler'").fetchone()
        if previous:
            prior = json.loads(previous[0])
            if prior['enabled']:
                raise OperatorError('Disable the existing scheduler before replacing it')
            if prior['id'] == key and prior['state'] in ('completed','missed','stopped'):
                raise OperatorError('This scheduler trigger was consumed; prepare a new meaningful plan')
        data = {'id':key,'configuration':value,'enabled':enable,'state':'armed' if enable else 'prepared-disabled',
            'configured_at_utc':stamp(at),'os_task_installed':False}
        db.execute("INSERT OR REPLACE INTO settings VALUES ('scheduler',?)",(canonical(data),))
        receipt(db,'scheduler-armed' if enable else 'scheduler-prepared',key,{'enabled':enable,'os_task_installed':False},at)
    return data


def disable(root, at=None):
    with transaction(root) as db:
        row = db.execute("SELECT payload FROM settings WHERE key='scheduler'").fetchone()
        if row is None:
            return {'state':'not-configured','enabled':False}
        value = json.loads(row[0]); value['enabled'] = False
        if value['state'] not in ('completed','missed','stopped'):
            value['state'] = 'disabled'
        db.execute("UPDATE settings SET payload=? WHERE key='scheduler'",(canonical(value),))
        receipt(db,'scheduler-disabled',value['id'],{'enabled':False},at)
    return {'state':value['state'],'enabled':False}


def tick(root, *, at=None, send=None):
    at = at or now()
    try:
        lock = file_lock(workspace(root)/'scheduler.lock')
        lock.__enter__()
    except OperatorError:
        with transaction(root) as db:
            receipt(db,'scheduler-overlap','worker',{'action':'skipped overlapping invocation'},at)
        raise
    try:
        with transaction(root) as db:
            row = db.execute("SELECT payload FROM settings WHERE key='scheduler'").fetchone()
            if row is None:
                return {'state':'not-configured','enabled':False}
            value = json.loads(row[0]); config = value['configuration']
            if not value['enabled']:
                return {'state':value['state'],'enabled':False}
            if at < instant(config['not_before_utc']):
                return {'state':'waiting','enabled':True,'next_due_at_utc':config['not_before_utc']}
            if at >= instant(config['latest_start_utc']):
                value.update(state='missed',enabled=False)
                db.execute("UPDATE settings SET payload=? WHERE key='scheduler'",(canonical(value),))
                receipt(db,'scheduler-missed',value['id'],{'action':'whole run missed; no late request'},at)
                return {'state':'missed','enabled':False}
            if value['state'] == 'running':
                value.update(state='stopped',enabled=False)
                db.execute("UPDATE settings SET payload=? WHERE key='scheduler'",(canonical(value),))
                receipt(db,'scheduler-interrupted',value['id'],{'action':'inspect retained attempt; no automatic retry'},at)
                return {'state':'stopped','enabled':False}
            value['state'] = 'running'
            db.execute("UPDATE settings SET payload=? WHERE key='scheduler'",(canonical(value),))
            receipt(db,'scheduler-started',value['id'],{'trigger':'due meaningful collection'},at)
        try:
            kwargs = {'at':at}
            if send is not None:
                kwargs['send'] = send
            result = collect(root,config['plan_id'],read_json(config['authorization_file']),read_json(config['quota_file']),load_credential(config['credential_file']),**kwargs)
            terminal = 'completed'
        except BaseException:
            terminal = 'stopped'
            raise
        finally:
            with transaction(root) as db:
                value.update(state=terminal,enabled=False)
                db.execute("UPDATE settings SET payload=? WHERE key='scheduler'",(canonical(value),))
                receipt(db,'scheduler-'+terminal,value['id'],{'enabled':False},at)
        return {'state':terminal,'enabled':False,'collection':result}
    finally:
        lock.__exit__(None,None,None)


def task_xml(root, output):
    """Export a disabled Task Scheduler template; never register or enable it."""
    target = private_path(output)
    root = workspace(root)
    with transaction(root) as db:
        row = db.execute("SELECT payload FROM settings WHERE key='scheduler'").fetchone()
        if row is None:
            raise OperatorError('Prepare the named scheduler before exporting its task')
        config = json.loads(row[0])['configuration']
    boundary = stamp(instant(config['not_before_utc']))
    args = subprocess.list2cmdline(['-B','-m','premonition_operator','--workspace',str(root),'tick'])
    source = Path(__file__).resolve().parent.parent
    # No encoding declaration: the file is UTF-8 while COM XmlText receives Unicode.
    content = f'''<?xml version="1.0"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Premonition bounded local worker. Disabled template; configure a trigger and scoped authority before registration.</Description></RegistrationInfo>
  <Triggers><TimeTrigger><StartBoundary>{escape(boundary)}</StartBoundary><Enabled>true</Enabled></TimeTrigger><LogonTrigger><Enabled>true</Enabled></LogonTrigger></Triggers>
  <Principals><Principal id="Operator"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>true</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable><Enabled>false</Enabled><ExecutionTimeLimit>PT5M</ExecutionTimeLimit></Settings>
  <Actions Context="Operator"><Exec><Command>{escape(sys.executable)}</Command><Arguments>{escape(args)}</Arguments><WorkingDirectory>{escape(str(source))}</WorkingDirectory></Exec></Actions>
</Task>
'''
    target.parent.mkdir(parents=True,exist_ok=True)
    with target.open('x',encoding='utf-8') as stream:
        stream.write(content)
    return {'state':'template-only','enabled':False,'os_task_installed':False}
