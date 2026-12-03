"""Fictional request safety, durable restart and normal native command integration."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from premonition_operator import collection, native, scheduler
from premonition_operator.cli import main
from premonition_operator.common import OperatorError, file_hash, file_lock, instant, object_hash, write_new
from premonition_operator.status import html_status, status
from premonition_operator.store import receipts, transaction

AT = instant('2026-12-03T12:00:00Z')
SECRET = 'FictionalCanarySecretNeverPublish123'
SOURCE = Path(__file__).resolve().parent.parent


class OperatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix='premonition-operator-'); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.workspace = self.root/'operations'
        self.request = {'version':1,'source':'highlightly-direct-basic','account_id':'fictional-account',
            'purpose':'due-results','not_before_utc':'2026-12-03T11:00:00Z','expires_at_utc':'2026-12-03T13:00:00Z',
            'parameters':{'leagueId':33973,'season':2026,'timezone':'Etc/UTC','limit':100,'offset':100},
            'fixtures':[{'fixture_id':'2026-27:harbour-athletic:vale-city','season':'2026-27','home':'harbour-athletic',
                'away':'vale-city','provider_fixture_id':123,'role':'history'}], 'reference_sha256':'a'*64}
        self.plan_id = collection.plan(self.workspace,self.request)['plan_id']
        self.auth = {'version':1,'allowance_id':'fictional-allowance','approved':True,'approved_by':'fictional-operator',
            'approved_at_utc':'2026-12-03T10:00:00Z','workspace':str(self.workspace),'source':self.request['source'],
            'account_id':'fictional-account','account_plan':'free-basic','plan_ids':[self.plan_id],
            'valid_from_utc':'2026-12-03T11:00:00Z','valid_until_utc':'2026-12-03T13:00:00Z',
            'max_attempts':1,'reserve':10,'budget_usd':0,'quota_max_age_seconds':3600}
        self.quota = {'version':1,'account_id':'fictional-account','source':self.request['source'],'remaining':100,'limit':100,
            'observed_at_utc':'2026-12-03T11:59:00Z','epoch_start_utc':'2026-12-03T00:00:00Z','reset_at_utc':'2026-12-04T00:00:00Z',
            'reset_basis':'Fictional account dashboard epoch','observation_kind':'user_dashboard_report'}
        self.sends = []

    def send(self, host, route, headers):
        self.sends.append((host,route))
        self.assertEqual(host,collection.HOST)
        self.assertTrue(route.startswith('/matches?'))
        self.assertEqual(headers['x-rapidapi-key'],SECRET)
        with transaction(self.workspace) as db:
            row = db.execute('SELECT status FROM attempts').fetchone()
            self.assertEqual(row['status'],'sent')
            self.assertEqual([r['kind'] for r in receipts(db)][-2:],['reserved','sent'])
        return collection.Response(200,{'x-ratelimit-requests-limit':'100','x-ratelimit-requests-remaining':'99'},b'{"data":[{"id":123}]}')

    def collect(self,**kwargs):
        return collection.collect(self.workspace,self.plan_id,self.auth,self.quota,SECRET,send=kwargs.pop('send',self.send),at=AT,**kwargs)

    def test_scoped_plan_and_count_before_transport_are_durable(self):
        result = self.collect()
        self.assertEqual(result['state'],'exported')
        self.assertEqual(len(self.sends),1)
        self.assertEqual(json.loads((self.workspace/'snapshots/attempt-1/body.json').read_text()),{'data':[{'id':123}]})
        with transaction(self.workspace) as db:
            self.assertEqual([r['kind'] for r in receipts(db)],['planned','reserved','sent','received','exported'])
        with self.assertRaises(OperatorError): self.collect()
        self.assertEqual(len(self.sends),1)
        with self.assertRaises(sqlite3.IntegrityError),transaction(self.workspace) as db:
            db.execute('DELETE FROM attempts')
        with self.assertRaises(sqlite3.IntegrityError),transaction(self.workspace) as db:
            db.execute("UPDATE attempts SET reserved_at='2027-01-01T00:00:00Z'")

    def test_authority_quota_reserve_and_due_boundaries_stop_before_send(self):
        cases = [('approved',False),('account_id','wrong-account'),('account_plan','paid'),('max_attempts',0),
            ('reserve',100),('budget_usd',1),('plan_ids',[]),('workspace',str(self.root/'alternate')),
            ('valid_until_utc','2026-12-03T11:00:00Z')]
        for field,value in cases:
            saved=deepcopy(self.auth); self.auth[field]=value
            with self.subTest(field=field),self.assertRaises(OperatorError): self.collect()
            self.auth=saved
        for field,value in [('remaining',10),('account_id','wrong-account'),('observed_at_utc','2026-12-03T10:00:00Z'),
            ('reset_at_utc','2026-12-03T12:00:00Z'),('reset_basis',''),('observed_at_utc','2026-12-03T12:01:00Z')]:
            saved=deepcopy(self.quota); self.quota[field]=value
            with self.subTest(field=field),self.assertRaises(OperatorError): self.collect()
            self.quota=saved
        with self.assertRaises(OperatorError):
            collection.collect(self.workspace,self.plan_id,self.auth,self.quota,SECRET,send=self.send,at=AT+timedelta(hours=2))
        self.assertEqual(self.sends,[])
        self.assertEqual(status(self.workspace)['allowance']['attempts_consumed'],0)

    def test_identity_conflicts_and_wrong_destinations_are_rejected(self):
        for update in ({'parameters':dict(self.request['parameters'],host='evil.test')},
            {'fixtures':self.request['fixtures']*2}, {'parameters':dict(self.request['parameters'],leagueId=1)}):
            value=deepcopy(self.request); value.update(update)
            with self.assertRaises(ValueError): collection.plan(self.workspace,value)
        with patch('http.client.HTTPSConnection',side_effect=AssertionError('No socket')):
            with self.assertRaises(OperatorError): collection.transport('evil.test','/matches?',{})
        self.assertEqual(self.sends,[])

    def test_uncertain_send_is_consumed_and_cannot_use_another_output(self):
        def timeout(*_): raise TimeoutError(SECRET)
        with self.assertRaises(OperatorError): self.collect(send=timeout)
        with self.assertRaises(OperatorError): self.collect(destination=self.root/'new-output')
        view=status(self.workspace)
        self.assertEqual(view['attempts'][0]['status'],'uncertain')
        self.assertIn('never retry',view['next_action'])
        self.assertNotIn(SECRET,json.dumps(view))

    def test_hard_process_exit_preserves_send_reservation(self):
        write_new(self.root/'auth.json',self.auth); write_new(self.root/'quota.json',self.quota)
        code = "import os,sys; from pathlib import Path; from premonition_operator.collection import collect; from premonition_operator.common import read_json,instant; collect(Path(sys.argv[1]),sys.argv[2],read_json(sys.argv[3]),read_json(sys.argv[4]),'FictionalCanarySecretNeverPublish123',send=lambda *_:os._exit(7),at=instant('2026-12-03T12:00:00Z'))"
        result=subprocess.run([sys.executable,'-B','-c',code,str(self.workspace),self.plan_id,str(self.root/'auth.json'),str(self.root/'quota.json')],cwd=SOURCE,capture_output=True,text=True)
        self.assertEqual(result.returncode,7)
        with self.assertRaises(OperatorError): self.collect()
        self.assertEqual(status(self.workspace)['attempts'][0]['status'],'sent')
        self.assertEqual(self.sends,[])

    def test_export_failure_resumes_retained_response_without_transport(self):
        with patch('premonition_operator.collection.export_response',side_effect=OSError('Fictional disk full')):
            with self.assertRaises(OSError): self.collect()
        self.assertEqual(status(self.workspace)['attempts'][0]['status'],'received')
        result=collection.export_response(self.workspace,1,self.root/'recovered')
        self.assertEqual(result['state'],'exported')
        self.assertEqual(len(self.sends),1)
        self.assertEqual(collection.export_response(self.workspace,1,self.root/'recovered')['body_sha256'],result['body_sha256'])

    def test_concurrent_worker_cannot_reserve_or_send_twice(self):
        started=threading.Event(); release=threading.Event()
        def blocked(*args):
            started.set(); self.assertTrue(release.wait(10)); return self.send(*args)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(self.collect,send=blocked)
            self.assertTrue(started.wait(10))
            try:
                with self.assertRaises(OperatorError): self.collect()
            finally: release.set()
            self.assertEqual(first.result()['state'],'exported')
        self.assertEqual(len(self.sends),1)

    def test_response_redirect_quota_coverage_and_secret_fail_closed(self):
        failures = [collection.Response(302,{'location':'https://evil.test'},b''),
            collection.Response(200,{'x-ratelimit-requests-limit':'100','x-ratelimit-requests-remaining':'98'},b'{"data":[{"id":123}]}'),
            collection.Response(200,{'x-ratelimit-requests-limit':'100','x-ratelimit-requests-remaining':'99'},b'{"data":[]}'),
            collection.Response(200,{'x-ratelimit-requests-limit':'100','x-ratelimit-requests-remaining':'99'},json.dumps({'data':[{'id':123}],'echo':SECRET}).encode())]
        for i,response in enumerate(failures):
            root=self.root/f'case-{i}'; plan_id=collection.plan(root,self.request)['plan_id']
            auth=deepcopy(self.auth); auth['workspace']=str(root)
            with self.subTest(i=i),self.assertRaises(OperatorError):
                collection.collect(root,plan_id,auth,self.quota,SECRET,send=lambda *_:response,at=AT)
            self.assertEqual(status(root)['attempts'][0]['status'],'uncertain')
            for path in root.rglob('*'):
                if path.is_file(): self.assertNotIn(SECRET.encode(),path.read_bytes())

    def test_allowance_cannot_be_edited_or_reused_in_a_new_workspace(self):
        self.collect()
        self.auth['max_attempts']=2
        with self.assertRaises(OperatorError): self.collect()
        root=self.root/'another'; other=collection.plan(root,self.request)['plan_id']
        with self.assertRaises(OperatorError): collection.collect(root,other,self.auth,self.quota,SECRET,send=self.send,at=AT)
        self.assertEqual(len(self.sends),1)

    def config(self):
        write_new(self.root/'auth.json',self.auth); write_new(self.root/'quota.json',self.quota)
        (self.root/'credential.env').write_text('PREMONITION_FC_HIGHLIGHTLY_API_KEY='+SECRET+'\n')
        return {'version':1,'plan_id':self.plan_id,'not_before_utc':'2026-12-03T12:00:00Z','latest_start_utc':'2026-12-03T12:30:00Z',
            'authorization_file':str(self.root/'auth.json'),'quota_file':str(self.root/'quota.json'),'credential_file':str(self.root/'credential.env'),
            'power_requirement':'workstation-awake','login_requirement':'interactive-user'}

    def test_scheduler_is_disabled_by_default_and_exports_disabled_task(self):
        value=scheduler.configure(self.workspace,self.config(),at=AT)
        self.assertFalse(value['enabled'])
        self.assertEqual(scheduler.tick(self.workspace,at=AT,send=self.send)['state'],'prepared-disabled')
        scheduler.task_xml(self.workspace,self.root/'task.xml')
        text=(self.root/'task.xml').read_text()
        self.assertIn('<Enabled>false</Enabled>',text); self.assertIn('InteractiveToken',text)
        self.assertIn('<TimeTrigger>',text); self.assertIn('<LogonTrigger>',text)
        self.assertEqual(self.sends,[])
        if os.name == 'nt':
            script = r"""
