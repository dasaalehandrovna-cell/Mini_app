"""Bot-to-bot input is passive data, gated by existing group opt-in."""
import unittest
from unittest.mock import patch
import test_fiksator_27124 as fixtures
import bot, fiksator_bridge as bridge

class BotCapture(unittest.TestCase):
    setUp=fixtures.Integration.setUp
    update=fixtures.Integration.update
    def bot_update(self,cid=None,text='https://maps.app.goo.gl/bot',mid=1,uid=9999):
        u=self.update(cid or self.g,text,mid)
        u['message']['from']={'id':uid,'is_bot':True,'first_name':'Helper','username':'helper_bot'}
        return u
    def test_enabled_group_receives_bot_with_attribution_and_edits(self):
        self.api(self.c,'module_set',self.g,module='fiksator',enabled=True)
        u=self.bot_update()
        with patch.object(bridge,'enqueue') as enqueue,patch.object(bot,'safe_call') as reply:
            self.assertFalse(bridge.capture(bot,u))
            body=enqueue.call_args.args[1]
            self.assertEqual(body['chat'],self.g)
            self.assertIn('@helper_bot',body['record']['sender'])
            self.assertIn('maps',body['record']['categories'])
            m=u.pop('message');m['edit_date']=m['date']+60;m['text']='https://example.org'
            u['edited_message']=m;u['update_id']=2
            bridge.capture(bot,u)
            self.assertEqual(enqueue.call_args.args[1]['record']['message_id'],1)
            self.assertEqual(enqueue.call_args.args[1]['record']['categories'],{'sites':['https://example.org']})
            reply.assert_not_called()
    def test_enabled_category_only_disabled_and_private(self):
        with patch.object(bridge,'enqueue') as enqueue:
            bridge.capture(bot,self.bot_update());enqueue.assert_not_called()
            self.api(self.c,'module_set',self.g,module='fiksator',enabled=True)
            self.api(self.c,'fiksator_categories',self.g,categories=['phones'])
            bridge.capture(bot,self.bot_update());enqueue.assert_not_called()
            bridge.capture(bot,self.bot_update(text='Телефон: +54 9 11 1234-5678'))
            self.assertEqual(enqueue.call_args.args[1]['record']['categories'],{'phones':['+54 9 11 1234-5678']})
            enqueue.reset_mock()
            self.api(self.c,'module_set',module='fiksator',enabled=True)
            bridge.capture(bot,self.bot_update(self.c,uid=self.c));enqueue.assert_not_called()
    def test_own_bot_protected_and_bot_manual_command(self):
        self.api(self.c,'module_set',self.g,module='fiksator',enabled=True)
        with patch.object(bot,'BOT_TOKEN','7654321:test'),patch.object(bridge,'enqueue') as enqueue,patch.object(bot,'safe_call') as reply:
            bridge.capture(bot,self.bot_update(uid=7654321));enqueue.assert_not_called()
            u=self.bot_update();u['message']['has_protected_content']=True
            bridge.capture(bot,u);enqueue.assert_not_called()
            u=self.bot_update(text='/fix_save');u['message']['reply_to_message']=self.update(self.g)['message']
            bridge.capture(bot,u);enqueue.assert_not_called();reply.assert_not_called()
    def test_webhook_retains_megagate(self):
        self.api(self.c,'module_set',self.g,module='fiksator',enabled=True)
        with patch.object(bridge,'enqueue',side_effect=OSError('MEGA unavailable')),patch.object(bot,'_mini_telegram_input') as normal:
            with self.assertRaises(OSError):bot._handle_update(self.bot_update())
            normal.assert_not_called()

class TelegramSetting(unittest.TestCase):
    def test_opt_in_setting_no_privacy_mutation_and_nonblocking_failure(self):
        with patch.object(bridge,'configured',return_value=True),patch.object(bot.TG,'call',return_value=True) as call:
            self.assertTrue(bridge.enable_bot_sources(bot))
            call.assert_called_once_with('setMySettings',{'can_communicate_with_bots':True},timeout=8)
            call.side_effect=RuntimeError('old api')
            self.assertFalse(bridge.enable_bot_sources(bot))
        with patch.object(bridge,'configured',return_value=False),patch.object(bot.TG,'call') as call:
            self.assertFalse(bridge.enable_bot_sources(bot));call.assert_not_called()
