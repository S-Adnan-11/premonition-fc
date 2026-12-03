"""Bounded private operations. No command grants its own transport authority."""
import argparse
import json
import sqlite3
from pathlib import Path

from .collection import collect, export_response, load_credential, plan
from .common import OperatorError, read_json
from .native import arguments, dispatch, resume_native
from .scheduler import configure, disable, task_xml, tick
from .status import html_status, status
from .store import receipt, transaction


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace',required=True,type=Path,help='Private directory outside every Git worktree')
    commands = parser.add_subparsers(dest='command',required=True)
    view = commands.add_parser('status')
    view.add_argument('--ledger',type=Path); view.add_argument('--html',type=Path)
    planning = commands.add_parser('plan')
    planning.add_argument('--request',required=True,type=Path)
    fetch = commands.add_parser('collect')
    fetch.add_argument('--plan',required=True)
    fetch.add_argument('--authorization',required=True,type=Path)
    fetch.add_argument('--quota',required=True,type=Path)
    fetch.add_argument('--credential-file',required=True,type=Path)
    fetch.add_argument('--output',type=Path)
    resume = commands.add_parser('resume')
    group = resume.add_mutually_exclusive_group(required=True)
    group.add_argument('--attempt',type=int); group.add_argument('--operation')
    resume.add_argument('--output',type=Path); resume.add_argument('--process-stopped',action='store_true')
    resume.add_argument('--authority',type=Path)
    native = commands.add_parser('native')
    native.add_argument('--engine',choices=('v1','v2'),required=True)
    native.add_argument('--mode',choices=('synthetic','real'),required=True)
    native.add_argument('--authority',type=Path)
    native.add_argument('--prepare',action='store_true',help='Print the pinned operation identity without running it')
    native.add_argument('native_args',nargs=argparse.REMAINDER)
    schedule = commands.add_parser('schedule')
    schedule.add_argument('--config',type=Path,required=True)
    schedule.add_argument('--enable',action='store_true')
    schedule.add_argument('--task-xml',type=Path)
    commands.add_parser('tick'); commands.add_parser('disable')
    args = parser.parse_args(argv)
    try:
        if args.command == 'status':
            result = status(args.workspace,args.ledger)
            if args.html:
                html_status(result,args.html)
        elif args.command == 'plan':
            result = plan(args.workspace,read_json(args.request))
        elif args.command == 'collect':
            result = collect(args.workspace,args.plan,read_json(args.authorization),read_json(args.quota),load_credential(args.credential_file),destination=args.output)
        elif args.command == 'resume':
            result = export_response(args.workspace,args.attempt,args.output) if args.attempt is not None else resume_native(args.workspace,args.operation,process_stopped=args.process_stopped,auth=read_json(args.authority) if args.authority else None)
        elif args.command == 'native':
            native_args = args.native_args[1:] if args.native_args[:1] == ['--'] else args.native_args
            if args.prepare:
                payload,key = arguments(args.engine,native_args,args.mode)
                result = {'operation_id':key,'engine':args.engine,'command':native_args[0],'input_hashes':payload['inputs'],'executed':False}
            else:
                result = dispatch(args.workspace,args.engine,native_args,args.mode,auth=read_json(args.authority) if args.authority else None)
        elif args.command == 'schedule':
            result = configure(args.workspace,read_json(args.config),enable=args.enable)
            if args.task_xml:
                result['task_template'] = task_xml(args.workspace,args.task_xml)
        elif args.command == 'tick':
            result = tick(args.workspace)
        else:
            result = disable(args.workspace)
        print(json.dumps(result,indent=2,ensure_ascii=False,allow_nan=False))
        return 1 if result.get('state') in ('failed','uncertain','reconcile-committed','stopped','missed') else 0
    except (OperatorError,ValueError,TypeError,KeyError,OSError,sqlite3.Error) as exc:
        # Native subprocess output, JSON source values and credential strings are never echoed.
        message = str(exc) if isinstance(exc,OperatorError) else 'Operation stopped at a safety or input gate'
        try:
            with transaction(args.workspace) as db:
                receipt(db,'stopped',args.command,{'reason':message,'error_type':type(exc).__name__})
        except (ValueError,OSError,sqlite3.Error):
            pass
        print(json.dumps({'state':'stopped','error':message,'error_type':type(exc).__name__}))
        return 2
