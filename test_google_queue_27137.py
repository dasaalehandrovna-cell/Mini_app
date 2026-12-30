"""Safe incremental production visual updates and queue accounting."""
import copy
import unittest
from unittest.mock import patch
from test_google_production_27129 import Protection, Remote, CID, SID, DAY
from finance_parser import Transaction
import google_production as prod
import google_selected as sel
import google_sheets as gs
import google_visual as visual

class TypedRemote(Remote):
    def __init__(self):
        super().__init__()
        self.cells={}
        self.reads=[]
    def call(self,sid,suffix='',body=None):
        if suffix==':batchUpdate':
            # The existing emulator implements ownership, dimensions and all
            # other requests. Preserve rich typed values and notes separately.
            for q in body['requests']:
                u=q.get('updateCells',{});r=u.get('range')
                if not r:continue
                gid=r['sheetId'];cells=self.cells.setdefault(gid,{})
                for i in range(r.get('startRowIndex',0),r['endRowIndex']):
                    for j in range(r.get('startColumnIndex',0),r['endColumnIndex']):
                        cells.pop((i,j),None)
                for i,row in enumerate(u.get('rows',[]),r.get('startRowIndex',0)):
                    for j,c in enumerate(row.get('values',[]),r.get('startColumnIndex',0)):
                        cells[i,j]=copy.deepcopy({k:v for k,v in c.items() if k in ('userEnteredValue','note')})
        out=super().call(sid,suffix,body)
        if suffix.startswith(':getByDataFilter?'):
            self.reads.append(copy.deepcopy(body))
            for b in out['sheets']:
                cells=self.cells.get(b['properties']['sheetId'],{})
                for ch in b['data']:
                    for i,row in enumerate(ch['rowData'],ch['startRow']):
                        row['values']=[copy.deepcopy(cells.get((i,j),v)) for j,v in enumerate(row['values'],ch['startColumn'])]
        return out

class Delta(Protection):
    def setUp(self):
        super().setUp();self.remote=TypedRemote()
        prod.VISUAL_LAYOUT.clear();self.addCleanup(prod.VISUAL_LAYOUT.clear)
        a,b=gs.period('thu',DAY);self.spec=sel.spec(2,'thu',a,b,20)
    def publish(self,auto=True):
        c=self.client();c.visual_auto=auto
        url=self.manual(self.spec,c)
        return int(url.rsplit('=',1)[1]),c.last_visual_write
    def test_style20_edit_and_noop(self):
        gid,first=self.publish()
        self.assertFalse(first['delta'])
        self.store.edit_transaction_by_key(CID,'one',Transaction(-100,'ARS','new label',False))
        new,result=self.publish()
        self.assertEqual(gid,new);self.assertTrue(result['delta'],result)
        self.assertGreater(result['changed_rows'],0)
        self.assertLess(result['sent'],result['planned'])
        self.assertTrue(all(q['updateCells']['fields']=='userEnteredValue,note' for q in self.remote.writes[-1]['requests']))
        n=len(self.remote.writes);_,result=self.publish()
        self.assertEqual(result['sent'],0);self.assertEqual(n,len(self.remote.writes))
        self.assertEqual(self.remote.sheets[1]['data'],{(1,0):'Ручные данные'})
    def test_drift_marker_and_structure(self):
        gid,_=self.publish()
        cell=next(k for k,v in self.remote.cells[gid].items() if v.get('note'))
        self.remote.cells[gid][cell]['note']='external drift'
        _,result=self.publish();self.assertTrue(result['delta']);self.assertEqual(result['changed_rows'],1)
        self.store.add_transaction(CID,'two',DAY,Transaction(-100,'ARS','next',False),2)
        _,result=self.publish();self.assertFalse(result['delta'])
        self.remote.cells[gid][0,0]={'userEnteredValue':{'stringValue':'tampered'}}
        n=len(self.remote.writes)
        with self.assertRaises(gs.GoogleError):self.publish()
        self.assertEqual(n,len(self.remote.writes))
    def test_manual_and_ambiguous_response_invalidate(self):
        gid,_=self.publish()
        self.publish(False)
        _,result=self.publish();self.assertFalse(result['delta'])
        self.store.edit_transaction_by_key(CID,'one',Transaction(-100,'ARS','new label',False))
        self.remote.fail_after=True
        with self.assertRaises(gs.GoogleError):self.publish()
        _,result=self.publish();self.assertFalse(result['delta'])
    def test_format_changed_requires_full(self):
        gid,_=self.publish()
        original=visual.requests
        def altered(*args,**kwargs):
            body=original(*args,**kwargs)
            op=next(q['updateCells'] for q in body['requests'] if 'updateCells' in q)
            op['rows'][1]['values'][0]['userEnteredFormat']={'textFormat':{'bold':True}}
            return body
        with patch.object(visual,'requests',side_effect=altered):
            _,result=self.publish();self.assertFalse(result['delta'])

class Queue(unittest.TestCase):
    def test_wake_coalesced_and_race_safe(self):
        with patch.object(prod,'PENDING_SINCE',None),patch.object(prod,'PENDING_LATEST',None),patch.object(prod,'PENDING_COUNT',0),patch.object(prod.time,'monotonic',side_effect=[1,2]):
            prod.wake();prod.wake()
            self.assertEqual((prod.PENDING_SINCE,prod.PENDING_LATEST,prod.PENDING_COUNT),(1,2,2))
            prod.clear_idle_wake(1);self.assertEqual(prod.PENDING_COUNT,2)
            prod.clear_idle_wake(2);self.assertEqual((prod.PENDING_SINCE,prod.PENDING_LATEST,prod.PENDING_COUNT),(None,None,0))

if __name__=='__main__':unittest.main()
