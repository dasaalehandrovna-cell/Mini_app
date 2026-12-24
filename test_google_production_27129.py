import copy
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch
from contextlib import closing, ExitStack
from storage import Storage
from finance_parser import Transaction
import bot
import google_sheets as gs
import google_menu as gm
import google_live as live
import google_selected as sel
import google_production as prod
from test_google_live_2724 import CID, SID, DAY, FakeSheets

class Remote(FakeSheets):
    def __init__(self):
        super().__init__();self.metadata={};self.charts={}
        self.sheets[1]={'sheetId':1,'title':'Бухгалтерия','index':0,'gridProperties':{'rowCount':100,'columnCount':20},'data':{(1,0):'Ручные данные'},'notes':{}}
    def call(self,sid,suffix='',body=None):
        if suffix.startswith('?fields='):
            return {'sheets':[{'properties':{k:v for k,v in g.items() if k not in ('data','notes')},'developerMetadata':self.metadata.get(gid,[]),'charts':self.charts.get(gid,[])} for gid,g in self.sheets.items()]}
        if suffix.startswith(':getByDataFilter?'):
            matches=[]
            for f in body['dataFilters']:
                r=f['gridRange'];g=self.sheets.get(r['sheetId'])
                if not g:continue
                r0,c0=r.get('startRowIndex',0),r.get('startColumnIndex',0)
                r1,c1=r.get('endRowIndex',g['gridProperties']['rowCount']),r.get('endColumnIndex',g['gridProperties']['columnCount'])
                values=[{'values':[{'userEnteredValue':{('numberValue' if isinstance(v,(int,float)) else 'stringValue'):v}} if (v:=g['data'].get((i+1,j))) is not None else {} for j in range(c0,c1)]} for i in range(r0,r1)]
                matches.append({'properties':{k:v for k,v in g.items() if k not in ('data','notes')},'data':[{'startRow':r0,'startColumn':c0,'rowData':values}]})
            return {'sheets':matches}
        if suffix==':batchUpdate':
            self.writes.append(copy.deepcopy(body))
            for r in body['requests']:
                if 'createDeveloperMetadata' in r:
                    m=r['createDeveloperMetadata']['developerMetadata'];self.metadata.setdefault(m['location']['sheetId'],[]).append(m)
                elif 'updateSheetProperties' in r:
                    p=r['updateSheetProperties']['properties'];self.sheets[p['sheetId']].update(p)
                elif 'updateCells' in r and 'range' in r['updateCells']:
                    u=r['updateCells'];p=u['range'];g=self.sheets[p['sheetId']]
                    for k in list(g['data']):
                        if p.get('startRowIndex',0)<=k[0]-1<p.get('endRowIndex',10**10) and p.get('startColumnIndex',0)<=k[1]<p.get('endColumnIndex',10**10):g['data'].pop(k)
                    for ri,row in enumerate(u.get('rows',[]),p.get('startRowIndex',0)+1):
                        for ci,cell in enumerate(row['values'],p.get('startColumnIndex',0)):
                            g['data'][ri,ci]=next(iter(cell.get('userEnteredValue',{}).values()),'')
                elif 'addChart' in r:
                    gid=r['addChart']['chart']['position']['overlayPosition']['anchorCell']['sheetId'];self.charts.setdefault(gid,[]).append({'chartId':100+sum(map(len,self.charts.values()))})
                elif 'deleteEmbeddedObject' in r:
                    for gid in self.charts:self.charts[gid]=[c for c in self.charts[gid] if c['chartId']!=r['deleteEmbeddedObject']['objectId']]
                else:
                    # Handle standard grid requests using existing emulator.
                    super().call(sid,suffix,{'requests':[r]});self.writes.pop()
            if self.fail_after:self.fail_after=False;raise gs.GoogleError('unknown response')
            return {'replies':[{} for _ in body['requests']]}
        return super().call(sid,suffix,body)

