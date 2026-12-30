"""Closed periods and bounded recovery of an interrupted full snapshot."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import subprocess
import json
import sys
import time
from mega_backup import MegaSnapshots,MegaUploadError,_rclone_failure_category
import test_google_speed_27134 as speed
from test_google_speed_27134 import prod, bot, CID, Transaction, SID
from storage import Storage

class SnapshotRetry(TestCase):
    def setUp(self):
        folder=TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.m=MegaSnapshots(self.root,environ={'MEGA_ENABLED':'1','MEGA_BACKUP_DIR_mini':'test'})
        self.m._rclone_env={}
        self.path=self.root/'one';self.path.write_bytes(b'unchanged')
        self.remote='finance24:test/one'
    def error(self,terminal=True,category='RCLONE_FAILED'):
        e=MegaUploadError(category);e.rc_job_finished=terminal;return e
    def test_terminal_failure_missing_retries_same_frozen_payload(self):
        with patch.object(self.m,'_upload',side_effect=[self.error(),None]) as upload,patch.object(self.m,'_snapshot_probe',return_value='missing') as probe,patch.object(self.m.stop,'wait',return_value=False):
            self.m._snapshot_upload(self.path,self.remote)
        self.assertEqual(upload.call_count,2)
        self.assertEqual(upload.call_args_list[0].args,upload.call_args_list[1].args)
        probe.assert_called_once_with(self.path,self.remote)
    def test_ambiguous_or_forbidden_never_retries(self):
        for failure in (self.error(False),self.error(True,'RATE_LIMIT_OR_QUOTA'),self.error(True,'AUTH_OR_PERMISSIONS')):
            with patch.object(self.m,'_upload',side_effect=failure) as up,patch.object(self.m,'_snapshot_probe') as probe:
                with self.assertRaises(MegaUploadError):self.m._snapshot_upload(self.path,self.remote)
                up.assert_called_once();probe.assert_not_called()
    def test_matching_object_is_confirmed_not_repeated(self):
        with patch.object(self.m,'_upload',side_effect=self.error()) as up,patch.object(self.m,'_snapshot_probe',return_value='matched'):
            self.m._snapshot_upload(self.path,self.remote)
            up.assert_called_once()
    def test_conflict_aborts(self):
        with patch.object(self.m,'_upload',side_effect=self.error()) as up,patch.object(self.m,'_snapshot_probe',return_value='conflict'):
            with self.assertRaises(MegaUploadError):self.m._snapshot_upload(self.path,self.remote)
            up.assert_called_once()
    def test_probe_exact_hash_and_duplicate(self):
        item={'Path':'one','Size':9,'IsDir':False}
        def remote(cmd,**kw):
            if 'lsjson' in cmd:return subprocess.CompletedProcess(cmd,0,stdout=json.dumps([item]))
            Path(cmd[-1]).write_bytes(b'unchanged');return subprocess.CompletedProcess(cmd,0)
        with patch.object(self.m,'_run_rclone',side_effect=remote):
            self.assertEqual(self.m._snapshot_probe(self.path,self.remote),'matched')
        with patch.object(self.m,'_run_rclone',return_value=subprocess.CompletedProcess([],0,stdout=json.dumps([item,item]))):
            self.assertEqual(self.m._snapshot_probe(self.path,self.remote),'conflict')
    def test_full_snapshot_failure_does_not_commit_or_prune(self):
        cid=123;store=Storage(self.root)
        store.add_transaction(cid,'a','2026-12-29',Transaction(-10,'ARS','a',False),1)
        store.panel(cid)
        self.m._active_stamp='previous'
        self.m._snapshot_checkpoints={(f'chat_{cid}','finance'):0}
        sent=[]
        def send(cmd):
            sent.append(cmd[-1])
            if len(sent)==2:raise self.error(False)
        with patch.object(self.m,'_upload',side_effect=send):
            with self.assertRaises(MegaUploadError):self.m.snapshot()
        self.assertEqual(self.m._active_stamp,'previous')
        self.assertFalse(any(x.endswith('manifest.json') for x in sent))
        self.assertGreater(self.m.critical_status()['pending'],0)
    def test_allowlisted_megacodes(self):
        for code,category in [('EAGAIN','REMOTE_TEMPORARY'),('EOVERQUOTA','RATE_LIMIT_OR_QUOTA'),('EACCESS','AUTH_OR_PERMISSIONS'),('ENOENT','REMOTE_NOT_FOUND')]:
            self.assertEqual(_rclone_failure_category(subprocess.CalledProcessError(1,[],stderr=code.encode())),category)

class ClosedBeyondFiveMinutes(TestCase):
    setUp=speed.Lane.setUp
    def test_closed_does_not_recheck_even_after_hours_and_new_ledger(self):
        with patch.object(bot,'today',return_value='2026-12-31'),patch.object(prod,'publish',side_effect=prod.ClosedPeriod(SID,42)) as send:
            base=time.monotonic()
            with patch.object(prod.time,'monotonic',return_value=base):prod.schedule(bot)
            self.store.add_transaction(CID,'newer','2026-12-31',Transaction(500,'ARS','next',False),21)
            with patch.object(prod.time,'monotonic',return_value=base+7200):prod.schedule(bot)
            send.assert_called_once()
    def test_missing_closed_created_once_then_protected(self):
        with patch.object(bot,'today',return_value='2026-12-31'),patch.object(prod,'publish',return_value='https://example.invalid') as send:
            prod.schedule(bot);prod.schedule(bot)
            self.store.add_transaction(CID,'newer','2026-12-31',Transaction(500,'ARS','next',False),22)
            prod.schedule(bot)
            send.assert_called_once()
