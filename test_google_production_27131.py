"""Rollover, isolation and compatibility regressions for the accounting workbook."""
from unittest.mock import patch
from test_google_production_27129 import Config, Protection
from test_google_live_2724 import CID,SID
import bot
import google_production as prod
import google_menu as gm
import google_selected as selected
from finance_parser import Transaction
from google_weekly import snapshot

def rule(kind='thu',style=0):
    return {'enabled':True,'kind':kind,'style':style,'week_start':0,'week_end':1,'revision':'test'}

class Rollover(Protection):
    def test_new_period_same_style_same_gids_no_manual_writes(self):
        self.store.add_transaction(CID,'previous','2026-12-24',Transaction(15000,'ARS','income',False),0)
        first=prod.recurring_report(rule(),'2026-12-25')
        second=prod.recurring_report(rule(),'2026-12-31')
        self.assertEqual((first['start'],first['end']),('2026-12-24','2026-12-30'))
        self.assertEqual((second['start'],second['end']),('2026-12-31','2027-01-06'))
        link1=self.manual(first,self.client({'position':'start'}))
        link2=self.manual(second,self.client({'position':'start'}))
        self.assertNotEqual(link1,link2)
        self.assertEqual(self.manual(second),link2)
        self.assertEqual(len(self.remote.sheets),3)
        self.assertEqual(self.remote.sheets[1]['data'],{(1,0):'Ручные данные'})
        self.assertEqual(snapshot(self.store,CID,second['start'],second['end'])[1]['ARS'],149)
    def test_custom_week_and_month(self):
        week=prod.recurring_report(rule('weekday',20),'2026-12-28')
        self.assertEqual((week['start'],week['end'],week['style']),('2026-12-28','2026-12-29',20))
        month=prod.recurring_report(rule('month'),'2027-02-01')
        self.assertEqual((month['start'],month['end']),('2027-02-01','2027-02-28'))

class Rules(Config):
    def test_independent_fixed_and_recurrent(self):
        fixed=prod.api(bot,CID,CID,'google_auto_selected',{'lane':2,'enabled':True,'kind':'thu','report_day':'2026-12-25','style':0})
        r=prod.api(bot,CID,CID,'google_auto_selected',{'lane':2,'recurring':True,'enabled':True,'kind':'thu','style':20})
        self.assertTrue(r['recurring']['enabled'])
        self.assertEqual(prod.load(bot,CID,SID)['reports'][0]['id'],fixed['auto_report']['id'])
        self.assertEqual(prod.load(bot,CID,SID)['recurring']['style'],20)
        with patch.object(bot,'today',return_value='2026-12-31'):
            self.assertEqual(prod.view(bot,CID,CID)['recurring']['start'],'2026-12-31')
            self.assertEqual(prod.view(bot,CID,CID)['auto_reports'][0]['start'],'2026-12-24')
        gm.auto.set_mode(bot,CID,2,False);gm.auto.set_mode(bot,CID,2,True)
        self.assertFalse(prod.load(bot,CID,SID)['recurring']['enabled'])
    def test_scheduler_rolls_over_without_ledger_change(self):
        r=prod.api(bot,CID,CID,'google_auto_selected',{'lane':2,'recurring':True,'enabled':True,'kind':'thu','style':0})
        seen=[]
        class InlineThread:
            def __init__(self,target,**kw):self.target=target
            def start(self):self.target()
        with patch.object(prod,'publish',side_effect=lambda b,c,s,report,record:seen.append(report['start']) or 'https://example.invalid'),patch.object(prod.threading,'Thread',InlineThread),patch.object(selected,'signature',return_value=('unchanged',)),patch.object(prod,'capacity_available',return_value=True):
            with patch.object(bot,'today',return_value='2026-12-25'):prod.schedule(bot);prod.schedule(bot)
            with patch.object(bot,'today',return_value='2026-12-31'):prod.schedule(bot);prod.schedule(bot)
        self.assertEqual(seen,['2026-12-24','2026-12-31'])

class DurableRule(__import__('unittest').TestCase):
    def test_new_rule_and_journal_survive_cold_restore(self):
        import tempfile, shutil, json, gzip
        from pathlib import Path
        from storage import Storage
        from forwarding_sql import ForwardStore
        from mega_backup import MegaSnapshots
        from mega_restore_v275 import restore_from_mega
        from test_mega_cmd_2713 import FakeCMD
        from mini_app import restore_cloud_checkpoint
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cloud=root/'cloud';cloud.mkdir();db=root/'db';fake=FakeCMD(cloud)
            try:
                def mega():
                    m=MegaSnapshots(db,environ={'MEGA_ENABLED':'1','MEGA_TRANSPORT':'megacmd','MEGA_BACKUP_DIR_mini':'test','MEGA_EMAIL':'test','MEGA_PASSWORD':'test'});m._rc=fake;m._rclone_env=fake.env;return m
                m=mega();store=Storage(db);rules=ForwardStore(db,CID)
                store.add_transaction(CID,'base','2026-12-25',Transaction(500,'ARS','before',False),1)
                with rules.connection(CID) as fd:prod._write(fd,prod.blank(SID))
                m.snapshot()
                config=prod.blank(SID);config['recurring']=rule('thu',20)
                with rules.connection(CID) as fd:prod._write(fd,config)
                m.flush_critical_once()
                src=root/'source.zip';src.write_bytes(b'fixture')
                with patch.object(bot,'MEGA',m):restore_cloud_checkpoint(bot,'a'*32,'01-prepared',{'source':CID,'target':CID},[(src,'source.zip')])
                remote=cloud/'test'/'manual_restore_v1'/('a'*32)
                self.assertEqual((remote/'source.zip').read_bytes(),b'fixture')
                with gzip.open(remote/'01-prepared.json.gz','rt') as f:self.assertEqual(json.load(f)['phase'],'01-prepared')
                shutil.rmtree(db);result=restore_from_mega(mega())
                self.assertTrue(result['count'])
                self.assertEqual(json.loads(ForwardStore(db,CID).get_setting(CID,prod.KEY))['recurring'],config['recurring'])
                self.assertTrue(Storage(db).transaction_by_key(CID,'base'))
            finally:fake.close()