class Protection(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=Storage(self.tmp.name);self.remote=Remote()
        self.store.add_transaction(CID,'one',DAY,Transaction(-100,'ARS','fuel',False),1)
        self.scope=str(CID)
    def client(self,placement=None):
        c=prod.ProductionClient(SID,self.scope,lambda:None,placement or {'position':'end'})
        c.raw=self.remote.call
        return c
    def manual(self,s,client=None):
        return sel.publish(type('B',(),{'STORE':self.store,'today':lambda _:DAY})(),CID,SID,s,lambda:None,client=client or self.client(),scope=self.scope)
    def test_managed_report_creates_and_updates_under_same_id(self):
        s=sel.spec(1,'day',DAY,DAY)
        first=self.manual(s,self.client({'position':'after','anchor':1}))
        gid=int(first.rsplit('=',1)[1]);self.assertEqual(self.remote.sheets[gid]['index'],1)
        self.assertTrue(self.remote.metadata[gid]);self.assertEqual(self.manual(s),first)
        self.assertEqual(len(self.remote.sheets),2)
        self.assertEqual(self.remote.sheets[1]['data'],{(1,0):'Ручные данные'})
    def test_ordinary_week_and_all_visual_styles(self):
        a,b=gs.period('thu',DAY)
        for style in range(21):
            s=sel.spec(2,'thu',a,b,style)
            first=self.manual(s);self.assertEqual(self.manual(s),first,style)
        self.assertEqual(self.remote.sheets[1]['data'],{(1,0):'Ручные данные'})
    def test_manual_collision_even_if_marker_copied(self):
        s=sel.spec(1,'day',DAY,DAY);url=self.manual(s);gid=int(url.rsplit('=',1)[1])
        original=self.remote.sheets.pop(gid);self.remote.metadata.pop(gid)
        self.remote.sheets[1]['title']=original['title'];self.remote.sheets[1]['data']=original['data']
        count=len(self.remote.writes)
        with self.assertRaises(gs.GoogleError):self.manual(s)
        self.assertEqual(len(self.remote.writes),count)
    def test_project_tag_or_marker_loss_blocks_write(self):
        s=sel.spec(1,'day',DAY,DAY);gid=int(self.manual(s).rsplit('=',1)[1])
        self.remote.sheets[gid]['data'][1,0]='changed'
        count=len(self.remote.writes)
        with self.assertRaises(gs.GoogleError):self.manual(s)
        self.assertEqual(len(self.remote.writes),count)
    def test_cross_tab_delete_move_and_chart_blocked(self):
        s=sel.spec(1,'day',DAY,DAY);gid=int(self.manual(s).rsplit('=',1)[1])
        c=self.client();key='report-v1:'+s['kind']+':'+DAY+':'+DAY
        c.resolve_production(SID,self.scope,key,self.remote.sheets[gid]['title'],'',[],gid)
        count=len(self.remote.writes)
        for bad in [{'deleteSheet':{'sheetId':1}},{'updateCells':{'start':{'sheetId':1},'rows':[]}},{'updateSheetProperties':{'properties':{'sheetId':gid,'index':0},'fields':'index'}},{'deleteEmbeddedObject':{'objectId':99}}]:
            with self.assertRaises(gs.GoogleError):c.call(SID,':batchUpdate',{'requests':[bad]})
        self.assertEqual(len(self.remote.writes),count)
    def test_lost_anchor_stops_creation(self):
        with self.assertRaises(gs.GoogleError):self.manual(sel.spec(1,'day',DAY,DAY),self.client({'position':'after','anchor':555}))
        self.assertFalse(self.remote.writes)

class Config(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        tmp=self.stack.enter_context(tempfile.TemporaryDirectory())
        self.store=Storage(tmp)
        ready=threading.Event();ready.set()
        for k,v in [('STORE',self.store),('OWNER_ID',CID),('BOOT_READY',ready)]:
            self.stack.enter_context(patch.object(bot,k,v))
        self.stack.enter_context(patch.object(bot.MEGA,'mark_dirty'))
        self.stack.enter_context(patch.dict(os.environ,{prod.ENV:'https://docs.google.com/spreadsheets/d/'+SID+'/edit'}))
        bot.tenant_rules(CID).remember(CID,'Owner','private')
    def test_default_and_new_target(self):
        self.assertEqual(prod.view(bot,CID,CID)['auto_reports'],[])
        self.assertIsNone(prod.view(bot,CID,CID+1))
        self.assertIsNone(prod.view(bot,CID+1,CID+1))
        for bad in ('','https://[',gm.gs.owner_target(1)):
            with patch.dict(os.environ,{prod.ENV:bad}):
                self.assertFalse(prod.view(bot,CID,CID)['configured']);prod.schedule(bot)
                self.assertEqual(gm.target(bot,CID,1),gm.gs.owner_target(1))
    def test_critical_settings_and_pause(self):
        p={'lane':2,'kind':'thu','report_day':DAY,'style':20,'enabled':True}
        result=prod.api(bot,CID,CID,'google_auto_selected',p)['auto_report']
        self.assertTrue(result['enabled'])
        prod.api(bot,CID,CID,'google_placement_set',{'lane':2,'position':'start'})
        with bot.tenant_rules(CID).connection(CID) as db:
            self.assertTrue(db.execute("SELECT 1 FROM critical_events WHERE table_name='settings' AND row_json LIKE '%google_production_v1%'").fetchone())
        gm.auto.set_mode(bot,CID,2,False);gm.auto.set_mode(bot,CID,2,True)
        self.assertFalse(prod.load(bot,CID,SID)['reports'][0]['enabled'])
        self.assertEqual(prod.view(bot,CID,CID)['placement'][2]['position'],'start')
        with patch.dict(os.environ,{prod.ENV:'new_'+'x'*30}):
            self.assertEqual(prod.view(bot,CID,CID)['auto_reports'],[])
    def test_other_binding_refused(self):
        other=CID+1
        bot.tenant_rules(other).remember(other,'Other','private')
        bot.tenant_rules(other).set_setting(other,gm.LANE_KEYS[1],SID)
        with self.assertRaises(gs.GoogleError):gm.assert_unclaimed(bot,CID,SID,allow_production=True)
        with self.assertRaises(gs.GoogleError):gm.assert_unclaimed(bot,other,SID)

if __name__=='__main__':unittest.main()
