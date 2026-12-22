"""Protect a live bot from empty startup; Telegram owns the unconfirmed queue."""
import asyncio, io, json, tempfile, threading, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import ExitStack
import bot, mini_recovery, mini_app, reminder_bridge
from mega_backup import MegaSnapshots
from storage import Storage
from finance_parser import Transaction
from forwarding_sql import ForwardStore

class Stage(unittest.TestCase):
    def test_slow_valid_stage_is_adopted_not_discarded(self):
        with tempfile.TemporaryDirectory() as root:
            m=mini_recovery.new_mega(Path(root)/'data',{'MEGA_ENABLED':'1'})
            def slow(worker):
                time.sleep(.08)
                Storage(worker.data_dir).add_transaction(123,'before','2026-12-21',Transaction(900,'ARS','original',False),1)
                return {'fresh':False,'count':1}
            with patch.object(MegaSnapshots,'_setup',return_value=True),patch.object(MegaSnapshots,'start',return_value=True),patch.object(mini_recovery,'restore_from_mega',side_effect=slow) as restore:
                result=mini_recovery.recover(m,timeout=.01,wait_for_completion=True)
            self.assertEqual(result['state'],'ready')
            self.assertEqual(restore.call_count,1)
            self.assertEqual(Storage(m.data_dir).transaction_by_key(123,'before')['amount_minor'],900)
    def test_failed_worker_removes_stage_before_retry(self):
        with tempfile.TemporaryDirectory() as root:
            m=mini_recovery.new_mega(Path(root)/'data',{'MEGA_ENABLED':'1'})
            with patch.object(MegaSnapshots,'_setup',return_value=True),patch.object(MegaSnapshots,'start') as start,patch.object(mini_recovery,'restore_from_mega',side_effect=OSError('offline')):
                result=mini_recovery.recover(m,wait_for_completion=True)
            self.assertEqual(result['state'],'degraded')
            self.assertEqual(list(Path(root).glob('mini_app_seed_*')),[])
            self.assertFalse(mini_recovery.local_files(m.data_dir))
            start.assert_not_called()
    def test_worker_init_error_is_reported_without_waiting_forever(self):
        with tempfile.TemporaryDirectory() as root:
            m=mini_recovery.new_mega(Path(root)/'data',{'MEGA_ENABLED':'1'})
            with patch.object(mini_recovery,'new_mega',side_effect=ValueError()):
                self.assertEqual(mini_recovery.recover(m,wait_for_completion=True)['state'],'degraded')

class Bootstrap(unittest.TestCase):
    def run_boot(self,results,enabled=True):
        ready=threading.Event();status={}
        mega=SimpleNamespace(enabled=enabled,setup_problem='',_worker=None,critical_worker=None,_archive_worker=None)
        google=Mock();tech=Mock();peer=Mock();engine=Mock()
        remaining=iter(results)
        def recover(m,**kwargs):
            self.assertFalse(ready.is_set());google.assert_not_called()
            self.assertTrue(kwargs['wait_for_completion'])
            return next(remaining)
        def pause(seconds):
            self.assertEqual(status['state'],'retrying')
            self.assertFalse(ready.is_set())
            self.assertGreater(seconds,0)
        with ExitStack() as stack:
            for k,v in [('MEGA',mega),('BOOT_READY',ready),('BOOT_RECOVERY_STATUS',status),('PEER',peer),('FWD_ENGINE',engine)]:
                stack.enter_context(patch.object(bot,k,v))
            stack.enter_context(patch.object(bot,'legacy_rules',return_value=Mock()))
            stack.enter_context(patch.object(bot.mini_recovery,'recover',side_effect=recover))
            stack.enter_context(patch.object(bot.time,'sleep',side_effect=pause))
            stack.enter_context(patch.object(bot.google_auto,'start',google))
            stack.enter_context(patch.object(bot.google_technical,'start',tech))
            stack.enter_context(patch.object(bot.threading,'Thread',return_value=Mock()))
            bot._recovery_bootstrap()
        return ready,status,google,peer
    def test_multiple_failed_attempts_do_not_open_empty_database(self):
        ready,status,google,peer=self.run_boot([{'state':'degraded','reason':'MEGA_BOOT_TIMEOUT'},{'state':'degraded','reason':'MEGA_RESTORE_NETWORK'},{'state':'ready','restored':36}])
        self.assertTrue(ready.is_set());self.assertEqual(status['state'],'ready');self.assertEqual(status['attempt'],3)
        google.assert_called_once();peer.start.assert_called_once()
    def test_disabled_mega_blocks_business(self):
        ready,status,google,peer=self.run_boot([{'state':'local_only','reason':'MEGA_DISABLED'}],enabled=False)
        self.assertFalse(ready.is_set());self.assertEqual(status['state'],'blocked')
        google.assert_not_called();peer.start.assert_not_called()
    def test_false_ready_notification_is_prevented(self):
        ready=threading.Event();ready.set()
        with patch.object(bot,'BOOT_READY',ready),patch.object(bot,'BOOT_RECOVERY_STATUS',{'state':'degraded'}),patch.object(bot,'_OWNER_READY_SENT',False),patch.object(bot,'OWNER_ID',123),patch.object(bot,'BOT_TOKEN','fake'),patch.object(bot,'TG',Mock()) as tg:
            self.assertFalse(bot.notify_owner_ready_once());tg.call.assert_not_called()

