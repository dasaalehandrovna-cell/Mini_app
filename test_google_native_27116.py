"""Native switches: defaults, independent pause/catch-up, manual and selected reports."""
import tempfile,unittest
from contextlib import closing
from datetime import datetime
from unittest.mock import patch
import bot,mini_app,google_auto as auto,google_menu as gm,google_sheets as gs,google_selected as sel
from storage import Storage
from finance_parser import Transaction
from test_google_live_2724 import CID,SID,FakeSheets
from test_google_selected_27115 import ImmediateThread

class NativeAuto(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.s=Storage(t.name);self.r=FakeSheets()
        self.day=datetime.now(bot.TZ).date().isoformat()
        for obj,name,kw in [
            (bot,'STORE',dict(new=self.s)),(bot,'OWNER_ID',dict(new=CID)),
            (bot,'today',dict(return_value=self.day)),(gm,'target',dict(return_value=SID)),
            (gs,'service_email',dict(return_value='test@example.com')),
            (gs,'Client',dict(return_value=self.r)),(gm,'_notify',{}),
            (bot.MEGA,'mark_dirty',{}),(auto,'capacity_available',dict(return_value=True)),
            (sel,'capacity_available',dict(return_value=True)),(auto.threading,'Thread',dict(side_effect=ImmediateThread))]:
            p=patch.object(obj,name,**kw);p.start();self.addCleanup(p.stop)
        for d in (auto.SESSIONS,auto.ALL_SESSIONS,auto.RUNNING,auto.STATUS,auto.REQUESTS,auto.ALL_REQUESTS,sel.LAST,sel.STATUS,sel.RETRY,sel.RUNNING):
            d.clear();self.addCleanup(d.clear)
        self.s.update_panel(CID,view_date=self.day,view_screen='day',currency='ARS')
    def toggle(self,lane,enabled):
        return mini_app.google_extra(bot,CID,CID,'google_auto_native',dict(lane=lane,enabled=enabled))
    def refresh(self,lane):
        return mini_app.google_extra(bot,CID,CID,'google_native_refresh',dict(lane=lane))
    def add(self,key):
        self.s.add_transaction(CID,key,self.day,Transaction(100,'ARS',key,False),1)
        return self.s.transaction_by_key(CID,key)['uid']
    def sync(self):auto.run_once(bot)
    def gids(self):return {1 if 'Вся база' in s['title'] else 2:i for i,s in self.r.sheets.items()}
    def uid_in(self,lane,uid):
        return (uid if lane==1 else 'tx:'+uid) in self.r.sheets[self.gids()[lane]]['data'].values()
    def test_defaults_legacy_and_persisted_independent(self):
        bot.tenant_rules(CID).set_setting(CID,'google_auto_enabled','0')
        self.assertEqual([auto.native_enabled(bot,CID,n) for n in (1,2)],[True,True])
        self.assertFalse(self.toggle(1,False)['enabled'])
        self.assertTrue(auto.native_enabled(bot,CID,2));self.assertTrue(gm.mode_enabled(bot,CID,1))
        with bot.tenant_rules(CID).connection(CID) as db:
            self.assertEqual(db.execute('SELECT value FROM settings WHERE key=?',(auto.NATIVE_KEYS[1],)).fetchone()[0],'0')
            self.assertTrue(db.execute("SELECT 1 FROM critical_events WHERE table_name='settings' AND row_json LIKE '%google_native_1_enabled%'").fetchone())
        bot.MEGA.mark_dirty.assert_called_with(CID,'forwarding')
        api=mini_app._module(bot,CID,CID,'google',{})
        self.assertEqual(api['native_auto'],{1:False,2:True})
        self.assertEqual([x['enabled'] for x in api['modes'][:2]],[True,True])
    def test_independent_pauses_catch_up_same_gids(self):
        first=self.add('first');self.sync();gids=self.gids()
        self.assertEqual(set(gids),{1,2});self.assertTrue(all(self.uid_in(n,first) for n in gids))
        self.toggle(1,False);second=self.add('second');self.sync()
        self.assertFalse(self.uid_in(1,second));self.assertTrue(self.uid_in(2,second))
        self.toggle(2,False);third=self.add('third');self.r.writes.clear();self.sync()
        self.assertFalse(self.r.writes);self.assertFalse(self.uid_in(2,third))
        with closing(self.s.connect(CID)) as db:
            self.assertTrue(db.execute('SELECT 1 FROM google_live_dirty WHERE uid=?',(third,)).fetchone())
            self.assertTrue(db.execute('SELECT 1 FROM google_week_dirty WHERE day_key=?',(self.day,)).fetchone())
        self.toggle(1,True);self.sync();self.assertTrue(self.uid_in(1,second));self.assertTrue(self.uid_in(1,third));self.assertFalse(self.uid_in(2,third))
        self.toggle(2,True);self.sync();self.assertTrue(self.uid_in(2,third));self.assertEqual(self.gids(),gids)
    def test_manual_when_both_off_then_no_automatic(self):
        self.toggle(1,False);self.toggle(2,False);uid=self.add('manual')
        self.sync();self.assertFalse(self.r.calls)
        self.refresh(1);self.sync();self.assertEqual(set(self.gids()),{1});self.assertTrue(self.uid_in(1,uid))
        self.refresh(2);self.sync();self.assertEqual(set(self.gids()),{1,2});self.assertTrue(self.uid_in(2,uid))
        self.assertFalse(auto.ALL_REQUESTS);self.assertFalse(auto.REQUESTS)
        self.add('after');self.r.writes.clear();self.sync();self.assertFalse(self.r.writes)
        self.assertFalse(auto.native_enabled(bot,CID,1));self.assertFalse(auto.native_enabled(bot,CID,2))
    def test_pause_during_sheet_metadata_before_create(self):
        self.toggle(2,False);self.add('before')
        original=self.r.call
        def interleaved(sid,suffix='',body=None):
            result=original(sid,suffix,body)
            if suffix.startswith('?fields='):self.toggle(1,False)
            return result
        with patch.object(self.r,'call',side_effect=interleaved):self.sync()
        self.assertFalse(self.r.writes);self.assertFalse(self.r.sheets)
        self.toggle(1,True);self.sync();self.assertEqual(set(self.gids()),{1})
    def test_selected_subscription_independent_of_native(self):
        self.toggle(1,False);self.toggle(2,False)
        a,b=gs.period('thu',self.day)
        fixed=sel.set_enabled(bot,CID,sel.spec(2,'thu',a,b,0),True)
        visual=sel.set_enabled(bot,CID,sel.spec(2,'thu',a,b,20),True)
        self.assertFalse(sel.native_current(bot,CID,fixed));sel.guard_for(bot,CID,fixed)()
        with patch.object(sel,'publish',return_value='https://example.test') as publish:
            self.sync();self.sync()
            self.assertEqual({c.args[3]['style'] for c in publish.call_args_list},{0,20})
        self.toggle(2,True)
        self.assertTrue(sel.native_current(bot,CID,fixed));self.assertFalse(sel.native_current(bot,CID,visual))
        self.assertIn('Штатное',sel.public(bot,CID,fixed)['status'])
    def test_auth_and_whole_mode_still_gates(self):
        with self.assertRaises(PermissionError):
            mini_app.google_extra(bot,CID,CID+1,'google_auto_native',dict(lane=1,enabled=False))
        for kwargs in (dict(lane=3,enabled=True),dict(lane=2,enabled='false'),dict(lane=True,enabled=True)):
            with self.assertRaises(ValueError):mini_app.google_extra(bot,CID,CID,'google_auto_native',kwargs)
        with patch.object(auto,'own_scope',return_value=False):
            with self.assertRaises(PermissionError):self.toggle(1,False)
        bot.tenant_rules(CID).set_setting(CID,gm.MODE_KEYS[1],'0')
        self.assertFalse(auto.native_enabled(bot,CID,1))
        with self.assertRaises(ValueError):self.refresh(1)

if __name__=='__main__':unittest.main()
