import unittest
from unittest.mock import patch
import bot, fiksator_bridge as b
import test_fiksator_27124 as fixtures

class Settings(unittest.TestCase):
    setUp=fixtures.Integration.setUp
    update=fixtures.Integration.update
    def test_default_and_owner_directive(self):
        self.assertFalse(self.api(self.c,'settings')['permissions']['fiksator_bot_to_bot'])
        for cid in (self.c,self.a):self.api(cid,'module_set',module='fiksator',enabled=True)
        self.api(self.c,'module_set',self.g,module='fiksator',enabled=True)
        self.assertTrue(self.api(self.c,'settings')['permissions']['fiksator_bot_to_bot'])
        self.assertTrue(self.api(self.a,'settings')['permissions']['fiksator_bot_to_bot'])
        self.api(self.a,'fiksator_bot_to_bot_set',enabled=False)
        self.assertTrue(self.api(self.c,'settings')['permissions']['fiksator_bot_to_bot'])
        with self.assertRaises(PermissionError):self.api(self.a,'fiksator_bot_to_bot_set',self.g,enabled=False)
        with self.assertRaises(PermissionError):self.api(self.a,'finance_mode',self.g,mode='silent')
        self.assertTrue(self.api(self.a,'settings',self.g)['permissions']['directive_required'])
        self.f.toggle()
        self.api(self.a,'fiksator_bot_to_bot_set',self.g,enabled=False)
        self.api(self.a,'fiksator_bot_to_bot_set',self.c,enabled=False)
        self.assertFalse(self.api(self.c,'settings')['permissions']['fiksator_bot_to_bot'])
        self.assertFalse(self.api(self.c,'settings',self.g)['permissions']['fiksator_bot_to_bot'])
        self.api(self.c,'fiksator_bot_to_bot_set',enabled=True)
        self.f.api(self.a,'directive_lock_set',self.c,enabled=True)
        with self.assertRaises(PermissionError):self.api(self.c,'fiksator_bot_to_bot_set',enabled=False)
        self.api(self.a,'fiksator_bot_to_bot_set',self.c,enabled=False)
        self.assertFalse(self.api(self.c,'settings')['permissions']['fiksator_bot_to_bot'])
    def test_bot_input_switch_only_group_and_safe_default(self):
        self.api(self.c,'module_set',self.g,module='fiksator',enabled=True)
        self.api(self.c,'fiksator_bot_to_bot_set',self.g,enabled=False)
        human=self.update(self.g)
        u=self.update(self.g);u['message']['from']={'id':9999,'is_bot':True}
        with patch.object(b,'enqueue') as enqueue:
            b.capture(bot,u);enqueue.assert_not_called()
            b.capture(bot,human);enqueue.assert_called_once()
            self.api(self.c,'fiksator_bot_to_bot_set',self.g,enabled=True)
            enqueue.reset_mock();b.capture(bot,u);enqueue.assert_called_once()
