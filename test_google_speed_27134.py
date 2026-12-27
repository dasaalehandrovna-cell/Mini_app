"""Production scheduling, unchanged inputs, safety and transport regressions."""
from unittest import TestCase
from unittest.mock import patch, Mock
from contextlib import ExitStack
import threading
import bot
import google_auto as auto
import google_production as prod
import google_selected as sel
import google_menu as gm
import google_sheets as gs
from finance_parser import Transaction
from test_google_production_27129 import Config, Protection
from test_google_live_2724 import CID,SID

class Inline:
    def __init__(self,target,**kw):self.target=target
    def start(self):self.target()

class Lane(TestCase):
    def setUp(self):
        Config.setUp(self)
        for cache in (prod.LAST,prod.CONTENT,prod.STATUS,prod.RETRY,prod.CLOSED):
            cache.clear()
        prod.RUNNING.clear();gm.PERIOD_JOBS.clear()
        self.stack.enter_context(patch.object(bot,'today',return_value='2026-12-26'))
        self.stack.enter_context(patch.object(prod.threading,'Thread',Inline))
        self.stack.enter_context(patch.object(prod,'capacity_available',return_value=True))
        self.rec=prod.api(bot,CID,CID,'google_auto_selected',dict(lane=2,enabled=True,kind='thu',report_day='2026-12-26',style=20))['auto_report']
        self.store.add_transaction(CID,'initial','2026-12-25',Transaction(-100,'ARS','initial',False),1)
    def test_production_independent_of_ordinary_jobs_and_wakes_next(self):
        prod.WAKE.clear()
        with patch.object(auto,'RUNNING',{(CID,'week')}),patch.object(sel,'RUNNING',{(123,'ordinary','job'):True}),patch.object(prod,'publish',return_value='https://example.invalid') as send:
            prod.schedule(bot);send.assert_called_once();self.assertTrue(prod.WAKE.is_set())
            prod.schedule(bot);send.assert_called_once()
        self.assertNotIn(CID,gm.PERIOD_JOBS)
    def test_shared_manual_period_lock_still_blocks(self):
        gm.PERIOD_JOBS[CID]=object()
        try:
            with patch.object(prod,'publish') as send:prod.schedule(bot);send.assert_not_called()
        finally:gm.PERIOD_JOBS.pop(CID,None)
    def test_future_entry_skips_current_but_opening_and_current_change(self):
        with patch.object(prod,'publish',return_value='https://example.invalid') as send:
            prod.schedule(bot);self.assertEqual(send.call_count,1)
            self.store.add_transaction(CID,'future','2027-01-02',Transaction(-200,'ARS','future',False),2)
            prod.schedule(bot);self.assertEqual(send.call_count,1)
            self.store.add_transaction(CID,'opening','2026-12-22',Transaction(500,'ARS','opening',False),3)
            prod.schedule(bot);self.assertEqual(send.call_count,2)
            self.store.add_transaction(CID,'inside','2026-12-26',Transaction(-300,'ARS','inside',False),4)
            prod.schedule(bot);self.assertEqual(send.call_count,3)
    def test_closed_tab_checked_once_across_changes(self):
        with patch.object(bot,'today',return_value='2026-12-31'),patch.object(prod,'publish',side_effect=prod.ClosedPeriod(SID,42)) as send:
            prod.schedule(bot);send.assert_called_once()
            self.store.add_transaction(CID,'new','2026-12-31',Transaction(500,'ARS','next',False),2)
            prod.schedule(bot);send.assert_called_once()
            self.assertTrue(any('Закрытый' in r['status'] for r in prod.STATUS.values()))
    def test_real_ledger_commit_signals_both_workers(self):
        auto.WAKE.clear();prod.WAKE.clear()
        self.store.add_transaction(CID,'wake','2026-12-26',Transaction(-200,'ARS','wake',False),10)
        self.assertTrue(auto.WAKE.is_set());self.assertTrue(prod.WAKE.is_set())

class Network(Protection):
    def test_initial_metadata_reused_but_prewrite_checks_fresh(self):
        s=sel.spec(2,'thu',*gs.period('thu','2026-11-25'),20)
        self.manual(s)
        calls=[]
        client=self.client()
        def raw(sid,suffix='',body=None):
            calls.append(suffix);return self.remote.call(sid,suffix,body)
        client.raw=raw
        self.manual(s,client)
        self.assertEqual(sum(x.startswith('?fields=') for x in calls),2)
        self.assertEqual(sum(x.startswith(':getByDataFilter?') for x in calls),2)
        self.assertEqual(calls[-1],':batchUpdate')
    def test_ownership_rechecked_on_second_read(self):
        s=sel.spec(2,'thu',*gs.period('thu','2026-11-25'),20)
        gid=int(self.manual(s).rsplit('=',1)[1]);count=len(self.remote.writes);client=self.client()
        reads=0
        def raw(sid,suffix='',body=None):
            nonlocal reads
            if suffix.startswith('?fields='):
                reads+=1
                if reads==2:self.remote.metadata.pop(gid,None)
            return self.remote.call(sid,suffix,body)
        client.raw=raw
        with self.assertRaises(gs.GoogleError):self.manual(s,client)
        self.assertEqual(len(self.remote.writes),count)
    def test_shared_transport_no_shared_security_state(self):
        with patch.object(prod,'AUTO_SESSION',None),patch.object(prod,'AUTO_SESSION_KEY',None),patch.object(gs,'service_email',return_value='bot@example.invalid'):
            a=prod.auto_session(SID,'scope');b=prod.auto_session(SID,'scope')
            self.assertIs(a,b)
            x=prod.ProductionClient(SID,'scope',lambda:None,{'position':'end'},a)
            y=prod.ProductionClient(SID,'scope',lambda:None,{'position':'end'},b)
            x.kind='one';x.gid=1
            self.assertIsNone(y.kind);self.assertIsNone(y.gid)
            self.assertIsNot(prod.auto_session(SID+'z','scope'),a)
