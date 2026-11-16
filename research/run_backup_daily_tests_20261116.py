"""Daily transition and retained-ACK regressions; synthetic data and fake mail only."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode=True
from datetime import datetime,timedelta
from contextlib import closing
import json,sqlite3,unittest,shutil
from unittest.mock import patch
from research import b2b_backup_notification_runtime as m
from research.run_b2b_notification_tests_20261103 import B05Tests
from research.home_backup_storage import BackupSchedule,LabFailure,OwnedHomeLab
from research.home_backup_jobs import SyntheticVPS,SyntheticHomeJob

class RetainedReceiptTests(B05Tests):
    def test_deleted_with_bound_receipt_stays_complete(self):
        self.install('deleted')
        with sqlite3.connect(self.config['backup_control']) as db:
            db.execute('CREATE TABLE events(code TEXT,backup_id TEXT)')
            db.execute('INSERT INTO events VALUES (?,?)',('offsite_receipt_recorded','1'*32))
        self.monitor(3*24*60+5)
        self.assertFalse(any(x[1].endswith(self.slot+' JST') for x in self.messages))
        facts=m.slot_facts(m.read_backups(self.config['backup_control']),self.slot,self.config['namespace'])
        self.assertEqual(facts,{'ready':False,'complete':True})
    def test_deleted_without_receipt_still_alerts(self):
        self.install('deleted');self.monitor(180);self.assertEqual(len(self.messages),1)
    def test_receipt_for_other_backup_does_not_suppress(self):
        self.install('deleted')
        with sqlite3.connect(self.config['backup_control']) as db:
            db.execute('CREATE TABLE events(code TEXT,backup_id TEXT)')
            db.execute('INSERT INTO events VALUES (?,?)',('offsite_receipt_recorded','9'*32))
        self.monitor(180);self.assertEqual(len(self.messages),1)
    def test_deleted_wrong_namespace_still_refused(self):
        row=self.row('deleted',namespace='9'*32);row['receipt_confirmed']=1
        self.assertEqual(m.slot_facts([row],self.slot,self.config['namespace'])['complete'],False)
    def test_delete_pending_with_receipt_complete(self):
        row=self.row('delete_pending');row['receipt_confirmed']=1
        self.assertEqual(m.slot_facts([row],self.slot,self.config['namespace']),{'ready':False,'complete':True})
    def test_deleted_bad_hash_refused(self):
        row=self.row('deleted');row.update(receipt_confirmed=1,sha256='bad')
        self.assertFalse(m.slot_facts([row],self.slot,self.config['namespace'])['complete'])

class DailyTests(B05Tests):
    def setUp(self):
        super().setUp()
        self.now=datetime(2026,11,17,tzinfo=m.JST)
        self.config.update(generation_times_jst='00:00',activation_from=self.now.isoformat(timespec='minutes'),defer_until_activation=True)
        self.slot=m.slot_key(self.now,self.config);self.save_grant()
    def test_daily_midnight_key_and_anchor(self):
        self.assertEqual(m.anchor(self.now+timedelta(minutes=9),pull=True,config=self.config),self.now-timedelta(days=1))
        self.assertEqual(m.anchor(self.now+timedelta(minutes=10),pull=True,config=self.config),self.now)
        with self.assertRaises(ValueError):m.slot_key(self.now+timedelta(hours=7),self.config)
    def test_daily_slots_only_since_new_epoch(self):
        self.assertEqual(list(m.slots_since(self.now,self.now+timedelta(days=2,hours=23),self.config)),
                         [m.slot_key(self.now+timedelta(days=n),self.config) for n in range(3)])
    def test_no_pre_activation_backup_or_mail(self):
        calls=[]
        now=self.now-timedelta(hours=1)
        self.assertEqual(m.pc_job(self.config,self.grant,run_backup=lambda:(calls.append(1) or 0,{}),now=now),0)
        self.assertEqual(m.generation_job(self.config,self.grant,run_backup=lambda:calls.append(1),now_fn=lambda:now),0)
        self.assertFalse(calls)
        self.assertEqual(self.monitor(-1),[])
    def test_first_pull_defers_until_ten_minutes(self):
        calls=[]
        m.pc_job(self.config,self.grant,run_backup=lambda:(calls.append(1) or 0,{'status':'completed'}),reporter=lambda *a:None,now=self.now+timedelta(minutes=9))
        self.assertFalse(calls)
        m.pc_job(self.config,self.grant,run_backup=lambda:(calls.append(1) or 0,{'status':'completed'}),reporter=lambda *a:None,now=self.now+timedelta(minutes=10))
        self.assertEqual(len(calls),1)
    def test_daily_deadline_and_ack_report(self):
        self.assertEqual(self.monitor(179),[])
        self.monitor(180);self.assertEqual(len(self.messages),1)
        payload={'namespace':self.config['namespace'],'slot':self.slot,'n':1,'state':'succeeded','code':''}
        self.assertTrue(m.process_report(self.config,self.grant,payload,self.now+timedelta(minutes=10),self.send)['recorded'])
    # Inherited legacy fixtures use legacy seven-o'clock slots; run them separately.

class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.last=datetime(2026,11,16,12,tzinfo=m.JST);self.first=datetime(2026,11,17,tzinfo=m.JST)
        self.transition={'previous_times_jst':'07:00,12:00,17:00,23:00',
                         'previous_until':self.last.isoformat(timespec='minutes'),
                         'first_generation_at':self.first.isoformat(timespec='minutes')}
        self.s=BackupSchedule.parse('00:00',10,self.transition)
    def test_transition_next_and_old_keys(self):
        self.assertEqual(self.s.next(self.last),self.first)
        self.assertEqual(self.s.next(self.first),self.first+timedelta(days=1))
        self.assertEqual(self.s.key(self.last),self.transition['previous_until'])
        with self.assertRaises(LabFailure):self.s.key(self.last+timedelta(hours=5))
    def test_no_false_gap_across_cancelled_slots(self):
        old=[self.last-timedelta(hours=5),self.last]
        self.assertFalse(self.s.missing_between([t.isoformat(timespec='minutes') for t in old+[self.first]]))
        self.assertTrue(self.s.missing_between([self.last.isoformat(timespec='minutes'),(self.first+timedelta(days=1)).isoformat(timespec='minutes')]))
    def test_before_first_expected_stays_old(self):
        self.assertEqual(self.s.expected(self.first+timedelta(minutes=9)),self.last)
        self.assertEqual(self.s.expected(self.first+timedelta(minutes=10)),self.first)
        self.assertFalse(self.s.overdue(self.last.isoformat(),self.first+timedelta(minutes=24)))
        self.assertTrue(self.s.overdue(self.last.isoformat(),self.first+timedelta(minutes=25)))
    def test_bad_transition_refused(self):
        for key,value in [('previous_until',self.first.isoformat()),('first_generation_at',self.last.isoformat()),('previous_times_jst','bad')]:
            with self.subTest(key=key),self.assertRaises(LabFailure):BackupSchedule.parse('00:00',10,{**self.transition,key:value})
    def test_generate_and_pull_with_old_receipts(self):
        lab=OwnedHomeLab(shutil.which('node'))
        # Retain this owned synthetic lab rather than deleting evidence.
        lab.source_lab._temp._finalizer.detach()
        with closing(sqlite3.connect(lab.source_lab.source)) as db:
            db.execute('CREATE TABLE synthetic_values(id INTEGER PRIMARY KEY, value TEXT)')
            db.execute("INSERT INTO synthetic_values VALUES (1,'synthetic-only')")
            db.commit()
        old=BackupSchedule.parse('07:00,12:00,17:00,23:00',10)
        server=SyntheticVPS(lab,schedule=old,staging_days=3,staging_limit_bytes=256*1024*1024)
        home=SyntheticHomeJob(lab,server,schedule=old)
        server.generate(self.last);self.assertEqual(home.run_slot(self.last+timedelta(minutes=10))['status'],'completed')
        server.schedule=self.s;home.schedule=self.s
        server.generate(self.first)
        result=home.run_slot(self.first+timedelta(minutes=10))
        self.assertEqual(result['status'],'completed');self.assertEqual(result['received'],1)
        server.generate(self.first+timedelta(days=1))
        result=home.run_slot(self.first+timedelta(days=1,minutes=10))
        self.assertEqual(result['status'],'completed')
        rows=server.state.rows("SELECT state FROM backups")
        self.assertEqual([r['state'] for r in rows],['acked']*3)

if __name__=='__main__':
    loader=unittest.TestLoader();suite=unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(B05Tests))
    for cls in (RetainedReceiptTests,DailyTests):
        suite.addTests(cls(name) for name in cls.__dict__ if name.startswith('test_'))
    suite.addTests(loader.loadTestsFromTestCase(ScheduleTests))
    unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() or sys.exit(1)
