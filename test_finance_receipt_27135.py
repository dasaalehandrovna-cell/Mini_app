"""Offline integration: real forwarding.sqlite3 receipt and finance ledger, fake MEGA transport."""
import json,os,shutil,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
import bot
import mini_app as ma
from finance_parser import Transaction
from forwarding_sql import ForwardStore,valid_web_operation,WEB_FINANCE_WRITES
from storage import Storage
from mega_backup import MegaSnapshots
from mega_restore_v275 import restore_from_mega

CID=12345
DAY='2026-12-27'

class Receipt(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        self.local=self.root/'data';self.remote=self.root/'cloud';self.remote.mkdir()
        self.env={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_MINI_1':'bot','MEGA_EMAIL':'unused','MEGA_PASSWORD':'unused','RCLONE_BIN':str(Path(__file__).with_name('fake_rclone_275.py'))}
        self.store=Storage(self.local);self.rules=ForwardStore(self.local,CID)
        self.rules.set_setting(CID,'finance_mode','visible')
        self.rules.remember(CID,"test","private")
        self.store.add_transaction(CID,'baseline',DAY,Transaction(-100,'ARS','base',False),1)
        self.mega=self.cloud()
        self.app=SimpleNamespace(STORE=self.store,BOT_TOKEN='test-only',OWNER_ID=0,LOG=bot.LOG,RESTORE_BUSY=set(),today=lambda:DAY,tenant_rules=lambda uid:self.rules,chat_rules=lambda cid:self.rules,can_manage=lambda *a:False,MEGA=self.mega,_sync_bulk_finance=Mock(),_finance_change=self.edit,forwarding_confirm=self.ack)
        self.mega.snapshot()
    def cloud(self):
        m=MegaSnapshots(self.local,environ=self.env);m._rclone_env=dict(os.environ,FAKE_MEGA_ROOT=str(self.remote))
        return m
    def edit(self,cid,rec,tx,**kw):
        # Call the production bot edit function, not a simulated ledger mutation.
        with patch.object(bot,'STORE',self.store),patch.object(bot,'MEGA',self.mega),patch.object(bot,'refresh_shared_peer'):
            return bot._finance_change(cid,rec,tx,**kw)
    def ack(self,cid,module,timeout=1):
        self.mega.flush_critical_once()
        return MegaSnapshots.wait_critical(self.mega,cid,module,timeout=timeout)
    def api(self,action,**kw):
        p={'action':action,'chat':CID,'day':DAY,'currency':'ARS',**kw}
        if action in ma.FORM_KINDS and 'form_ticket' not in p:
            f=ma.form_begin(self.app,CID,CID,ma.FORM_KINDS[action]);p.update(form_ticket=f['form_ticket'],form_expires=f['expires'])
        with patch.object(self.mega,'wait_critical',side_effect=self.cloud_wait):
            return ma.data(self.app,CID,p)
    def cloud_wait(self,cid,module,timeout=1):
        self.mega.flush_critical_once()
        return MegaSnapshots.wait_critical(self.mega,cid,module,timeout=1)
    def receipt(self,op):
        raw=self.rules.get_setting(CID,f'web_operation:{CID}:{op}','')
        return json.loads(raw) if raw else None
    def test_create_edit_delete_and_recovery(self):
        create=dict(amount='500',note='new',request_id='1'*32,operation_id='1'*32)
        self.assertEqual(self.api('create',**create)['operation_status'],'confirmed')
        self.assertEqual(self.api('create',**create)['operation_status'],'confirmed')
        self.assertEqual(self.store.day_operation_count(CID,DAY,'ARS'),2)
        row=self.store.transaction_by_key(CID,f'web:{CID}:'+('1'*32))
        edit=dict(uid=row['uid'],revision=row['revision'],amount='0',note='😅 💡',operation_id='2'*32)
        self.assertEqual(self.api('edit',**edit)['operation_status'],'confirmed')
        self.assertEqual(self.api('edit',**edit)['operation_status'],'confirmed')
        edited=self.store.transaction_by_uid(CID,row['uid'])
        self.assertEqual(edited['amount_minor'],0);self.assertEqual(edited['note'],'😅 💡')
        self.assertEqual(edited['revision'],row['revision']+1)
        entries=[{'uid':edited['uid'],'revision':edited['revision']}]
        preview=self.api('delete_preview',entries=entries)
        delete=dict(entries=entries,expires=preview['expires'],ticket=preview['ticket'],operation_id='3'*32)
        self.assertEqual(self.api('delete',**delete)['operation_status'],'confirmed')
        self.assertEqual(self.api('delete',**delete)['operation_status'],'confirmed')
        self.assertEqual(self.store.day_operation_count(CID,DAY,'ARS'),1)
        for op in ('1'*32,'2'*32,'3'*32):self.assertEqual(self.receipt(op)['state'],'confirmed')
        shutil.rmtree(self.local)
        self.mega=self.cloud();result=restore_from_mega(self.mega);self.assertTrue(result['verified'])
        self.store=Storage(self.local);self.rules=ForwardStore(self.local,CID);self.app.STORE=self.store;self.app.MEGA=self.mega
        self.assertEqual(self.store.day_operation_count(CID,DAY,'ARS'),1)
        self.assertEqual(self.store.transaction_by_key(CID,'baseline')['amount_minor'],-100)
        for op in ('1'*32,'2'*32,'3'*32):
            self.assertEqual(self.receipt(op)['state'],'confirmed')
            self.assertEqual(self.api('finance_operation_status',operation_id=op)['operation_status'],'confirmed')
        self.assertEqual(self.api('create',**create)['operation_status'],'confirmed')
        self.assertEqual(self.store.day_operation_count(CID,DAY,'ARS'),1)
    def test_missing_or_prepared_never_marked_success(self):
        op='a'*32
        self.assertEqual(self.api('finance_operation_status',operation_id=op)['operation_status'],'not_found')
        payload=dict(amount='500',note='new',request_id=op,operation_id=op)
        with patch.object(self.app,'forwarding_confirm',return_value=False):
            self.assertEqual(self.api('create',**payload)['operation_status'],'pending')
        self.assertEqual(self.receipt(op)['state'],'prepared')
        self.assertEqual(self.api('finance_operation_status',operation_id=op)['operation_status'],'prepared')
        self.assertEqual(self.api('create',**payload)['operation_status'],'review')
        self.assertEqual(self.store.day_operation_count(CID,DAY,'ARS'),1)
    def test_validator_all_actions_and_reject_unknown_formats(self):
        key=f'web_operation:{CID}:'+('a'*32)
        base={'action':'create','created':1,'fingerprint':'a'*64,'state':'prepared'}
        for action in WEB_FINANCE_WRITES:
            record={**base,'action':action}
            self.rules.set_setting(CID,key,json.dumps(record))
            self.assertEqual(self.receipt('a'*32),record)
        for bad in ({**base,'extra':'x'},{**base,'state':'unknown'},{**base,'created':True},{**base,'action':'foo'},{**base,'fingerprint':'bad'},{**base,'action':'edit','create_request':'a'*32}):
            with self.assertRaises(ValueError):self.rules.set_setting(CID,key,json.dumps(bad))
        for badkey in ('web_operation:0:'+('a'*32),'web_operation:5:abc','web_operation:5:'+('A'*32),'web_operation:9007199254740992:'+('a'*32),'arbitrary'):
            with self.assertRaises(ValueError):self.rules.set_setting(CID,badkey,json.dumps(base))
        self.assertFalse(valid_web_operation(key,'x'*513))