$ErrorActionPreference = 'Stop'
$service = New-Object -ComObject 'Schedule.Service'
$service.Connect()
$definition = $service.NewTask(0)
try {
    $definition.XmlText = [IO.File]::ReadAllText($env:PREMONITION_OPERATOR_TEST_XML)
    if ($definition.Settings.Enabled -or $definition.Principal.LogonType -ne 3 -or $definition.Principal.RunLevel -ne 0 -or $definition.Triggers.Count -ne 2) { throw 'Unexpected task definition fields' }
    if ($definition.Triggers.Item(1).StartBoundary -ne '2026-12-03T12:00:00+00:00' -or $definition.Triggers.Item(2).Type -ne 9) { throw 'Unexpected time/logon trigger' }
    if (-not $definition.Settings.DisallowStartIfOnBatteries -or -not $definition.Settings.StopIfGoingOnBatteries -or $definition.Settings.MultipleInstances -ne 2) { throw 'Unexpected power/concurrency settings' }
    '{"parsed":true,"registered":false,"enabled":false}'
} finally {
    [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($definition)
    [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($service)
}
"""
            result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',script],
                env=dict(os.environ,PREMONITION_OPERATOR_TEST_XML=str(self.root/'task.xml')),
                capture_output=True,text=True,check=False)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(result.stdout),{'parsed':True,'registered':False,'enabled':False})

    def test_scheduler_due_once_and_overlap_are_durable(self):
        config=self.config(); scheduler.configure(self.workspace,config,enable=True,at=AT)
        self.assertEqual(scheduler.tick(self.workspace,at=AT-timedelta(seconds=1),send=self.send)['state'],'waiting')
        with file_lock(self.workspace/'scheduler.lock'):
            with self.assertRaises(OperatorError): scheduler.tick(self.workspace,at=AT,send=self.send)
        self.assertEqual(scheduler.tick(self.workspace,at=AT,send=self.send)['state'],'completed')
        self.assertFalse(scheduler.tick(self.workspace,at=AT,send=self.send)['enabled'])
        self.assertEqual(len(self.sends),1)

    def test_scheduler_process_restart_halts_running_stage_without_resend(self):
        config=self.config(); scheduler.configure(self.workspace,config,enable=True,at=AT)
        with transaction(self.workspace) as db:
            value=json.loads(db.execute("SELECT payload FROM settings WHERE key='scheduler'").fetchone()[0])
            value['state']='running'
            db.execute("UPDATE settings SET payload=? WHERE key='scheduler'",(json.dumps(value),))
        self.assertEqual(scheduler.tick(self.workspace,at=AT,send=self.send)['state'],'stopped')
        self.assertEqual(self.sends,[])
        self.assertFalse(status(self.workspace)['scheduler']['enabled'])
        other=self.root/'missed'; key=collection.plan(other,self.request)['plan_id']
        auth=deepcopy(self.auth); auth['workspace']=str(other); write_new(self.root/'other-auth.json',auth)
        config=dict(config,authorization_file=str(self.root/'other-auth.json'))
        scheduler.configure(other,config,enable=True,at=AT)
        self.assertEqual(scheduler.tick(other,at=AT+timedelta(hours=1),send=self.send)['state'],'missed')
        self.assertEqual(len(self.sends),0)

    def test_private_status_escaping_paths_and_credential_loader(self):
        config=self.config()
        self.assertEqual(collection.load_credential(config['credential_file']),SECRET)
        view=status(self.workspace); html_status(view,self.root/'status.html')
        self.assertNotIn(SECRET,(self.root/'status.html').read_text())
        self.assertNotIn('credential_file',json.dumps(view))
        with self.assertRaises(OperatorError): status(SOURCE/'build/operator-forbidden')
        with self.assertRaises(OperatorError): html_status(view,self.root/'nested/../bad.html')
        hostile={'message':'<script>alert(1)</script>'}; html_status(hostile,self.root/'escaped.html')
        self.assertIn('&lt;script&gt;', (self.root/'escaped.html').read_text())

    def test_operator_database_aliases_and_sidecars_preserve_the_target(self):
        victim=self.root/'victim.sqlite'
        db=sqlite3.connect(victim)
        try:
            db.execute('CREATE TABLE sentinel (value TEXT)')
            db.execute("INSERT INTO sentinel VALUES ('fictional-preserve-me')")
            db.commit()
        finally: db.close()
        before=file_hash(victim)
        for i,suffix in enumerate(('','-journal','-wal','-shm')):
            folder=self.root/f'alias-{i}'; folder.mkdir()
            linked=folder/('operator.sqlite3'+suffix)
            os.link(victim,linked)
            try:
                with self.subTest(suffix=suffix),self.assertRaises(OperatorError),transaction(folder): pass
                self.assertEqual(file_hash(victim),before)
            finally: linked.unlink()
        real=self.root/'junction-target'; real.mkdir()
        link=self.root/'junction-workspace'
        if os.name == 'nt':
            created=subprocess.run(['cmd','/c','mklink','/J',str(link),str(real)],capture_output=True,check=True)
        else: link.symlink_to(real,target_is_directory=True)
        try:
            with self.assertRaises(OperatorError),transaction(link): pass
            self.assertEqual(list(real.iterdir()),[])
            self.assertEqual(file_hash(victim),before)
        finally:
            if os.name=='nt': os.rmdir(link)
            else: link.unlink()

    def test_existing_foreign_database_is_rejected_without_schema_mutation(self):
        folder=self.root/'foreign'; folder.mkdir(); victim=folder/'operator.sqlite3'
        db=sqlite3.connect(victim)
        try:
            db.execute('CREATE TABLE events (value TEXT)')
            db.execute("INSERT INTO events VALUES ('fictional-native-event')")
            db.commit()
        finally: db.close()
        before=file_hash(victim)
        with self.assertRaises(OperatorError),transaction(folder): pass
        self.assertEqual(file_hash(victim),before)


class NativeIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from cohort_v2_tests.fictional import scenario
        cls.tmp=TemporaryDirectory(prefix='premonition-operator-native-')
        cls.root=Path(cls.tmp.name); cls.workspace=cls.root/'operations'
        cls.past,cls.slates,cls.reference,cls.paths=scenario(cls.root,3)
        cls.ledger=cls.root/'v1.sqlite'
        cls.freeze=['freeze','--ledger',str(cls.ledger),'--history',str(cls.root/'history.json'),
            '--cutoff','2026-11-09T12:00:00Z','--mode','synthetic','--clock','2026-11-09T12:00:00Z']
        result=native.dispatch(cls.workspace,'v1',cls.freeze,'synthetic')
        if result['state']!='committed': raise AssertionError(result)

    @classmethod
    def tearDownClass(cls): cls.tmp.cleanup()

    def test_normal_cli_dispatch_reuses_native_frozen_fit_and_v2_events(self):
        from cohort_v2_tests.fictional import fact_snapshot
        base=['--workspace',str(self.workspace),'native','--mode','synthetic']
        def run(engine,args):
            done=subprocess.run([sys.executable,'-B','-m','premonition_operator',*base,'--engine',engine,'--',*args],cwd=SOURCE,capture_output=True,text=True)
            self.assertEqual(done.returncode,0,done.stdout+done.stderr)
            return json.loads(done.stdout)
        exported=self.root/'parent-export'
        run('v1',['export','--ledger',str(self.ledger),'--output',str(exported)])
        parent=exported/'events.json'; pin=file_hash(parent); draft=self.root/'draft.json'; ledger=self.root/'v2.sqlite'
        original=(exported/'summary.json').read_bytes()
        (exported/'summary.json').write_text('{}')
        with self.assertRaises(OperatorError):
            native.dispatch(self.workspace,'v1',['export','--ledger',str(self.ledger),'--output',str(exported)],'synthetic')
        (exported/'summary.json').write_bytes(original)
        run('v2',['draft','--parent',str(parent),'--parent-sha256',pin,'--mode','synthetic','--clock','2026-11-09T12:40:00Z','--output',str(draft)])
        register=['register','--ledger',str(ledger),'--draft',str(draft),'--parent',str(parent),'--parent-sha256',pin,
            '--fixtures',str(self.paths[0]),'--history',str(self.root/'history.json'),'--reference',str(self.root/'reference.json'),'--clock','2026-11-09T12:45:00Z']
        run('v2',register)
        issue=['issue','--ledger',str(ledger),'--fixtures',str(self.paths[0]),'--history',str(self.root/'history.json'),
            '--reference',str(self.root/'reference.json'),'--clock','2026-11-09T13:00:00Z']
        first=run('v2',issue); second=run('v2',issue)
        self.assertEqual(first['operation_id'],second['operation_id']); self.assertTrue(second['replayed'])
        state=native.ledger_state(ledger); self.assertEqual(state['version'],2); self.assertEqual(state['progress']['issued'],3)
        facts=fact_snapshot(self.root,self.slates)
        write_new(self.root/'facts.json',facts)
        run('v2',['settle','--ledger',str(ledger),'--snapshot',str(self.root/'facts.json'),'--clock',facts['reviewed_at_utc']])
        self.assertEqual(native.ledger_state(ledger)['progress']['settled'],3)
        before=native.ledger_state(ledger)['head']
        blocked=self.root/'blocked-export'; blocked.mkdir(); (blocked/'keep').write_text('keep')
        failed=native.dispatch(self.workspace,'v2',['export','--ledger',str(ledger),'--output',str(blocked)],'synthetic')
        self.assertEqual(failed['state'],'failed'); self.assertEqual(native.ledger_state(ledger)['head'],before)
        run('v2',['export','--ledger',str(ledger),'--output',str(self.root/'recovered-export')])
        self.assertEqual(native.ledger_state(ledger)['head'],before)

    def test_native_success_then_wrapper_crash_reconciles_without_refreeze(self):
        ledger=self.root/'interrupted.sqlite'
        args=list(self.freeze); args[args.index('--ledger')+1]=str(ledger)
        def crash(*args,**kwargs):
            result=subprocess.run(*args,**kwargs)
            self.assertEqual(result.returncode,0)
            raise RuntimeError('Fictional wrapper interruption after native commit')
        with self.assertRaises(RuntimeError): native.dispatch(self.workspace,'v1',args,'synthetic',runner=crash)
        _,key=native.arguments('v1',args,'synthetic')
        head=native.ledger_state(ledger)['head']
        result=native.resume_native(self.workspace,key,process_stopped=True)
        self.assertEqual(result['state'],'reconcile-committed')
        self.assertEqual(native.ledger_state(ledger)['head'],head)

    def test_real_clock_and_mode_cannot_bypass_native_gates(self):
        with self.assertRaises(OperatorError): native.arguments('v1',self.freeze,'real')
        with self.assertRaises(OperatorError): native.dispatch(self.workspace,'v1',['review','--ledger',str(self.ledger)],'real')
        before=file_hash(self.ledger)
        state=native.ledger_state(self.ledger)
        self.assertEqual(state['mode'],'synthetic'); self.assertEqual(file_hash(self.ledger),before)
        self.assertEqual(state['progress']['pending'],0)

    def test_qualification_uses_fresh_native_decision_ledger_and_requires_real_authority(self):
        decisions=self.root/'qualification-decisions.sqlite'
        args=['qualify','--decisions',str(decisions),'--reference',str(self.root/'reference.json'),
            '--history',str(self.root/'history.json'),'--mode','real','--cutoff','2026-11-09T12:00:00Z']
        done=subprocess.run([sys.executable,'-B','-m','premonition_operator','--workspace',str(self.workspace),'native',
            '--engine','v1','--mode','real','--',*args],cwd=SOURCE,capture_output=True,text=True)
        self.assertEqual(done.returncode,2); self.assertFalse(decisions.exists())
        args[args.index('--mode')+1]='synthetic'; args+=['--clock','2026-11-09T12:00:00Z']
        result=native.dispatch(self.workspace,'v1',args,'synthetic')
        self.assertEqual(result['state'],'committed')
        self.assertEqual(native.ledger_state(decisions)['decision']['status'],'PASS')


if __name__ == '__main__': unittest.main()
