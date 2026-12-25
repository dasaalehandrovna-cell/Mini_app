import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
import mini_app as ma
import fiksator_bridge as fb
import google_production as prod
import google_selected as sel
from test_google_production_27129 import Protection
from test_google_live_2724 import DAY

class Closed(Protection):
    def test_closed_existing_not_written_missing_is_created(self):
        s=sel.spec(1,'day',DAY,DAY)
        first=self.client();first.protect_closed=True
        url=self.manual(s,first)
        writes=len(self.remote.writes)
        again=self.client();again.protect_closed=True
        with self.assertRaises(prod.ClosedPeriod):self.manual(s,again)
        self.assertEqual(len(self.remote.writes),writes)
        self.assertEqual(self.manual(s),url)
        self.assertGreater(len(self.remote.writes),writes)
        self.assertEqual(self.remote.sheets[1]['data'],{(1,0):'Ручные данные'})

class HeldRestore(unittest.TestCase):
    def test_only_target_frozen(self):
        b=SimpleNamespace(RESTORE_ACTIVE_JOBS={},RESTORE_BUSY=set(),RESTORE_PENDING_OPERATIONS={'a':{'target':2}},STORE=SimpleNamespace(finance_id=lambda x: 2 if x==3 else x))
        self.assertTrue(ma.restore_scope_busy(b,2));self.assertTrue(ma.restore_scope_busy(b,3));self.assertFalse(ma.restore_scope_busy(b,4))

class FinanceIntent(unittest.TestCase):
    def setUp(self):
        self.settings={};self.rules=SimpleNamespace(get_setting=lambda c,k,d='':self.settings.get(k,d),set_setting=lambda c,k,v:self.settings.__setitem__(k,v))
        self.mega=SimpleNamespace(enabled=True,mark_dirty=Mock(),wait_critical=Mock(return_value=True))
        self.b=SimpleNamespace(STORE=SimpleNamespace(finance_id=lambda c:c),chat_rules=lambda c:self.rules,MEGA=self.mega,forwarding_confirm=Mock(return_value=True))
        self.payload={'action':'edit','operation_id':'1'*32,'amount':'200','uid':'record'}
    def test_exact_retry_cannot_execute_twice(self):
        with patch.object(ma,'check_form'),patch.object(ma,'full_data',return_value={'notice':'saved'}) as apply:
            self.assertEqual(ma.durable_finance_operation(self.b,5,5,self.payload)['operation_status'],'confirmed')
            self.assertEqual(ma.durable_finance_operation(self.b,5,5,self.payload)['operation_status'],'confirmed')
            apply.assert_called_once()
            with self.assertRaises(ValueError):ma.durable_finance_operation(self.b,5,5,{**self.payload,'amount':'300'})
    def test_before_cloud_ack_no_apply(self):
        self.b.forwarding_confirm.return_value=False
        with patch.object(ma,'check_form'),patch.object(ma,'full_data') as apply:
            self.assertEqual(ma.durable_finance_operation(self.b,5,5,self.payload)['operation_status'],'pending')
            apply.assert_not_called()
    def test_unknown_after_apply_never_replayed(self):
        with patch.object(ma,'check_form'),patch.object(ma,'full_data',side_effect=RuntimeError('unknown')) as apply:
            with self.assertRaises(RuntimeError):ma.durable_finance_operation(self.b,5,5,self.payload)
            self.assertEqual(ma.durable_finance_operation(self.b,5,5,self.payload)['operation_status'],'review')
            apply.assert_called_once()

class FiksatorQueue(unittest.TestCase):
    def test_prior_generation_held_new_generation_passes(self):
        from subprocess import CompletedProcess
        cfg={'mini_fiksator_queue_generation':'new','mini_fiksator_queue_resume':'0','mini_fiksator_bot_to_bot':'1'}
        old={'action':'capture','chat':2,'record':{'source_chat':2},'update_id':8}
        new={**old,'update_id':9,'queue_generation':'new'}
        objects={fb.name_for(fb.canonical(x)):fb.canonical(x) for x in (old,new)}
        def run(b,*args,**kwargs):
            if args[0]=='lsf':return CompletedProcess(args,0,'\n'.join(objects),'')
            if args[0]=='cat':return CompletedProcess(args,0,objects[args[-1].split('/')[-1]],b'')
            if args[0]=='deletefile':objects.pop(args[-1].split('/')[-1])
        b=Mock()
        with patch.object(fb,'root',return_value='fake'),patch.object(fb,'run',side_effect=run),patch.object(ma,'feature_enabled',return_value=True),patch.object(ma,'scope_id',side_effect=lambda b,c:c),patch.object(ma,'restore_scope_busy',return_value=False),patch.object(ma,'module_values',return_value=cfg),patch.object(fb,'request',side_effect=lambda p:{'confirmed':True,'delivery_id':fb.name_for(fb.canonical(p))[:-5],'event':'a'*64+'.json'}):
            self.assertEqual(fb.drain(b),1);self.assertEqual(list(objects),[fb.name_for(fb.canonical(old))])
            cfg['mini_fiksator_queue_resume']='1';self.assertEqual(fb.drain(b),1);self.assertFalse(objects)

class ResumeRestore(unittest.TestCase):
    def test_resume_uses_verified_archive_and_skips_reminders(self):
        import tempfile,gzip,hashlib
        from mega_restore_v275 import _run
        data=b'archive bytes';digest=hashlib.sha256(data).hexdigest();op='1'*32
        record={'source':3,'target':2,'modules':['chat_2/finance.sqlite3'],'operation':op}
        manifest=gzip.compress(json.dumps({**record,'files':{'source.zip':{'size':len(data),'sha256':digest}}}).encode())
        with tempfile.TemporaryDirectory() as tmp:
            b=SimpleNamespace(RESTORE_PENDING_OPERATIONS={op:record},RESTORE_BUSY=set(),STORE=SimpleNamespace(root=tmp),MEGA=SimpleNamespace(remote_dir='test',pending_restore=lambda:None),_file_sha256=lambda path:hashlib.sha256(path.read_bytes()).hexdigest())
            def io(b,args,**kw):
                if args[0]=='cat':return manifest
                Path(args[-1]).write_bytes(data)
            with patch.object(ma,'directive_owner',return_value=True),patch.object(ma,'restore_peer_receipt',return_value={'operation_id':op,'chat':2,'operation_status':'confirmed'}),patch('mega_restore_v275._run',side_effect=io),patch.object(ma,'directive_restore',return_value={'mega_snapshot':'queued'}) as apply,patch.object(ma,'restore_pending_finalize_async') as finish:
                result=ma.restore_pending_resume(b,5,op)
                self.assertEqual(result['mega_snapshot'],'queued')
                self.assertEqual(apply.call_args.kwargs['selected_modules'],['finance'])
                self.assertEqual(apply.call_args.kwargs['reconcile_operation'],op)
                finish.assert_called_once()
            with patch.object(ma,'directive_owner',return_value=True),patch.object(ma,'restore_peer_receipt',return_value={'operation_status':'prepared'}),patch.object(ma,'directive_restore') as apply:
                with self.assertRaises(ValueError):ma.restore_pending_resume(b,5,op)
                apply.assert_not_called()