class Handler:
    def __init__(self,update,reminder=False):
        body=json.dumps(update).encode()
        self.path='/v1/telegram' if reminder else '/webhook';self.headers={'Content-Length':str(len(body)),'X-Telegram-Bot-Api-Secret-Token':'secret','Authorization':'Bearer peer','X-Module':'reminders'}
        self.rfile=io.BytesIO(body);self.wfile=io.BytesIO();self.status=None;self.response_headers={}
    def send_response(self,status):self.status=status
    def send_header(self,k,v):self.response_headers[k]=v
    def end_headers(self):pass
    def send_error(self,status):self.status=status

class Deferred(unittest.TestCase):
    def test_telegram_redelivery_keeps_timestamp_and_no_duplicate_finance_or_route(self):
        with tempfile.TemporaryDirectory() as root:
            storage=Storage(root);rules=ForwardStore(root,123);ready=threading.Event()
            cid=123;mid=44;dst=456;update={'update_id':1000,'message':{'chat':{'id':cid,'type':'private'},'from':{'id':cid},'message_id':mid,'date':1766275200,'text':'100 ARS'}}
            received=[]
            def business(value):
                received.append(value)
                m=value['message'];day=bot.finance_day(m)
                storage.add_transactions(cid,f'tg:{cid}:{mid}',day,[Transaction(10000,'ARS','',False)],mid)
                rules.reserve_batch(cid,mid,[{'dest_chat':dst,'finance_enabled':True}],'100 ARS',day)
            with patch.object(bot,'BOOT_READY',ready),patch.object(bot,'WEBHOOK_SECRET','secret'),patch.object(bot,'_boot_diagnostic',return_value=False),patch.object(bot,'handle_update',side_effect=business):
                for _ in range(2):
                    h=Handler(update);bot.Handler.do_POST(h);self.assertEqual(h.status,503);self.assertEqual(h.response_headers['Retry-After'],'10')
                self.assertEqual(received,[])
                self.assertEqual(list(Path(root).glob('chat_*')),[])
                ready.set()
                for _ in range(2):
                    h=Handler(update);bot.Handler.do_POST(h);self.assertEqual(h.status,200)
            self.assertEqual(received,[update,update])
            rows=storage.message_transactions(cid,f'tg:{cid}:{mid}');self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['day_key'],bot.finance_day(update['message']))
            self.assertEqual(len(rules.queued(cid)),1)
    def test_reminder_peer_cannot_initialize_business_db_during_restore(self):
        h=Handler({'method':'send_message','params':{'chat_id':123,'text':'test'}},reminder=True)
        with patch.object(reminder_bridge,'KEY','peer'),patch.object(reminder_bridge,'effect') as effect:
            reminder_bridge.serve(h,SimpleNamespace(BOOT_READY=threading.Event()))
        self.assertEqual(h.status,503);effect.assert_not_called()
    def test_webhook_registration_does_not_drop_backlog(self):
        ready=threading.Event();ready.set();registered=threading.Event();tg=Mock()
        with patch.object(bot,'BOOT_READY',ready),patch.object(bot,'WEBHOOK_REGISTERED',registered),patch.object(bot,'BOT_TOKEN','fake'),patch.object(bot,'PUBLIC_URL','https://example.invalid'),patch.object(bot,'WEBHOOK_SECRET','secret'),patch.object(bot,'TG',tg),patch.object(bot,'notify_owner_ready_once'),patch.object(bot.threading,'Thread',return_value=Mock()):
            bot.register_webhook()
        self.assertEqual(tg.call.call_args_list[0].args[0],'setWebhook')
        self.assertIs(tg.call.call_args_list[0].args[1]['drop_pending_updates'],False)

class MiniUI(unittest.IsolatedAsyncioTestCase):
    async def test_recovery_response_not_empty_bootstrap(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient,TestServer
        fake=SimpleNamespace(BOOT_READY=threading.Event(),BOOT_RECOVERY_STATUS={'state':'restoring','attempt':2},PUBLIC_URL='https://example.com')
        app=web.Application()
        async def handler(req):return await mini_app.dispatch(fake,req)
        app.router.add_post('/mini/api',handler)
        async with TestClient(TestServer(app)) as c:
            r=await c.post('/mini/api',json={'action':'bootstrap'})
            self.assertEqual(r.status,503);self.assertEqual(r.headers['Retry-After'],'10')
            j=await r.json();self.assertEqual(j['code'],'recovery_pending');self.assertEqual(j['attempt'],2);self.assertNotIn('chats',j)

if __name__=='__main__':unittest.main()
