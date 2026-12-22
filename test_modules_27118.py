"""Capabilities are an authorization contract, not merely visibility."""
import io,json,unittest
from unittest.mock import patch,Mock
import bot,mini_app,google_menu,reminder_bridge
from finance_parser import Transaction
import test_directive_27117 as fixtures

class Modules(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.Directive('test_access_requires_real_private_and_directive')
        self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.api=self.f.api;self.a,self.b,self.g=self.f.a,self.f.b,self.f.g
    def test_first_choice_no_finance_no_payload(self):
        uid=910001;a=self.api
        self.assertTrue(a(uid,'bootstrap')['onboarding'])
        for action in ('day','month','create','reminder_list','google','menu_open'):
            with self.assertRaises(PermissionError):a(uid,action)
        a(uid,'onboarding_save',finance=False,reminder=True)
        self.f.s.add_transaction(uid,'history',bot.today(),Transaction(42,'ARS','private',False),1)
        d=a(uid,'bootstrap')['initial']
        self.assertTrue(d['permissions']['reminder'])
        self.assertFalse(d['permissions']['finance'])
        self.assertFalse(d['permissions']['google'])
        self.assertFalse(d['permissions']['forward'])
        self.assertFalse(d['permissions']['restore'])
        self.assertNotIn('rows',d);self.assertNotIn('summary',d);self.assertNotIn('currencies',d)
        for action in ('day','calendar_days','month','articles','reserve','create','google','google_report','export','restore_prepare','menu_open'):
            with self.subTest(action=action),self.assertRaises(PermissionError):a(uid,action)
        a(uid,'module_set',module='finance',enabled=True)
        self.assertEqual(a(uid,'bootstrap')['initial']['rows'][0]['note'],'private')
    def test_finance_only_and_no_module(self):
        uid=910002;self.api(uid,'bootstrap')
        self.api(uid,'onboarding_save',finance=True,reminder=False)
        p=self.api(uid,'bootstrap')['initial']['permissions']
        self.assertTrue(p['finance']);self.assertFalse(p['reminder'])
        with self.assertRaises(PermissionError):self.api(uid,'reminder_list')
        self.api(uid,'module_set',module='finance',enabled=False)
        p=self.api(uid,'scope_context')
        self.assertFalse(p['permissions']['finance']);self.assertFalse(p['permissions']['reminder']);self.assertNotIn('rows',p)
    def test_owner_policy_cannot_be_overridden_and_group_independent(self):
        a=self.api
        with self.assertRaises(PermissionError):a(self.b,'module_policy_set',module='finance',enabled=False)
        self.f.toggle()
        a(self.a,'module_policy_set',self.b,module='finance',enabled=False)
        self.assertFalse(a(self.b,'scope_context')['permissions']['finance'])
        self.assertFalse(google_menu.mode_enabled(bot,self.b,1))
        for action,kw in [('module_set',{'module':'finance','enabled':True}),('finance_mode',{'mode':'visible'}),('day',{}),('google_mode',{'mode':1,'enabled':True})]:
            with self.assertRaises(PermissionError):a(self.b,action,**kw)
        self.assertTrue(a(self.b,'scope_context',self.g)['permissions']['finance'])
        a(self.a,'module_policy_set',self.g,module='finance',enabled=False)
        self.assertFalse(a(self.b,'scope_context',self.g)['permissions']['finance'])
        a(self.a,'module_policy_set',self.b,module='finance',enabled=True)
        self.assertTrue(a(self.b,'scope_context')['permissions']['finance'])
        self.assertFalse(a(self.b,'scope_context',self.g)['permissions']['finance'])
    def test_reminder_remote_pause_and_delivery_gate(self):
        self.f.toggle()
        def reply(req,**kw):
            p=json.loads(req.data);self.assertEqual(p['chat'],self.b);self.assertEqual(p['action'],'reminder_module_pause')
            return io.BytesIO(b'{"ok":true,"paused":2}')
        with patch.object(reminder_bridge,'configured',return_value=True),patch.object(reminder_bridge,'URL','https://example.test'),patch('urllib.request.urlopen',side_effect=reply):
            r=self.api(self.a,'module_policy_set',self.b,module='reminder',enabled=False)
        self.assertEqual(r['scheduler'],{'confirmed':True,'paused':2})
        self.assertFalse(r['permissions']['reminder'])
        with self.assertRaises(PermissionError):self.api(self.b,'reminder_list')
        with self.assertRaises(PermissionError):self.api(self.b,'module_set',module='reminder',enabled=True)
        payload={'method':'send_message','params':{'chat_id':self.a,'text':'message','reply_markup':{'inline_keyboard':[[{'text':'done','callback_data':f'rd:{self.b}:id:d'}]]}}}
        with self.assertRaises(ValueError):reminder_bridge.effect(bot,payload)
        self.assertTrue(mini_app.reminder_enabled(bot,self.a))
    def test_telegram_does_not_book_denied_finance(self):
        self.f.toggle();self.api(self.a,'module_policy_set',self.b,module='finance',enabled=False)
        msg={'chat':{'id':self.b,'type':'private'},'from':{'id':self.b},'message_id':999,'text':'+100 ARS test'}
        bot._mini_telegram_input(msg)
        self.assertEqual(self.f.s.day_operation_count(self.b,bot.today(),'ARS'),0)
    def test_forward_policy_and_worker(self):
        self.f.toggle();r=bot.system_routes();r.set_route(self.a,self.b,'normal',True)
        self.assertTrue(bot.unified_routes(self.a))
        self.api(self.a,'module_policy_set',self.b,module='forward',enabled=False)
        self.assertEqual(bot.unified_routes(self.a),[])
        self.assertFalse(bot.forwarding_module_guard(self.a,self.b,False))
        form=self.api(self.a,'form_begin',kind='forward')
        with self.assertRaises(PermissionError):self.api(self.a,'forward_set',source=self.a,target=self.b,kind='normal',enabled=True,form_expires=form['expires'],form_ticket=form['form_ticket'])
    def test_policy_export_restore_denied(self):
        self.f.toggle()
        for key in ('export','restore'):
            self.api(self.a,'module_policy_set',self.b,module=key,enabled=False)
        with self.assertRaises(PermissionError):self.api(self.b,'export')
        self.assertFalse(mini_app.restore_access(bot,self.b,self.b))
    def test_onboarding_acl_not_bypassed(self):
        uid=910003;self.api(uid,'bootstrap');self.f.toggle()
        self.api(self.a,'module_policy_set',uid,module='finance',enabled=False)
        self.assertFalse(self.api(uid,'bootstrap')['onboarding_modules']['finance'])
        with self.assertRaises(PermissionError):self.api(uid,'onboarding_save',finance=True,reminder=True)
        self.api(uid,'onboarding_save',finance=False,reminder=True)
        self.assertFalse(self.api(uid,'scope_context')['permissions']['finance'])

if __name__=='__main__':unittest.main()
