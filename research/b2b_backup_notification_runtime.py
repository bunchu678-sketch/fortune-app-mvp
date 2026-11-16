"""B05 scoped wrappers and per-JST-slot notification ledger. Standard library only."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode=True
from contextlib import closing
from datetime import datetime,timedelta,timezone,time as wall_time
import argparse,base64,hashlib,json,os,re,shlex,sqlite3,subprocess,time

JST=timezone(timedelta(hours=9))
TIMES=(7,12,17,23)
TEST_ID='test:b05-20261103'
TEST_SUBJECT='【テスト】B2Bバックアップ失敗通知（2026-11-03）'

def instant(value):
    d=datetime.fromisoformat(value) if isinstance(value,str) else value
    if d.utcoffset() is None:raise ValueError('timezone_required')
    return d.astimezone(JST)

def configured_times(config=None):
    text=(config or {}).get('generation_times_jst','07:00,12:00,17:00,23:00')
    if not isinstance(text,str) or not re.fullmatch(r'\d{2}:\d{2}(,\d{2}:\d{2}){0,3}',text):
        raise ValueError('invalid_schedule')
    values=tuple(wall_time.fromisoformat(t) for t in text.split(','))
    if values!=tuple(sorted(set(values))):raise ValueError('invalid_schedule')
    return values

def slot_key(value,config=None):
    d=instant(value)
    if d.timetz().replace(tzinfo=None) not in configured_times(config):raise ValueError('invalid_slot')
    return d.isoformat(timespec='minutes')

def anchor(now,pull=False,config=None):
    now=instant(now)-(timedelta(minutes=10) if pull else timedelta())
    times=configured_times(config)
    values=[datetime.combine(now.date(),t,JST) for t in times]
    return max((d for d in values if d<=now),default=datetime.combine(now.date()-timedelta(days=1),times[-1],JST))

def slots_since(start,now,config=None):
    first=instant(start);now=instant(now);day=first.date()
    while day<=now.date():
        for value in configured_times(config):
            d=datetime.combine(day,value,JST)
            if first<=d<=now:yield slot_key(d,config)
        day+=timedelta(days=1)

def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':')).encode()

def validate_grant(config,path,action,now=None):
    grant=json.loads(Path(path).read_bytes());now=instant(now or datetime.now(JST))
    if (config.get('enabled') is not True or config.get('mode') not in ('production','synthetic')
        or grant.get('kind')!='fortune-backup-execution-grant-v1' or grant.get('mode')!=config['mode']
        or grant.get('config_sha256')!=hashlib.sha256(canonical(config)).hexdigest()
        or action not in grant.get('actions',[]) or now>=instant(grant['expires_at'])):
        raise ValueError('notification_execution_not_authorized')

class Store:
    def __init__(self,path):
        self.path=Path(path)
        with self.db() as db:
            db.executescript('''
CREATE TABLE IF NOT EXISTS attempts(slot TEXT,phase TEXT,n INTEGER,state TEXT,at TEXT,code TEXT,PRIMARY KEY(slot,phase,n));
CREATE TABLE IF NOT EXISTS deliveries(event TEXT PRIMARY KEY,slot TEXT,kind TEXT,state TEXT,at TEXT,subject TEXT);
CREATE TABLE IF NOT EXISTS observations(slot TEXT PRIMARY KEY,state TEXT,at TEXT);
''')
        if os.name!='nt':self.path.chmod(0o600)

    def db(self):
        db=sqlite3.connect(self.path,timeout=5);db.row_factory=sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        return closing_transaction(db)

    def allocate(self,slot,phase,maximum,now):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            n=db.execute('SELECT coalesce(max(n),0)+1 FROM attempts WHERE slot=? AND phase=?',(slot,phase)).fetchone()[0]
            if n>maximum:return None
            db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?)',(slot,phase,n,'started',instant(now).isoformat(),''))
            return n

    def record(self,slot,phase,n,state,now,code=''):
        if phase not in ('pc','generation') or state not in ('started','failed','succeeded') or not re.fullmatch('[a-z_]{0,64}',code):raise ValueError('invalid_status')
        with self.db() as db:
            db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?) ON CONFLICT(slot,phase,n) DO UPDATE SET state=excluded.state,at=excluded.at,code=excluded.code WHERE excluded.state='succeeded' OR (attempts.state='started' AND excluded.state!='started')",(slot,phase,n,state,instant(now).isoformat(),code))

    def terminal(self,slot,phase,limit):
        with self.db() as db:
            row=db.execute('SELECT n,state FROM attempts WHERE slot=? AND phase=? ORDER BY n DESC LIMIT 1',(slot,phase)).fetchone()
            return bool(row and row['n']>=limit and row['state']=='failed')

    def reserve(self,event,slot,kind,subject,now):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            result=db.execute('INSERT OR IGNORE INTO deliveries VALUES (?,?,?,?,?,?)',(event,slot,kind,'sending',instant(now).isoformat(),subject))
            return result.rowcount==1

    def delivery(self,event,state,now):
        with self.db() as db:db.execute('UPDATE deliveries SET state=?,at=? WHERE event=?',(state,instant(now).isoformat(),event))

    def observe(self,slot,state,now):
        with self.db() as db:db.execute('INSERT INTO observations VALUES (?,?,?) ON CONFLICT(slot) DO UPDATE SET state=excluded.state,at=excluded.at',(slot,state,instant(now).isoformat()))

    def deliveries(self):
        with self.db() as db:return [dict(r) for r in db.execute('SELECT * FROM deliveries ORDER BY at')]

    def recover_uncertain_sends(self,now):
        # A process may have died after SMTP acceptance. Never retry its reservation.
        with self.db() as db:
            for row in db.execute("SELECT event,at FROM deliveries WHERE state='sending'").fetchall():
                if instant(now)-instant(row['at'])>timedelta(seconds=60):
                    db.execute("UPDATE deliveries SET state='unknown_no_automatic_resend' WHERE event=? AND state='sending'",(row['event'],))

class closing_transaction:
    def __init__(self,db):self.db=db
    def __enter__(self):return self.db
    def __exit__(self,kind,value,tb):
        try:
            if kind:self.db.rollback()
            else:self.db.commit()
        finally:self.db.close()

def read_backups(path):
    path=Path(path)
    if not path.is_file():return []
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)) as db:
        db.row_factory=sqlite3.Row;db.execute('PRAGMA query_only=ON')
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        proof=("EXISTS(SELECT 1 FROM events e WHERE e.backup_id=b.id AND e.code='offsite_receipt_recorded')"
               if 'events' in tables else '0')
        return [dict(r) for r in db.execute('SELECT b.id,b.slot,b.state,b.sha256,b.metadata,'+
                                           proof+' AS receipt_confirmed FROM backups b')]

def locally_completed(path,slot):
    path=Path(path)
    if not path.is_file():return False
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)) as db:
        db.execute('PRAGMA query_only=ON')
        return bool(db.execute("SELECT 1 FROM runs WHERE slot=? AND state='completed'",(slot,)).fetchone())

def slot_facts(rows,slot,namespace):
    for row in rows:
        if row['slot']!=slot or row['state'] not in ('ready','acked','delete_pending','deleted'):continue
        try:
            metadata=json.loads(row['metadata'])
            bound=(metadata['id']==row['id'] and metadata['slot']==slot and metadata['generation']==namespace
                and bool(re.fullmatch('[0-9a-f]{64}',row['sha256'])))
        except Exception:bound=False
        if bound:
            # The existing authenticated ACK is emitted only after HDD SHA/AEAD/SQLite
            # verification and durable verified receipt; it binds the same ID and SHA.
            return {'ready':row['state'] in ('ready','acked'),
                    'complete':row['state']=='acked' or
                        (row['state'] in ('delete_pending','deleted') and row.get('receipt_confirmed')==1)}
    return {'ready':False,'complete':False}

def decide(config,store,slot,now,facts):
    now=instant(now)
    if instant(slot)<instant(config['activation_from']) or instant(slot)>now:return None
    if facts['complete']:return 'complete'
    if store.terminal(slot,'pc',4):return 'pc_final_failure'
    if not facts['ready'] and store.terminal(slot,'generation',3):return 'generation_final_failure'
    if now>=instant(slot)+timedelta(hours=3):return 'deadline_unfinished'
    return None

def deliver(config,grant,store,event,slot,kind,reason,now,send,complete):
    validate_grant(config,grant,'notify',now)
    subject=TEST_SUBJECT if kind=='test' else '【B2Bバックアップ】保存未完了 '+slot+' JST'
    if not store.reserve(event,slot,kind,subject,now):return 'already_attempted'
    if kind!='test' and complete(slot):
        store.delivery(event,'suppressed_recovered',now);return 'suppressed_recovered'
    body=('これはB2Bバックアップ失敗通知のテストです。実際の障害ではありません。\n件名のメールが届いたかCodexへお知らせください。'
          if kind=='test' else '予定回: '+slot+' JST\n判定: '+reason+'\n保存完了または対応する受領確認を確認できません。')
    try:
        send(config['recipient'],subject,body)
    except Exception:
        # SMTP acceptance may have occurred before a disconnect. Do not resend.
        store.delivery(event,'unknown_no_automatic_resend',now);return 'unknown_no_automatic_resend'
    store.delivery(event,'provider_accepted',now);return 'provider_accepted'

def monitor(config,grant,store,now,rows_provider,send):
    validate_grant(config,grant,'monitor',now);store.recover_uncertain_sends(now);results=[]
    for slot in slots_since(config['activation_from'],now,config):
        facts=slot_facts(rows_provider(),slot,config['namespace'])
        reason=decide(config,store,slot,now,facts)
        if reason=='complete':store.observe(slot,'complete',now);continue
        if reason:
            state=deliver(config,grant,store,'slot:'+config['namespace']+':'+slot,slot,'alert',reason,now,send,
                lambda key:slot_facts(rows_provider(),key,config['namespace'])['complete'])
            results.append({'slot':slot,'reason':reason,'delivery':state})
    return results

def smtp_sender(config):
    sys.path.insert(0,config['code_root'])
    from mail_delivery import SMTPConfig,SMTPMailTransport,TextMail
    def send(recipient,subject,body):
        cfg=json.loads(Path(config['smtp_config']).read_bytes())
        path=Path(cfg['password_file'])
        if str(path)!='/var/lib/fortune-mari/mail/smtp.password':raise ValueError('smtp_reference_mismatch')
        transport=SMTPMailTransport(SMTPConfig(cfg['host'],cfg['port'],cfg['username'],path.read_text(),
            sender=cfg['sender'],security=cfg['security'],timeout=10))
        transport.send(TextMail(recipient,subject,body))
    return send

def get_server_store(config):return Store(config['state_path'])
def production_monitor(config,grant,now=None):
    now=now or datetime.now(JST);store=get_server_store(config)
    return monitor(config,grant,store,now,lambda:read_backups(config['backup_control']),smtp_sender(config))

def process_report(config,grant,payload,now=None,send=None):
    now=instant(now or datetime.now(JST));validate_grant(config,grant,'report',now)
    if set(payload)!={'namespace','slot','n','state','code'} or payload['namespace']!=config['namespace']:raise ValueError('invalid_report')
    slot=slot_key(payload['slot'],config)
    if instant(slot)<instant(config['activation_from']) or instant(slot)>now or type(payload['n']) is not int or not 1<=payload['n']<=4:raise ValueError('invalid_report_slot')
    if payload['state'] not in ('started','failed','succeeded') or payload['code'] not in ('','job_failed','receipt_unconfirmed'):raise ValueError('invalid_report_state')
    store=get_server_store(config);store.record(slot,'pc',payload['n'],payload['state'],now,payload['code'])
    results=[]
    if payload['state']=='failed' and payload['n']==4:
        results=monitor(config,grant,store,now,lambda:read_backups(config['backup_control']),send or smtp_sender(config))
    return {'recorded':True,'final_notifications':results}

def report_pc(config,grant,slot,n,state,code=''):
    validate_grant(config,grant,'report')
    ssh=json.loads(Path(config['backup_config']).read_bytes())['ssh']
    known=Path(ssh['known_hosts']).read_text().split()
    if (known[0]!=ssh['host'] or known[1]!='ssh-ed25519' or
        'SHA256:'+base64.b64encode(hashlib.sha256(base64.b64decode(known[2])).digest()).decode().rstrip('=')!=ssh['host_key_fingerprint']):raise ValueError('host_pin_mismatch')
    args=[ssh['ssh_executable'],'-F','NUL','-T','-a','-x','-i',ssh['identity_file'],'-p',str(ssh['port'])]
    for key,value in [('BatchMode','yes'),('IdentitiesOnly','yes'),('StrictHostKeyChecking','yes'),('UserKnownHostsFile',ssh['known_hosts']),('GlobalKnownHostsFile','NUL'),('UpdateHostKeys','no'),('HostKeyAlgorithms','ssh-ed25519'),('ClearAllForwardings','yes'),('ConnectTimeout','12'),('PasswordAuthentication','no'),('KbdInteractiveAuthentication','no')]:args+=['-o',key+'='+value]
    command=['/usr/bin/python3.12','-B',config['remote_runtime'],'report','--config',config['remote_config'],'--grant',config['remote_grant']]
    result=subprocess.run([*args,ssh['user']+'@'+ssh['host'],shlex.join(command)],input=canonical({'namespace':config['namespace'],'slot':slot,'n':n,'state':state,'code':code}),capture_output=True,timeout=35)
    if result.returncode:raise ValueError('status_report_unavailable')

def pc_job(config,grant,run_backup=None,reporter=None,now=None):
    fixed_now=now
    now=instant(now or datetime.now(JST));validate_grant(config,grant,'receive_status',now)
    if config.get('defer_until_activation') is True and now<instant(config['activation_from'])+timedelta(minutes=10):return 0
    slot=slot_key(anchor(now,pull=True,config=config),config);store=Store(config['state_path'])
    def original():
        result=subprocess.run([sys.executable,'-B',str(Path(config['code_root'])/'adapters/backup_client.py'),
            '--config',config['backup_config'],'--approval',config['backup_approval'],'--catch-up'],capture_output=True)
        try:return result.returncode,json.loads(result.stdout)
        except Exception:return result.returncode,{'status':'failed'}
    run_backup=run_backup or original
    reporter=reporter or (lambda *values:report_pc(config,grant,*values))
    if instant(slot)<instant(config['activation_from']):return run_backup()[0]
    # A durable receipt already exists: preserve normal catch-up, without counting
    # an already completed invocation as another failed retry of this slot.
    if locally_completed(config['backup_control'],slot):return run_backup()[0]
    n=store.allocate(slot,'pc',4,now)
    if n is None:return 0
    try:reporter(slot,n,'started','')
    except Exception:pass
    try:exit_code,result=run_backup()
    except Exception:exit_code,result=2,{'status':'failed'}
    state='succeeded' if exit_code==0 and result.get('status') in ('completed','already_completed') else 'failed'
    code='' if state=='succeeded' else 'job_failed'
    try:
        if state=='failed' and any(r['slot']==slot and r['state']=='verified' for r in read_backups(config['backup_control'])):code='receipt_unconfirmed'
    except Exception:pass
    try:store.record(slot,'pc',n,state,fixed_now or datetime.now(JST),code)
    except Exception:pass  # notification ledger failure must not replace backup exit status
    try:reporter(slot,n,state,code)
    except Exception:pass
    return exit_code

def generation_job(config,grant,run_backup=None,now_fn=None,sleep_fn=time.sleep):
    now_fn=now_fn or (lambda:datetime.now(JST));now=instant(now_fn())
    validate_grant(config,grant,'generate_status',now)
    if config.get('defer_until_activation') is True and now<instant(config['activation_from']):return 0
    slot=slot_key(anchor(now,config=config),config)
    def original():
        p=subprocess.run([sys.executable,'-B',str(Path(config['code_root'])/'adapters/backup_ssh.py'),
            '--config',config['backup_config'],'--approval',config['backup_approval'],'--generate'],capture_output=True)
        return p.returncode
    run_backup=run_backup or original
    if instant(slot)<instant(config['activation_from']):return run_backup()
    store=get_server_store(config)
    for _ in range(3):
        if slot_facts(read_backups(config['backup_control']),slot,config['namespace'])['ready']:return 0
        now=instant(now_fn());n=store.allocate(slot,'generation',3,now)
        if n is None:break
        target=instant(slot)+timedelta(minutes=(n-1)*10)
        if now<target:sleep_fn((target-now).total_seconds())
        if instant(now_fn())>instant(slot)+timedelta(minutes=30):
            store.record(slot,'generation',n,'failed',now_fn(),'generation_window_missed');break
        try:run_backup()
        except Exception:pass
        success=slot_facts(read_backups(config['backup_control']),slot,config['namespace'])['ready']
        store.record(slot,'generation',n,'succeeded' if success else 'failed',now_fn(),'' if success else 'generation_failed')
        if success:return 0
    try:production_monitor(config,grant,now_fn())
    except Exception:pass  # mail failure must not create an extra generation attempt
    return 2

def cli():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['pc','generate','monitor','report','test','status'])
    parser.add_argument('--config',required=True);parser.add_argument('--grant',required=True);args=parser.parse_args()
    try:config=json.loads(Path(args.config).read_bytes())
    except Exception:
        if args.action in ('pc','generate'):return 70
        raise
    if args.action=='pc':
        try:
            result=pc_job(config,args.grant);print(json.dumps({'status':'backup_entry_finished','exit_code':result}));return result
        except Exception:return 70  # caller falls back to the unchanged backup entry
    if args.action=='generate':
        invoked=False
        def original():
            nonlocal invoked
            invoked=True
            return subprocess.run([sys.executable,'-B',str(Path(config['code_root'])/'adapters/backup_ssh.py'),
                '--config',config['backup_config'],'--approval',config['backup_approval'],'--generate'],capture_output=True).returncode
        try:
            result=generation_job(config,args.grant,run_backup=original);print(json.dumps({'status':'generation_wrapper_finished','exit_code':result}));return result
        except Exception:return 2 if invoked else 70
    if args.action=='report':
        body=sys.stdin.buffer.read(4097)
        if len(body)>4096:raise ValueError('report_size_refused')
        print(json.dumps(process_report(config,args.grant,json.loads(body))));return 0
    if args.action=='monitor':print(json.dumps({'checked_at_jst':datetime.now(JST).isoformat(),'notifications':production_monitor(config,args.grant)}));return 0
    if args.action=='test':
        store=get_server_store(config);now=datetime.now(JST)
        result=deliver(config,args.grant,store,TEST_ID,'TEST','test','test',now,smtp_sender(config),lambda slot:False)
        print(json.dumps({'test_id':TEST_ID,'subject':TEST_SUBJECT,'sent_at_jst':now.isoformat(),'result':result,'mailbox_received_confirmed':False},ensure_ascii=False));return 0
    validate_grant(config,args.grant,'monitor');store=get_server_store(config)
    print(json.dumps({'deliveries':store.deliveries(),'activation_from':config['activation_from']}));return 0

if __name__=='__main__':
    try:raise SystemExit(cli())
    except Exception:
        print('{"status":"failed","code":"notification_operation_failed"}');raise SystemExit(2)
