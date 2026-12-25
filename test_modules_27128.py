"""Module shutdown is enforced in durable settings and worker admission."""
import unittest
from unittest.mock import patch,Mock
from contextlib import closing
import bot,mini_app,google_auto as auto,google_menu as gm,google_selected as sel,google_technical as tech,fiksator_bridge as fix
from test_directive_27117 import Directive

class Shutdown(unittest.TestCase):
    def setUp(self):
        self.f=Directive('test_access_requires_real_private_and_directive')
        self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.api=self.f.api;self.a,self.b,self.c,self.g=self.f.a,self.f.b,self.f.c,self.f.g
    def test_google_modes_and_subscriptions_are_stopped(self):
        with patch.object(gm,'target',return_value='test_sid'):
            self.assertTrue(auto.native_enabled(bot,self.b,1))
            self.assertTrue(auto.native_enabled(bot,self.b,2))
            x=sel.set_enabled(bot,self.b,sel.spec(2,'thu','2026-12-17','2026-12-23',20),True)
            auto.set_mode(bot,self.b,2,False)
            self.assertFalse(auto.native_enabled(bot,self.b,2))
            self.assertTrue(auto.native_enabled(bot,self.b,1))
            with bot.tenant_rules(self.b).connection(self.b) as db:rows=sel._read(db)
            self.assertFalse(rows[0]['enabled']);self.assertEqual(rows[0]['id'],x['id']);self.assertNotEqual(rows[0]['revision'],x['revision'])
            auto.set_mode(bot,self.b,2,True)
            self.assertFalse(auto.native_enabled(bot,self.b,2))
            auto.set_native(bot,self.b,2,True)
            self.api(self.b,'module_set',module='google',enabled=False)
            self.assertFalse(mini_app.feature_enabled(bot,self.b,'google'))
            self.assertFalse(tech.enabled(bot,self.b));self.assertTrue(auto.native_enabled(bot,self.c,1))
            with self.assertRaises(PermissionError):auto.set_native(bot,self.b,1,True)
            self.api(self.b,'module_set',module='google',enabled=True)
            self.assertFalse(auto.native_enabled(bot,self.b,1));self.assertFalse(auto.native_enabled(bot,self.b,2))
            auto.set_native(bot,self.b,1,True)
            self.api(self.b,'module_set',module='finance',enabled=False)
            self.assertFalse(mini_app.feature_enabled(bot,self.b,'google'));self.assertTrue(mini_app.feature_enabled(bot,self.g,'finance'))
            self.api(self.b,'module_set',module='finance',enabled=True)
            self.assertFalse(auto.native_enabled(bot,self.b,1))
    def test_remote_pause_unconfirmed_cannot_reactivate(self):
        with patch.object(mini_app,'pause_reminders',return_value={'confirmed':False,'paused':0}):
            self.api(self.b,'module_set',module='reminder',enabled=False)
            self.assertFalse(mini_app.reminder_enabled(bot,self.b))
            with self.assertRaises(RuntimeError):self.api(self.b,'module_set',module='reminder',enabled=True)
        with patch.object(mini_app,'pause_reminders',return_value={'confirmed':True,'paused':2}):
            self.api(self.b,'module_set',module='reminder',enabled=True)
        self.assertTrue(mini_app.reminder_enabled(bot,self.b))
        self.assertTrue(mini_app.reminder_enabled(bot,self.c))
    def test_fiksator_remembers_deliberate_bot_input(self):
        with patch.object(fix,'configured',return_value=True):
            self.assertFalse(self.api(self.b,'settings')['permissions']['fiksator_bot_to_bot'])
            self.api(self.b,'module_set',module='fiksator',enabled=True)
            self.assertTrue(self.api(self.b,'settings')['permissions']['fiksator_bot_to_bot'])
            self.api(self.b,'module_set',module='fiksator',enabled=False)
            with self.assertRaises(PermissionError):self.api(self.b,'fiksator_bot_to_bot_set',enabled=True)
            self.api(self.b,'module_set',module='fiksator',enabled=True)
            self.assertTrue(self.api(self.b,'settings')['permissions']['fiksator_bot_to_bot'])
            self.api(self.b,'fiksator_bot_to_bot_set',enabled=False)
            self.api(self.b,'module_set',module='fiksator',enabled=False)
            self.api(self.b,'module_set',module='fiksator',enabled=True)
            self.assertFalse(self.api(self.b,'settings')['permissions']['fiksator_bot_to_bot'])
            self.api(self.b,'fiksator_bot_to_bot_set',enabled=True)
            self.assertTrue(self.api(self.b,'settings')['permissions']['fiksator_bot_to_bot'])
    def test_forward_pending_durable_and_pair_specific(self):
        self.f.toggle()
        r=bot.system_routes()
        r.set_route(self.a,self.b,'normal',True);r.set_route(self.a,self.c,'normal',True)
        r.reserve_batch(self.a,71,[{'dest_chat':self.b,'finance_enabled':False},{'dest_chat':self.c,'finance_enabled':False}])
        self.api(self.a,'module_policy_set',self.b,module='forward',enabled=False)
        self.assertEqual(r.paused_count(self.a,self.b),1);self.assertEqual(r.paused_count(self.a,self.c),0)
        self.assertEqual([x['dest_chat'] for x in r.queued(self.a)],[self.c])
        self.assertFalse(r.claim(self.a,71,self.b,False)['fresh'])
        self.api(self.a,'module_policy_set',self.b,module='forward',enabled=True)
        self.assertEqual(r.paused_count(self.a,self.b),1)
        with patch.object(bot,'chat_engine',return_value=Mock()),patch.object(mini_app.threading,'Thread'):
            result=self.api(self.a,'forward_resume_pending',source=self.a,target=self.b)
        self.assertIn('1',result['notice']);self.assertEqual(r.paused_count(self.a,self.b),0)
        self.assertEqual({x['dest_chat'] for x in r.queued(self.a)},{self.b,self.c})
    def test_lock_and_directive_remain_enforced(self):
        self.f.toggle();self.api(self.a,'directive_lock_set',self.b,enabled=True)
        with self.assertRaises(PermissionError):self.api(self.b,'module_set',module='google',enabled=False)
        self.api(self.a,'module_set',self.b,module='google',enabled=False)
        self.assertFalse(mini_app.feature_enabled(bot,self.b,'google'))
        self.assertTrue(mini_app.feature_enabled(bot,self.c,'google'))
if __name__=='__main__':unittest.main()
