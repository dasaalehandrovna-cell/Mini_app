"""Regression: opt-in report identity, persistence, admission and shared writer."""
import unittest
import tempfile
from unittest.mock import patch
from zoneinfo import ZoneInfo
from storage import Storage
from finance_parser import Transaction
import google_selected as sel
import google_menu as gm
import google_sheets as gs
import mini_app
from test_google_live_2724 import CID,SID


class Remote:
    """Emulate only managed-report ownership, grid writes and stable sheet IDs."""
    def __init__(self):
        self.sheets={};self.writes=[]
    def batch_values(self,sid,ranges):
        return [[[next((v['marker'] for v in self.sheets.values() if v['title']==r.split('!')[0].strip("'")),None)]] for r in ranges]
    def call(self,sid,path,body=None):
        if path.startswith('?fields='):
            return {'sheets':[{'properties':{k:v for k,v in x.items() if k!='marker'}} for x in self.sheets.values()]}
        assert path==':batchUpdate'
        self.writes.append(body)
        for req in body['requests']:
            if 'addSheet' in req:
                p=req['addSheet']['properties'];self.sheets[p['sheetId']]={**p,'marker':None}
            if 'updateSheetProperties' in req:
                p=req['updateSheetProperties']['properties'];self.sheets[p['sheetId']].update(p)
            if 'updateCells' in req:
                u=req['updateCells'];p=u.get('start',u.get('range',{}))
                if p.get('rowIndex',p.get('startRowIndex',0))==0 and u.get('rows') and u['rows'][0]['values']:
                    self.sheets[p['sheetId']]['marker']=u['rows'][0]['values'][0].get('userEnteredValue',{}).get('stringValue')
        return {'replies':[{} for _ in body['requests']]}


class ImmediateThread:
    def __init__(self,target,**kwargs):self.target=target
    def start(self):self.target()

class Selected(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Storage(tmp.name)
        # Use the real tenant forwarding store factory rather than a mock DB.
        import bot
        self.bot=bot
        for name,value in [('STORE',self.store),('OWNER_ID',CID),('TZ',ZoneInfo('America/Argentina/Buenos_Aires'))]:
            p=patch.object(bot,name,value);p.start();self.addCleanup(p.stop)
        for obj,name,kwargs in [(gm,'target',dict(return_value=SID)),(bot,'today',dict(return_value='2026-12-19')),(bot.MEGA,'mark_dirty',{}),(sel,'capacity_available',dict(return_value=True)),(sel.threading,'Thread',dict(side_effect=ImmediateThread))]:
            p=patch.object(obj,name,**kwargs);p.start();self.addCleanup(p.stop)
        for d in (sel.LAST,sel.STATUS,sel.RETRY,sel.RUNNING):d.clear();self.addCleanup(d.clear)
        self.bot.tenant_rules(CID).remember(CID,'Test user','private')
        self.s=sel.spec(2,'thu','2026-12-17','2026-12-23',20)
        self.add('first')
    def add(self,key):
        self.store.add_transaction(CID,key,'2026-12-19',Transaction(100,'ARS','test',False),1)
    def enable(self,s=None):
        return sel.set_enabled(self.bot,CID,s or self.s,True)
    def test_independent_persisted_controls(self):
        a=self.enable();b=self.enable(sel.spec(2,'thu','2026-12-17','2026-12-23',19))
        c=self.enable(sel.spec(2,'custom','2026-12-21','2026-12-22',20))
        self.assertEqual(len({a['id'],b['id'],c['id']}),3)
        self.assertEqual(a,self.enable())
        self.assertEqual(len(sel.entries(self.bot,CID)),3)
        self.assertTrue(gm.mode_enabled(self.bot,CID,2))
        sel.set_enabled(self.bot,CID,None,False,a['id'])
        self.assertFalse(sel.find(self.bot,CID,self.s,SID)['enabled'])
        self.assertTrue(next(x for x in sel.entries(self.bot,CID) if x['id']==b['id'])['enabled'])
        with self.bot.tenant_rules(CID).connection(CID) as db:
            self.assertTrue(db.execute("SELECT 1 FROM critical_events WHERE table_name='settings' AND row_json LIKE '%google_selected_reports_v1%'").fetchone())
    def test_native_unchanged_selected_only_after_change(self):
        self.enable(sel.spec(2,'thu','2026-12-17','2026-12-23',0));self.enable()
        with patch.object(sel,'publish',return_value='https://docs.google.com/spreadsheets/d/test/edit#gid=1') as call:
            sel.schedule(self.bot,[CID],set());self.assertEqual(call.call_count,1)
            self.assertEqual(call.call_args.args[3]['style'],20)
            self.assertEqual(call.call_args.args[-1],'auto-selected')
            sel.schedule(self.bot,[CID],set());self.assertEqual(call.call_count,1)
            self.add('second');sel.schedule(self.bot,[CID],set());self.assertEqual(call.call_count,2)
            sel.set_enabled(self.bot,CID,None,False,self.s['id'])
            self.add('third');sel.schedule(self.bot,[CID],set());self.assertEqual(call.call_count,2)
    def test_disable_and_target_guard(self):
        r=self.enable();guard=sel.guard_for(self.bot,CID,r);guard()
        with patch.object(gm,'target',return_value='other'):
            with self.assertRaises(gs.GoogleError):guard()
        sel.set_enabled(self.bot,CID,None,False,r['id'])
        with self.assertRaises(gs.GoogleError):guard()
    def test_visual_manual_and_auto_update_same_gid(self):
        r=self.enable();remote=Remote()
        with patch.object(gs,'Client',return_value=remote):
            manual=mini_app.google_extra(self.bot,CID,CID,'google_period',{'kind':'thu','report_day':'2026-12-19','style':20})['url']
            self.add('second')
            sel.schedule(self.bot,[CID],set())
        self.assertEqual(len(remote.sheets),1)
        self.assertEqual(len(remote.writes),2)
        self.assertEqual(sel.public(self.bot,CID,r)['url'],manual)
        self.assertIn('Тест 20',next(iter(remote.sheets.values()))['title'])
    def test_mode1_managed_gid_reused(self):
        s=sel.spec(1,'today','2026-12-19','2026-12-19')
        self.enable(s);remote=Remote()
        with patch.object(gs,'Client',return_value=remote):
            first=sel.publish(self.bot,CID,SID,s,lambda:None)
            second=sel.publish(self.bot,CID,SID,s,lambda:None,'auto-selected')
        self.assertEqual(first,second)
        self.assertEqual(len(remote.sheets),1)
        self.assertEqual(len(remote.writes),2)
    def test_api_auth_and_selection_identity(self):
        with self.assertRaises(PermissionError):mini_app.google_extra(self.bot,CID,CID+1,'google_auto_selected',{})
        rec=mini_app.google_extra(self.bot,CID,CID,'google_auto_selected',{'lane':2,'kind':'weekday','report_day':'2026-12-19','week_start':0,'week_end':1,'style':20,'enabled':True})['auto_report']
        self.assertEqual((rec['start'],rec['end'],rec['style']),('2026-12-14','2026-12-15',20))
        self.assertTrue(rec['enabled'])

if __name__=='__main__':unittest.main()
