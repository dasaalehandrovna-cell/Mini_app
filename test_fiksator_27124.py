import json, tempfile, unittest, shutil, subprocess
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import bot, mini_app, fiksator_bridge as b
from test_directive_27117 import Directive

class Integration(unittest.TestCase):
    def setUp(self):
        self.f=Directive('test_access_requires_real_private_and_directive');self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.api=self.f.api;self.a,self.c,self.g=self.f.a,self.f.b,self.f.g
        self.config=patch.object(b,'configured',return_value=True);self.config.start();self.addCleanup(self.config.stop)
    def update(self,cid=None,text='https://maps.app.goo.gl/test',mid=1):
        cid=cid or self.c
        return {'update_id':mid,'message':{'chat':{'id':cid,'type':'private' if cid>0 else 'supergroup'},'from':{'id':self.c},'date':1766422800,'message_id':mid,'text':text}}
    def test_default_disabled_then_capture(self):
        with patch.object(b,'enqueue') as enqueue:
            self.assertFalse(b.capture(bot,self.update()));enqueue.assert_not_called()
            self.api(self.c,'module_set',module='fiksator',enabled=True)
            self.assertTrue(self.api(self.c,'scope_context')['permissions']['fiksator'])
            b.capture(bot,self.update());self.assertEqual(enqueue.call_args.args[1]['chat'],self.c)
            enqueue.reset_mock();b.capture(bot,self.update(text='+123456789'));enqueue.assert_not_called()
    def test_policy_and_directive_lock(self):
        self.api(self.c,'module_set',module='fiksator',enabled=True)
        self.f.toggle();self.api(self.a,'directive_lock_set',self.c,enabled=True)
        with self.assertRaises(PermissionError):self.api(self.c,'fiksator_categories',categories=['maps'])
        self.api(self.a,'fiksator_categories',self.c,categories=['maps'])
        self.api(self.a,'module_policy_set',self.c,module='fiksator',enabled=False)
        self.assertFalse(self.api(self.c,'scope_context')['permissions']['fiksator'])
        with self.assertRaises(PermissionError):self.api(self.c,'fiksator_list')
        with patch.object(b,'enqueue') as enqueue:b.capture(bot,self.update());enqueue.assert_not_called()
    def test_group_independence_and_category(self):
        self.api(self.c,'module_set',self.g,module='fiksator',enabled=True)
        self.api(self.c,'fiksator_categories',self.g,categories=['phones'])
        with patch.object(b,'enqueue') as enqueue:
            b.capture(bot,self.update(self.g));enqueue.assert_not_called()
            b.capture(bot,self.update(self.g,text='Телефон +54 9 11 1234-5678'));self.assertEqual(enqueue.call_args.args[1]['chat'],self.g)
            self.assertEqual(set(enqueue.call_args.args[1]['record']['categories']),{'phones'})
        self.assertFalse(self.api(self.c,'scope_context')['permissions']['fiksator'])
    def test_first_entry_only_fiksator(self):
        uid=900321;self.assertTrue(self.api(uid,'bootstrap')['onboarding_modules']['fiksator'])
        self.api(uid,'onboarding_save',finance=False,reminder=False,fiksator=True)
        d=self.api(uid,'scope_context');self.assertTrue(d['permissions']['fiksator']);self.assertFalse(d['permissions']['finance']);self.assertNotIn('rows',d)
    def test_api_no_cross_chat(self):
        self.api(self.c,'module_set',module='fiksator',enabled=True)
        with patch.object(b,'request',return_value={'ok':True,'rows':[]}) as request:
            self.api(self.c,'fiksator_list',query='x');self.assertEqual(request.call_args.args[0]['chat'],self.c)
            with self.assertRaises(PermissionError):self.api(self.c,'fiksator_list',self.a)
    def test_real_update_order_and_failure(self):
        self.api(self.c,'module_set',module='fiksator',enabled=True)
        with patch.object(b,'enqueue',side_effect=OSError('offline')),patch.object(bot,'_mini_telegram_input') as normal:
            with self.assertRaises(OSError):bot._handle_update(self.update())
            normal.assert_not_called()
        with patch.object(b,'enqueue') as enqueue,patch.object(bot,'_mini_telegram_input') as normal:
            bot._handle_update(self.update());enqueue.assert_called_once();normal.assert_called_once()

class Inbox(unittest.TestCase):
    def test_durable_outbox_survives_local_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            cloud=Path(tmp)
            recorder=SimpleNamespace(MEGA=SimpleNamespace(enabled=True,remote_dir='own',_rclone_env={},rclone='rclone',timeout=30))
            def run(bot,*args,**kw):
                method=args[0];path=lambda x:cloud/x.split(':',1)[1] if x.startswith('finance24:') else Path(x)
                if method=='copyto':
                    dst=path(args[2]);dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(path(args[1]),dst)
                elif method=='mkdir':path(args[-1]).mkdir(parents=True,exist_ok=True)
                elif method=='lsf':return subprocess.CompletedProcess(args,0,'\n'.join(p.name for p in path(args[-1]).iterdir()),'')
                elif method=='cat':return subprocess.CompletedProcess(args,0,path(args[-1]).read_bytes(),b'')
                elif method=='deletefile':path(args[-1]).unlink()
            p={'action':'capture','chat':8,'record':{'source_chat':8},'update_id':1}
            with patch.object(b,'run',side_effect=run),patch.object(mini_app,'feature_enabled',return_value=True),patch.object(mini_app,'scope_id',side_effect=lambda b,c:c),patch.object(mini_app,'restore_scope_busy',return_value=False),patch.object(mini_app,'module_values',return_value={}):
                n=b.enqueue(recorder,p);self.assertEqual(b.enqueue(recorder,p),n)
                folder=cloud/'own'/'fiksator_outbox_v1';self.assertEqual(len(list(folder.iterdir())),1)
                # A disabled cabinet cannot transfer pending records or lose them.
                with patch.object(mini_app,'feature_enabled',return_value=False),patch.object(b,'request') as req:
                    self.assertEqual(b.drain(recorder),0);req.assert_not_called();self.assertTrue((folder/n).is_file())
                # Peer unavailable or lacks an exact confirmation: no deletion.
                with patch.object(b,'request',side_effect=RuntimeError('peer offline')):
                    with self.assertRaises(RuntimeError):b.drain(recorder)
                with patch.object(b,'request',return_value={'ok':True,'confirmed':True,'delivery_id':'wrong','event':n}):
                    with self.assertRaises(RuntimeError):b.drain(recorder)
                self.assertTrue((folder/n).is_file())
                with patch.object(b,'request',return_value={'ok':True,'confirmed':True,'delivery_id':n[:-5],'event':n}):
                    self.assertEqual(b.drain(recorder),1)
                self.assertFalse((folder/n).exists())
if __name__=='__main__':unittest.main()
