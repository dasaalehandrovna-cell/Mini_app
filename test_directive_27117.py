"""Cross-cabinet rights, first entry, bootstrap and no fabricated accounts."""
import io,json,tempfile,unittest,zipfile
from contextlib import ExitStack
from unittest.mock import Mock,patch
from pathlib import Path
import bot,mini_app,reminder_bridge as rb,google_menu as gm
from storage import Storage
from finance_parser import Transaction

class Directive(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        root=self.stack.enter_context(tempfile.TemporaryDirectory())
        self.s=Storage(root);self.a=890001;self.b=890002;self.c=890003;self.g=-100890004;self.fake=890005
        for k,v in [('STORE',self.s),('OWNER_ID',self.a),('MEGA',Mock(enabled=False)),('RESTORE_BUSY',set()),('RESTORE_ACTIVE_JOBS',{}),('TG',Mock())]:
            self.stack.enter_context(patch.object(bot,k,v))
        self.r=bot.system_routes()
        for cid,label in [(self.a,'Owner'),(self.b,'User B'),(self.c,'User C')]:
            bot.tenant_rules(cid).remember(cid,label,'private')
            self.r.catalog_seen(cid,label,'private')
        self.r.catalog_seen(self.fake,'Recipient only','private')
        self.r.catalog_seen(self.g,'Group','supergroup')
        bot.tenant_directory().claim(self.g,self.b,bot.tenant_rules(self.b))
        bot.tenant_rules(self.b).remember(self.g,'Group','supergroup')
    def api(self,actor,action,chat=None,**kw):
        return mini_app.data(bot,actor,{'action':action,'chat':actor if chat is None else chat,**kw})
    def toggle(self,v=True):
        return self.api(self.a,'directive_set',enabled=v)
    def test_access_requires_real_private_and_directive(self):
        self.assertNotIn(str(self.b),[x['id'] for x in self.api(self.a,'chats')['chats']])
        with self.assertRaises(PermissionError):self.api(self.a,'settings',self.b)
        with self.assertRaises(PermissionError):self.api(self.b,'directive_set',enabled=True)
        self.toggle()
        ids={x['id'] for x in self.api(self.a,'chats')['chats']}
        self.assertTrue({str(self.b),str(self.c),str(self.g)}<=ids)
        self.assertNotIn(str(self.fake),ids)
        with self.assertRaises(PermissionError):self.api(self.a,'settings',self.fake)
        self.assertFalse((Path(self.s.root)/f'chat_{self.fake}').exists())
        with self.assertRaises(PermissionError):self.api(self.b,'settings',self.c)
        self.toggle(False)
        with self.assertRaises(PermissionError):self.api(self.a,'settings',self.b)
    def test_finance_and_appearance_are_target_specific(self):
        self.toggle()
        self.s.add_transaction(self.b,'one',bot.today(),Transaction(10300,'ARS','B',False),1)
        self.s.add_transaction(self.c,'two',bot.today(),Transaction(4200,'ARS','C',False),2)
        data=self.api(self.a,'day',self.b)
        self.assertEqual([x['note'] for x in data['rows']],['B'])
        self.api(self.a,'finance_mode',self.b,mode='silent')
        self.assertEqual(bot.effective_finance_mode(self.b),'silent')
        self.assertEqual(bot.effective_finance_mode(self.c),'visible')
        self.api(self.a,'mini_view_set',self.b,key='button_size',value='large')
        self.assertEqual(mini_app.view_settings(bot,self.b,self.b)['button_size'],'large')
        self.assertEqual(mini_app.view_settings(bot,self.a,self.a)['button_size'],'normal')
        self.api(self.a,'mini_view_set',self.g,key='button_shape',value='oval')
        self.assertEqual(mini_app.view_settings(bot,self.b,self.g)['button_shape'],'oval')
        self.assertEqual(self.api(self.a,'settings',self.b)['private'],True)
        # Directives do not become an authenticated Telegram session of that user.
        for action in ('menu_open','open_module','forward_owner_set','owner_scope_set'):
            with self.assertRaises(PermissionError):self.api(self.a,action,self.b)
    def test_first_entry_works_once_existing_settings_unchanged(self):
        uid=890010
        self.assertFalse(self.api(self.b,'chats')['onboarding'])
        first=self.api(uid,'bootstrap')
        self.assertTrue(first['onboarding']);self.assertNotIn('initial',first)
        self.assertTrue(self.api(uid,'chats')['onboarding'])
        self.api(uid,'onboarding_save',finance=False,reminder=True)
        self.assertEqual(bot.effective_finance_mode(uid),'off')
        self.assertTrue(mini_app.reminder_enabled(bot,uid))
        self.assertFalse(self.api(uid,'chats')['onboarding'])
        with self.assertRaises(ValueError):self.api(uid,'onboarding_save',finance=True,reminder=False)
        self.assertEqual(bot.effective_finance_mode(uid),'off')
        self.assertEqual(bot.effective_finance_mode(self.b),'visible')
        self.toggle()
        self.assertIn(str(uid),[x['id'] for x in self.api(self.a,'chats')['chats']])
    def test_bootstrap_one_call_with_day_and_timers(self):
        self.s.add_transaction(self.a,'one',bot.today(),Transaction(42,'ARS','a',False),1)
        self.s.set_timer(self.a,'bulk',120)
        with patch.object(bot.TG,'call',side_effect=AssertionError('no network')):
            d=self.api(self.a,'bootstrap')
        self.assertEqual(d['initial']['rows'][0]['note'],'a')
        self.assertEqual(d['initial']['timers']['bulk'],120)
        self.assertEqual(d['initial']['chat'],str(self.a))
    def test_google_and_reminder_selected_scope(self):
        self.toggle()
        self.api(self.a,'google_mode',self.b,mode=1,enabled=False)
        self.assertFalse(gm.mode_enabled(bot,self.b,1));self.assertTrue(gm.mode_enabled(bot,self.c,1))
        self.api(self.a,'google_auto_native',self.b,lane=2,enabled=False)
        self.assertFalse(gm.auto.native_enabled(bot,self.b,2));self.assertTrue(gm.auto.native_enabled(bot,self.c,2))
        self.api(self.a,'reminder_module_set',self.b,enabled=False)
        self.assertFalse(mini_app.reminder_enabled(bot,self.b));self.assertTrue(mini_app.reminder_enabled(bot,self.c))
        def response(req,**kw):
            body=json.loads(req.data)
            self.assertEqual((body['chat'],body['user']),(self.b,self.b))
            if body['action']=='reminder_module_pause':return io.BytesIO(b'{"ok":true,"paused":0}')
            self.assertIn(self.b,body['targets_allowed'])
            return io.BytesIO(b'{"ok":true,"rows":[]}')
        with patch.object(rb,'configured',return_value=True),patch.object(rb,'URL','https://example.test'),patch('urllib.request.urlopen',side_effect=response):
            # 2.7.118: disabled sections cannot be read, even by stale requests.
            with self.assertRaises(PermissionError):self.api(self.a,'reminder_list',self.b)
            with self.assertRaises(PermissionError):mini_app.reminder_api(bot,self.a,self.b,{'action':'reminder_save'})
            self.api(self.a,'reminder_module_set',self.b,enabled=True)
            self.assertTrue(self.api(self.a,'reminder_list',self.b)['module_enabled'])
        self.assertIn(self.b,{x['id'] for x in rb.target_scope(bot,self.a,self.a)})
        self.assertNotIn(self.c,{x['id'] for x in rb.target_scope(bot,self.b,self.b)})
    def test_blocked_private_removed_no_data_destroyed(self):
        self.toggle()
        self.s.add_transaction(self.b,'one',bot.today(),Transaction(42,'ARS','b',False),1)
        bot.handle_bot_membership({'chat':{'type':'private','id':self.b},'from':{'id':self.b},'new_chat_member':{'status':'kicked'}})
        self.assertNotIn(str(self.b),[x['id'] for x in self.api(self.a,'chats')['chats']])
        self.assertFalse(bot.system_routes().registered(self.b))
        with self.assertRaises(PermissionError):self.api(self.a,'day',self.b)
        self.assertEqual(self.s.day_operation_count(self.b,bot.today(),'ARS'),1)
        bot.remember_for_system_owner(self.b,{'type':'private'},{'first_name':'B'})
        self.assertIn(str(self.b),[x['id'] for x in self.api(self.a,'chats')['chats']])
    def test_first_telegram_start_creates_pending(self):
        uid=890012
        with patch.object(bot,'PUBLIC_URL','https://example.test'):
            bot._mini_telegram_input({'chat':{'id':uid,'type':'private'},'from':{'id':uid,'first_name':'New'},'message_id':1,'text':'/start'})
        self.assertTrue(mini_app.onboarding_pending(bot,uid))
        self.assertTrue(self.api(uid,'chats')['onboarding'])
        self.assertTrue(any('Добро пожаловать' in str(call) for call in bot.TG.call.call_args_list))
    def test_signed_http_authorization_bootstrap_and_revoke(self):
        import asyncio
        from threading import Event
        from aiohttp import web
        from aiohttp.test_utils import TestClient,TestServer
        from test_mini_app_2771 import sign,TOKEN
        ready=Event();ready.set()
        async def run():
            app=web.Application()
            async def handler(req):return await mini_app.dispatch(bot,req)
            app.router.add_route('*','/mini{tail:.*}',handler)
            async with TestClient(TestServer(app)) as client:
                async def call(uid,p):
                    resp=await client.post('/mini/api',json=p,headers={'Authorization':'tma '+sign(uid,token=TOKEN)})
                    return resp.status,await resp.json()
                self.assertEqual((await call(self.b,{'action':'directive_set','enabled':True}))[0],403)
                self.assertEqual((await call(self.a,{'action':'settings','chat':self.b}))[0],403)
                self.assertEqual((await call(self.a,{'action':'directive_set','enabled':True}))[0],200)
                status,d=await call(self.a,{'action':'bootstrap'})
                self.assertEqual(status,200);self.assertIn('initial',d);self.assertIn(str(self.b),[x['id'] for x in d['chats']])
                status,d=await call(self.a,{'action':'settings','chat':self.b});self.assertEqual(status,200);self.assertEqual(d['target_id'],str(self.b))
                self.assertEqual((await call(self.a,{'action':'directive_set','enabled':False}))[0],200)
                self.assertEqual((await call(self.a,{'action':'settings','chat':self.b}))[0],403)
        with patch.object(bot,'BOOT_READY',ready),patch.object(bot,'BOT_TOKEN',TOKEN),patch.object(bot,'PUBLIC_URL','https://example.test'):
            asyncio.run(run())
    def test_selected_export_only_delivered_to_actor(self):
        self.toggle()
        for cid in (self.a,self.b,self.c):self.s.add_transaction(cid,'one',bot.today(),Transaction(42,'ARS','a',False),1)
        def capture(cid,name,path,**kw):
            self.assertEqual(cid,self.a)
            with zipfile.ZipFile(path) as z:self.assertEqual(json.loads(z.read('manifest.json'))['chat_ids'],[self.b])
        bot.TG.send_document_from_path.side_effect=capture
        with patch.object(rb,'configured',return_value=False):
            self.api(self.a,'export',self.b)
        self.assertTrue(bot.TG.send_document_from_path.called)
if __name__=='__main__':unittest.main()
