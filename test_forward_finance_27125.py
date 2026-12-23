import tempfile,time,unittest
from pathlib import Path
from unittest.mock import Mock
from finance_parser import Transaction
from finance_business import parse_financial_message
from storage import Storage
from forwarding_sql import ForwardStore,ForwardEngine
SRC,DST,MID=-10011,-10022,3413
DAY='2026-12-23'
KEY=f'fwd:{SRC}:{MID}:{DST}'
class IndependentFinance(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.fin=Storage(Path(self.tmp.name));self.rules=ForwardStore(Path(self.tmp.name),999)
        self.rules.remember(SRC,'Source','supergroup');self.rules.remember(DST,'Dest','supergroup')
        self.rules.set_route(SRC,DST,'finance',True)
        self.r=self.rules.get_route(SRC,DST);self.r['dest_chat']=DST
        self.tg=Mock();self.tg.call.side_effect=TimeoutError('unknown delivery')
        self.confirm=Mock(return_value=True)
        self.eng=ForwardEngine(self.rules,self.fin,self.tg,confirm=self.confirm)
        self.tx=Transaction(-2479700,'ARS','ост',False)
        self.msg={'chat':{'id':SRC},'message_id':MID}
    def test_parser(self):
        tx=parse_financial_message('0: ост 280.000+19.000+940=299.940+200.000=499.940-524.737=-24.797',allow_legacy=True)
        self.assertEqual(tx[0].amount_minor,0)
        self.eng.deliver(self.msg,self.r,tx,DAY)
        r=self.fin.transaction_by_key(DST,KEY);self.assertEqual(r['amount_minor'],0);self.assertIn('-24.797',r['note'])
    def test_timeout_finance_and_retry_no_duplicate(self):
        self.assertFalse(self.eng.deliver(self.msg,self.r,[self.tx],DAY))
        self.assertEqual(self.fin.transaction_by_key(DST,KEY)['amount_minor'],self.tx.amount_minor)
        self.assertEqual(self.fin.transaction_by_key(DST,KEY)['source_message_id'],0)
        self.assertEqual(self.rules.delivery(SRC,MID,DST)['finance_done'],1)
        self.assertEqual(self.rules.delivery(SRC,MID,DST)['status'],'failed')
        self.assertFalse(self.eng.deliver(self.msg,self.r,[self.tx],DAY));self.assertEqual(self.tg.call.call_count,1)
        self.tg.call.side_effect=None;self.tg.call.return_value={'message_id':501}
        self.assertEqual(self.eng.retry_errors(SRC,dst=DST),1)
        for _ in range(100):
            if self.fin.transaction_by_key(DST,KEY)['source_message_id']==501:break
            time.sleep(.02)
        self.assertEqual(self.fin.transaction_by_key(DST,KEY)['source_message_id'],501)
        self.assertEqual(len(self.fin.source_event_rows(DST,KEY)),1)
        self.assertEqual(self.tg.call.call_count,2)
    def test_queue_unconfirmed_never_sends(self):
        self.confirm.return_value=False
        with self.assertRaises(RuntimeError):self.eng.schedule(self.msg,[self.tx],DAY,routes=[self.r])
        self.tg.call.assert_not_called()
        self.assertEqual(self.rules.delivery(SRC,MID,DST)['status'],'queued')
    def test_finance_confirmation_retry_only(self):
        self.confirm.side_effect=lambda c,m:m!='finance'
        self.eng.deliver(self.msg,self.r,[self.tx],DAY)
        self.assertEqual(self.rules.delivery(SRC,MID,DST)['finance_done'],0)
        self.confirm.side_effect=None;self.confirm.return_value=True
        self.eng.recover_finance()
        self.assertEqual(self.rules.delivery(SRC,MID,DST)['finance_done'],1)
        self.assertEqual(self.tg.call.call_count,1)
    def test_historical_repair_no_telegram(self):
        self.rules.reserve_batch(SRC,MID,[self.r],'-12 ARS',DAY)
        self.rules.claim(SRC,MID,DST,True);self.rules.failed(SRC,MID,DST,'old')
        self.assertEqual(self.eng.recover_finance(),0)
        self.assertEqual(self.eng.repair_finance(SRC,DST),1)
        for _ in range(100):
            if self.rules.delivery(SRC,MID,DST)['finance_done']:break
            time.sleep(.02)
        self.assertIsNotNone(self.fin.transaction_by_key(DST,KEY));self.tg.call.assert_not_called()
    def test_edit_without_copy(self):
        self.eng.deliver(self.msg,self.r,[self.tx],DAY)
        self.tg.reset_mock()
        self.eng.propagate_finance_change(SRC,MID,[Transaction(-100,'ARS','edited',False)],DAY)
        self.assertEqual(self.fin.transaction_by_key(DST,KEY)['amount_minor'],-100)
        self.tg.call.assert_not_called()

class ColdRecovery(unittest.TestCase):
    def test_queue_and_failed_copy_recover_from_mega(self):
        import os,shutil
        from mega_backup import MegaSnapshots
        from mega_restore_v275 import restore_from_mega
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cloud=root/'remote';cloud.mkdir();local=root/'local'
            env={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_MINI_1':'bot1','MEGA_EMAIL':'unused','MEGA_PASSWORD':'unused','RCLONE_BIN':str(Path(__file__).with_name('fake_rclone_275.py'))}
            mega=MegaSnapshots(local,environ=env);mega._rclone_env=dict(os.environ,FAKE_MEGA_ROOT=str(cloud))
            fin=Storage(local);rules=ForwardStore(local,999)
            rules.remember(SRC,'Source','supergroup');rules.remember(DST,'Dest','supergroup')
            rules.set_route(SRC,DST,'finance',True);fin.add_transaction(DST,'base',DAY,Transaction(100,'ARS','base',False),1)
            mega.snapshot()
            def confirm(c,m):
                mega.flush_critical_once()
                return mega.wait_critical(c,m,timeout=.5)
            tg=Mock();tg.call.side_effect=TimeoutError('unknown')
            engine=ForwardEngine(rules,fin,tg,confirm=confirm)
            tx=Transaction(-2479700,'ARS','balance',False)
            rule=rules.get_route(SRC,DST);rule['dest_chat']=DST
            engine.deliver({'chat':{'id':SRC},'message_id':MID},rule,[tx],DAY)
            mega.flush_critical_once()
            shutil.rmtree(local)
            newer=MegaSnapshots(local,environ=env);newer._rclone_env=mega._rclone_env
            self.assertTrue(restore_from_mega(newer)['verified'])
            fresh=Storage(local);routes=ForwardStore(local,999)
            self.assertEqual(fresh.transaction_by_key(DST,KEY)['amount_minor'],tx.amount_minor)
            self.assertEqual(routes.delivery(SRC,MID,DST)['status'],'failed')
            self.assertEqual(routes.delivery(SRC,MID,DST)['finance_done'],1)

class RepairApi(unittest.TestCase):
    def test_signed_form_scoped_owner_only(self):
        import bot,mini_app
        from unittest.mock import patch
        from contextlib import ExitStack
        from test_google_live_2724 import CID
        with tempfile.TemporaryDirectory() as root,ExitStack() as stack:
            store=Storage(root)
            for k,v in [('STORE',store),('OWNER_ID',CID),('MEGA',Mock()),('RESTORE_BUSY',set()),('RESTORE_ACTIVE_JOBS',{})]:
                stack.enter_context(patch.object(bot,k,v))
            rules=bot.system_routes();rules.remember(CID,'owner','private')
            rules.catalog_seen(SRC,'source','supergroup');rules.catalog_seen(DST,'dest','supergroup')
            rules.set_route(SRC,DST,'finance',True)
            eng=Mock();eng.repair_finance.return_value=1
            stack.enter_context(patch.object(bot,'forwarding_module_guard',return_value=True))
            stack.enter_context(patch.object(bot,'forwarding_active_route',return_value=True))
            stack.enter_context(patch.object(bot,'chat_engine',return_value=eng))
            base={'chat':str(CID),'currency':'ARS','day':DAY}
            ticket=mini_app.data(bot,CID,{**base,'action':'form_begin','kind':'forward'})
            p={**base,'action':'forward_finance_repair','source':str(SRC),'target':str(DST),'form_ticket':ticket['form_ticket'],'form_expires':ticket['expires']}
            self.assertIn('1',mini_app.data(bot,CID,p)['notice'])
            eng.repair_finance.assert_called_once_with(SRC,DST)
            with self.assertRaises(PermissionError):mini_app.data(bot,CID+1,p)
