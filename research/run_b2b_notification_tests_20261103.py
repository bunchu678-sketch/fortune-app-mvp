"""Isolated B05 tests; no real SMTP, SSH, disks, tasks or application databases."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode=True
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
import hashlib,json,sqlite3,unittest,uuid,subprocess
from unittest.mock import patch
from research import b2b_backup_notification_runtime as m

class B05Tests(unittest.TestCase):
    def setUp(self):
        base=Path(__file__).resolve().parents[1]/'outputs/b2b-notification-20261103/synthetic-cases'
        base.mkdir(parents=True,exist_ok=True);self.root=base/uuid.uuid4().hex;self.root.mkdir()
        self.now=datetime(2026,11,3,7,tzinfo=m.JST);self.slot=m.slot_key(self.now)
        self.config={'enabled':True,'mode':'synthetic','namespace':'0'*32,'activation_from':self.slot,
            'state_path':str(self.root/'notification.sqlite3'),'backup_control':str(self.root/'control.sqlite3'),
            'recipient':'synthetic-only@example.invalid','code_root':str(self.root),'backup_config':str(self.root/'dummy.json'),'backup_approval':str(self.root/'dummy-grant.json')}
        self.grant=self.root/'grant.json';self.save_grant()
        with sqlite3.connect(self.config['backup_control']) as db:
            db.execute('CREATE TABLE backups(id TEXT,slot TEXT,state TEXT,sha256 TEXT,metadata TEXT)')
            db.execute('CREATE TABLE runs(slot TEXT,state TEXT)')
        self.store=m.Store(self.config['state_path']);self.messages=[]
    def tearDown(self):pass  # retain owned synthetic evidence; no recursive deletion
    def save_grant(self,actions=None):
        self.grant.write_bytes(m.canonical({'kind':'fortune-backup-execution-grant-v1','mode':'synthetic',
            'config_sha256':hashlib.sha256(m.canonical(self.config)).hexdigest(),'actions':actions or ['monitor','notify','report','generate_status','receive_status'],
            'expires_at':'2027-01-31T22:56:24+09:00'}))
    def send(self,*message):self.messages.append(message)
    def row(self,state='ready',slot=None,identifier='1'*32,namespace=None):
        slot=slot or self.slot
        return {'id':identifier,'slot':slot,'state':state,'sha256':'2'*64,
            'metadata':json.dumps({'id':identifier,'slot':slot,'generation':namespace or self.config['namespace']})}
    def install(self,state='ready',slot=None):
        row=self.row(state,slot)
        with sqlite3.connect(self.config['backup_control']) as db:
            db.execute('DELETE FROM backups');db.execute('INSERT INTO backups VALUES (?,?,?,?,?)',tuple(row[k] for k in ('id','slot','state','sha256','metadata')))
    def failed(self,phase='pc',n=4):self.store.record(self.slot,phase,n,'failed',self.now,'job_failed')
    def monitor(self,minutes=40,rows=None):
        provider=rows or (lambda:m.read_backups(self.config['backup_control']))
        return m.monitor(self.config,self.grant,self.store,self.now+timedelta(minutes=minutes),provider,self.send)

    def test_initial_failure_sends_nothing(self):self.failed(n=1);self.monitor();self.assertEqual(self.messages,[])
    def test_pc_three_failures_still_waits_for_fourth(self):self.failed(n=3);self.monitor();self.assertEqual(self.messages,[])
    def test_pc_final_failure_one_message(self):self.failed();self.monitor();self.assertEqual(len(self.messages),1)
    def test_generation_three_attempts_final(self):self.failed('generation',3);self.monitor(25);self.assertEqual(len(self.messages),1)
    def test_generation_first_two_no_message(self):self.failed('generation',2);self.monitor(25);self.assertEqual(self.messages,[])
    def test_generation_ready_prevents_generation_failure_mail(self):self.install();self.failed('generation',3);self.monitor(25);self.assertEqual(self.messages,[])
    def test_recovery_suppresses_old_failure(self):self.install('acked');self.failed();self.monitor();self.assertEqual(self.messages,[])
    def test_recovered_before_send_suppressed(self):
        self.failed();calls=[]
        def rows():calls.append(1);return [self.row('ready' if len(calls)==1 else 'acked')]
        self.monitor(rows=rows);self.assertEqual(self.messages,[]);self.assertEqual(self.store.deliveries()[0]['state'],'suppressed_recovered')
    def test_verified_without_ack_not_complete(self):self.install('ready');self.failed();self.monitor();self.assertEqual(len(self.messages),1)
    def test_ack_wrong_namespace_not_complete(self):
        self.failed();self.monitor(rows=lambda:[self.row('acked',namespace='9'*32)]);self.assertEqual(len(self.messages),1)
    def test_pc_never_started_deadline(self):
        self.monitor(179);self.assertEqual(self.messages,[]);self.monitor(180);self.assertEqual(len(self.messages),1)
    def test_generation_never_started_deadline(self):self.monitor(180);self.assertEqual(len(self.messages),1)
    def test_same_slot_generation_and_pc_one_message(self):
        self.failed('generation',3);self.monitor();self.failed();self.monitor(190);self.assertEqual(len(self.messages),1)
    def test_restart_dedup(self):
        self.failed();self.monitor();self.store=m.Store(self.config['state_path']);self.monitor();self.assertEqual(len(self.messages),1)
    def test_parallel_monitors_dedup(self):
        self.failed()
        with ThreadPoolExecutor(max_workers=6) as pool:list(pool.map(lambda _:self.monitor(),range(6)))
        self.assertEqual(len(self.messages),1)
    def test_send_unknown_not_retried(self):
        self.failed()
        def uncertain(*args):self.messages.append(args);raise OSError('synthetic acceptance uncertainty')
        for _ in range(2):m.monitor(self.config,self.grant,self.store,self.now+timedelta(hours=1),lambda:[],uncertain)
        self.assertEqual(len(self.messages),1);self.assertEqual(self.store.deliveries()[0]['state'],'unknown_no_automatic_resend')
    def test_crash_after_reservation_not_retried(self):
        self.failed();self.store.reserve('slot:'+self.config['namespace']+':'+self.slot,self.slot,'alert','synthetic',self.now)
        self.monitor();self.assertEqual(self.messages,[]);self.assertEqual(self.store.deliveries()[0]['state'],'unknown_no_automatic_resend')
    def test_next_slot_independent(self):
        self.failed();self.monitor();key=m.slot_key(self.now+timedelta(hours=5));self.store.record(key,'pc',4,'failed',self.now+timedelta(hours=5),'job_failed')
        m.monitor(self.config,self.grant,self.store,self.now+timedelta(hours=6),lambda:[],self.send)
        self.assertEqual(len(self.messages),2)
    def test_23_slot_deadline_next_day(self):
        start=datetime(2026,11,3,23,tzinfo=m.JST);self.config['activation_from']=m.slot_key(start);self.save_grant()
        m.monitor(self.config,self.grant,self.store,start+timedelta(hours=3)-timedelta(seconds=1),lambda:[],self.send)
        self.assertEqual(self.messages,[])
        m.monitor(self.config,self.grant,self.store,start+timedelta(hours=3),lambda:[],self.send);self.assertEqual(len(self.messages),1)
    def test_pre_activation_not_notified(self):
        self.config['activation_from']=m.slot_key(self.now+timedelta(hours=5));self.save_grant();self.failed();self.monitor(180);self.assertEqual(self.messages,[])
    def test_test_one_attempt_only(self):
        for _ in range(2):m.deliver(self.config,self.grant,self.store,m.TEST_ID,'TEST','test','test',self.now,self.send,lambda _:False)
        self.assertEqual(len(self.messages),1);self.assertIn('テスト',self.messages[0][1])
    def test_no_notify_grant_refused(self):
        self.save_grant(['monitor']);self.failed()
        with self.assertRaises(ValueError):self.monitor()
        self.assertEqual(self.messages,[])
    def test_disabled_refused(self):
        self.config['enabled']=False;self.save_grant();self.failed()
        with self.assertRaises(ValueError):self.monitor()
    def test_modified_config_refused(self):
        self.config['recipient']='changed@example.invalid';self.failed()
        with self.assertRaises(ValueError):self.monitor()
    def test_expired_refused(self):
        with self.assertRaises(ValueError):m.validate_grant(self.config,self.grant,'notify',datetime(2027,2,1,tzinfo=m.JST))
    def test_invalid_status_payload_refused(self):
        payload={'namespace':self.config['namespace'],'slot':self.slot,'n':5,'state':'failed','code':'job_failed'}
        with self.assertRaises(ValueError):m.process_report(self.config,self.grant,payload,self.now,self.send)
    def test_out_of_order_started_does_not_erase_failure(self):
        self.failed();self.store.record(self.slot,'pc',4,'started',self.now);self.assertTrue(self.store.terminal(self.slot,'pc',4))
    def test_pc_three_internal_file_failures_not_terminal(self):
        calls=[]
        def reporter(*args):calls.append(args)
        for n in range(3):
            result=m.pc_job(self.config,self.grant,run_backup=lambda:(2,{'status':'failed'}),reporter=reporter,now=self.now+timedelta(minutes=10+n*10))
            self.assertEqual(result,2)
        self.assertFalse(self.store.terminal(self.slot,'pc',4))
    def test_pc_limit_four_preserved(self):
        calls=[]
        for n in range(5):m.pc_job(self.config,self.grant,run_backup=lambda:(calls.append(1) or 2,{'status':'failed'}),reporter=lambda *a:None,now=self.now+timedelta(minutes=10+n*10))
        self.assertEqual(len(calls),4)
    def test_completed_invocations_do_not_consume_retries(self):
        with sqlite3.connect(self.config['backup_control']) as db:db.execute('INSERT INTO runs VALUES (?,?)',(self.slot,'completed'))
        calls=[]
        for _ in range(5):m.pc_job(self.config,self.grant,run_backup=lambda:(calls.append(1) or 0,{'status':'already_completed'}),reporter=lambda *a:None,now=self.now+timedelta(minutes=10))
        self.assertEqual(len(calls),5);self.assertFalse(self.store.terminal(self.slot,'pc',4))
    def test_receipt_unconfirmed_reported_distinctly(self):
        self.install('verified');reports=[]
        m.pc_job(self.config,self.grant,run_backup=lambda:(2,{'status':'failed'}),reporter=lambda *a:reports.append(a),now=self.now+timedelta(minutes=10))
        self.assertEqual(reports[-1][-1],'receipt_unconfirmed')
    def test_generation_retries_keep_existing_successful_copy(self):
        clock=[self.now];calls=[]
        def original():
            calls.append(1)
            if len(calls)==2:self.install('ready')
            return 2 if len(calls)==1 else 0
        def sleep(n):clock[0]+=timedelta(seconds=n)
        result=m.generation_job(self.config,self.grant,original,lambda:clock[0],sleep)
        self.assertEqual(result,0);self.assertEqual(len(calls),2)
        m.generation_job(self.config,self.grant,original,lambda:clock[0],sleep);self.assertEqual(len(calls),2)
    def test_generation_three_failures_exact(self):
        clock=[self.now];calls=[]
        with patch.object(m,'production_monitor',return_value=[]) as notify:
            result=m.generation_job(self.config,self.grant,lambda:(calls.append(1) or 2),lambda:clock[0],lambda n:clock.__setitem__(0,clock[0]+timedelta(seconds=n)))
        self.assertEqual(result,2);self.assertEqual(len(calls),3);self.assertEqual(clock[0],self.now+timedelta(minutes=20));notify.assert_called_once()
    def test_pc_setup_failure_returns_fallback_signal(self):
        config=self.root/'invalid-config.json';config.write_text('{}')
        p=subprocess.run([sys.executable,'-B',m.__file__,'pc','--config',str(config),'--grant',str(self.grant)],capture_output=True)
        self.assertEqual(p.returncode,70)
    def test_pc_report_unavailable_keeps_successful_backup(self):
        def unavailable(*args):raise OSError('synthetic reporting failure')
        result=m.pc_job(self.config,self.grant,run_backup=lambda:(0,{'status':'completed'}),reporter=unavailable,now=self.now+timedelta(minutes=10))
        self.assertEqual(result,0)
    def test_pc_notification_ledger_failure_keeps_successful_backup(self):
        with patch.object(m.Store,'record',side_effect=sqlite3.OperationalError('synthetic ledger failure')):
            result=m.pc_job(self.config,self.grant,run_backup=lambda:(0,{'status':'completed'}),reporter=lambda *a:None,now=self.now+timedelta(minutes=10))
        self.assertEqual(result,0)
    def test_notification_failure_does_not_add_fourth_generation(self):
        clock=[self.now];calls=[]
        with patch.object(m,'production_monitor',side_effect=OSError('synthetic notification failure')):
            result=m.generation_job(self.config,self.grant,lambda:(calls.append(1) or 2),lambda:clock[0],lambda n:clock.__setitem__(0,clock[0]+timedelta(seconds=n)))
        self.assertEqual(result,2);self.assertEqual(len(calls),3)
    def test_completed_target_suppresses_other_file_failure(self):
        self.install('acked');self.failed(n=4);self.monitor();self.assertEqual(self.messages,[])
    def test_repeated_terminal_pc_reports_single_delivery(self):
        payload={'namespace':self.config['namespace'],'slot':self.slot,'n':4,'state':'failed','code':'job_failed'}
        for _ in range(2):m.process_report(self.config,self.grant,payload,self.now+timedelta(minutes=40),self.send)
        self.monitor();self.assertEqual(len(self.messages),1)

if __name__=='__main__':unittest.main(verbosity=2)
