"""Regression checks for the absolute Mini App session and chat labels."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import json
import mini_app
from test_mini_app_2771 import sign,TOKEN,UID

class Session(unittest.TestCase):
    stamp=1700000000
    def setUp(self):
        self.raw=sign(stamp=self.stamp,start_param='group_a')
        self.uid,self.start,self.ticket=mini_app.authenticate_mini_session(self.raw,TOKEN,now=self.stamp)
    def test_verified_start_and_exact_expiry(self):
        self.assertEqual((self.uid,self.start),(UID,'group_a'))
        self.assertEqual(int(self.ticket.split('.')[0]),self.stamp+43200)
        self.assertEqual(mini_app.authenticate_mini_session(self.raw,TOKEN,self.ticket,now=self.stamp+43199),(UID,'group_a',self.ticket))
    def test_raw_still_expires_at_one_hour(self):
        for method in (lambda:mini_app.authenticate(self.raw,TOKEN,now=self.stamp+3601),
                       lambda:mini_app.authenticate_mini_session(self.raw,TOKEN,now=self.stamp+3601)):
            with self.assertRaises(mini_app.TelegramAuthError) as error:method()
            self.assertEqual(error.exception.code,'telegram_expired')
    def test_absolute_expiry_no_sliding(self):
        with self.assertRaises(mini_app.TelegramAuthError):
            mini_app.authenticate_mini_session(self.raw,TOKEN,self.ticket,now=self.stamp+43201)
    def test_cross_user_cross_launch_tampering(self):
        for raw,ticket,token in ((sign(uid=UID+1,stamp=self.stamp),self.ticket,TOKEN),
                                 (sign(stamp=self.stamp,start_param='group_b'),self.ticket,TOKEN),
                                 (self.raw,self.ticket[:-1]+('0' if self.ticket[-1]!='0' else '1'),TOKEN),
                                 (self.raw,self.ticket,'other-token')):
            with self.assertRaises(mini_app.TelegramAuthError):
                mini_app.authenticate_mini_session(raw,token,ticket,now=self.stamp+3601)
    def test_no_future_data(self):
        with self.assertRaises(mini_app.TelegramAuthError) as error:
            mini_app.authenticate_mini_session(self.raw,TOKEN,self.ticket,now=self.stamp-31)
        self.assertEqual(error.exception.code,'telegram_invalid')
    def test_new_launch_can_replace_old_ticket(self):
        raw=sign(stamp=self.stamp+7200)
        _,_,ticket=mini_app.authenticate_mini_session(raw,TOKEN,self.ticket,now=self.stamp+7200)
        self.assertNotEqual(ticket,self.ticket)

class Names(unittest.TestCase):
    def test_catalog_and_fallback(self):
        catalogue=SimpleNamespace(catalog_cache={-12:('Рабочая группа','group','seen')})
        b=SimpleNamespace(system_routes=lambda:catalogue)
        self.assertEqual(mini_app.display_chat_title(b,-12,'Группа -12'),'Рабочая группа')
        self.assertEqual(mini_app.display_chat_title(b,-12,'Моё имя'),'Моё имя')
        self.assertEqual(mini_app.display_chat_title(b,-13,'Чат -13 (архив)'),'Группа · -13')
    def test_reminder_names_only_for_allowed_targets(self):
        result={'ok':True,'targets_allowed':['-12','1234'],'rows':[]}
        import io,reminder_bridge
        b=SimpleNamespace(system_routes=lambda:SimpleNamespace(catalog_cache={-12:('Проект','group','seen')}))
        with patch.object(reminder_bridge,'configured',return_value=True),patch.object(reminder_bridge,'target_scope',return_value=[{'id':-12,'title':'-12'},{'id':1234,'title':'Иван'},{'id':5678,'title':'Не разрешён'}]),patch.object(mini_app,'scope_id',return_value=1234),patch.object(mini_app,'delegated_private',return_value=False),patch.object(mini_app,'reminder_enabled',return_value=True),patch.object(reminder_bridge,'URL','https://example.invalid'),patch('urllib.request.urlopen',return_value=io.BytesIO(json.dumps(result).encode())):
            data=mini_app.reminder_api(b,1234,1234,{'action':'reminder_list'})
        self.assertEqual(data['target_chats'],[{'id':'-12','title':'Проект'},{'id':'1234','title':'Иван'}])

class HTTP(unittest.IsolatedAsyncioTestCase):
    async def test_session_header_and_permission_recheck(self):
        import threading,logging
        from aiohttp import web
        from aiohttp.test_utils import TestClient,TestServer
        ready=threading.Event();ready.set()
        bot=SimpleNamespace(BOOT_READY=ready,BOT_TOKEN=TOKEN,PUBLIC_URL='https://example.com',LOG=logging.getLogger('session-test'))
        stamp=1700000000
        raw=sign(stamp=stamp)
        app=web.Application()
        async def handler(request):return await mini_app.dispatch(bot,request)
        app.router.add_post('/mini/api',handler)
        def data(_bot,uid,payload,start):
            if payload.get('chat')!=uid:raise PermissionError('Недоступно')
            return {'uid':uid,'start':start}
        async with TestClient(TestServer(app)) as client:
            with patch.object(mini_app,'data',side_effect=data),patch.object(mini_app.time,'time',return_value=stamp):
                result=await client.post('/mini/api',headers={'Authorization':'tma '+raw},json={'chat':UID})
                self.assertEqual(result.status,200)
                ticket=result.headers['X-Mini-Session']
            with patch.object(mini_app,'data',side_effect=data),patch.object(mini_app.time,'time',return_value=stamp+7200):
                result=await client.post('/mini/api',headers={'Authorization':'tma '+raw,'X-Mini-Session':ticket},json={'chat':UID})
                self.assertEqual(result.status,200)
                result=await client.post('/mini/api',headers={'Authorization':'tma '+raw,'X-Mini-Session':ticket},json={'chat':UID+1})
                self.assertEqual(result.status,403)
                result=await client.post('/mini/api',headers={'Authorization':'tma '+raw},json={'chat':UID})
                self.assertEqual(result.status,401)
                self.assertEqual((await result.json())['code'],'telegram_expired')

if __name__=='__main__':unittest.main()
