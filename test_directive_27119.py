"""Directive lock, durable Google placement and diagnostic regression."""
import copy,unittest
from unittest.mock import patch,Mock
import mini_app,bot,google_menu as gm,google_sheets as gs,mini_diag as diag
import test_directive_27117 as fixtures
from finance_parser import Transaction

class DirectiveLock(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.Directive('test_access_requires_real_private_and_directive')
        self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.a,self.b,self.c,self.g=self.f.a,self.f.b,self.f.c,self.f.g
        self.api=self.f.api
        self.f.toggle()
    def lock(self,cid,on=True):return self.api(self.a,'directive_lock_set',cid,enabled=on)
    def test_independent_persistent_lock_and_allowed_work(self):
        self.assertFalse(self.api(self.b,'settings')['permissions']['settings_locked'])
        self.lock(self.b)
        self.assertTrue(self.api(self.b,'settings')['permissions']['settings_locked'])
        self.assertFalse(self.api(self.b,'settings')['permissions']['settings_editable'])
        self.assertTrue(self.api(self.a,'settings',self.b)['permissions']['settings_editable'])
        self.assertFalse(self.api(self.c,'settings')['permissions']['settings_locked'])
        for action,kw in [
            ('finance_mode',{'mode':'off'}),('module_set',{'module':'finance','enabled':False}),
            ('reminder_module_set',{'enabled':False}),('telegram_currency',{'currency':'ARS'}),
            ('currency_add',{'new_currency':'EUR'}),('category_save',{'name':'Test','keywords':'x'}),('category_delete',{'category':1}),('google_auto_native',{'lane':1,'enabled':False}),
            ('google_auto_selected',{'enabled':False,'id':'fake'}),('google_mode',{'mode':1,'enabled':False}),
            ('google_placement_set',{'lane':1,'position':'end'}),('google_disconnect',{}),
            ('menu_open',{'screen':'settings'}),('menu_click',{'label':'switch'}),('restore_apply',{}),
            ('directive_lock_set',{'enabled':False})]:
            with self.subTest(action=action),self.assertRaises(PermissionError):self.api(self.b,action,**kw)
        self.api(self.b,'mini_view_set',key='button_size',value='large')
        self.assertEqual(mini_app.view_settings(bot,self.b,self.b)['button_size'],'large')
        self.f.s.add_transaction(self.b,'row',bot.today(),Transaction(10,'ARS','test',False),1)
        self.assertEqual(len(self.api(self.b,'day')['rows']),1)
        self.api(self.a,'finance_mode',self.b,mode='silent')
        self.api(self.a,'google_auto_native',self.b,lane=1,enabled=False)
        self.assertEqual(bot.effective_finance_mode(self.b),'silent')
        self.assertFalse(gm.auto.native_enabled(bot,self.b,1))
        self.assertEqual(bot.chat_rules(self.b).get_setting(self.b,'mini_directive_lock'),'1')
        self.f.toggle(False)
        with self.assertRaises(PermissionError):self.api(self.a,'directive_lock_set',self.b,enabled=False)
        with self.assertRaises(PermissionError):self.api(self.b,'finance_mode',mode='visible')
        self.f.toggle()
        self.lock(self.b,False)
        self.assertEqual(bot.effective_finance_mode(self.b),'silent')
        self.api(self.b,'finance_mode',mode='visible')
    def test_group_owner_and_targeted_access(self):
        self.lock(self.g)
        for action,kwargs in [('role_set',{'user_id':str(self.c),'role':'admin'}),('group_entry_set',{'key':'telegram_input','value':False}),('finance_mode',{'mode':'off'}),('module_set',{'module':'finance','enabled':False})]:
            with self.subTest(action=action),self.assertRaises(PermissionError):self.api(self.b,action,self.g,**kwargs)
        self.api(self.a,'group_entry_set',self.g,key='telegram_input',value=False)
        self.assertFalse(bot.mini_group.flag(bot,self.g,'telegram_input'))
        self.assertTrue(self.api(self.b,'settings')['permissions']['settings_editable'])
    def test_forward_lock_checks_both_endpoints(self):
        self.lock(self.b);self.f.toggle(False)
        f=self.api(self.a,'form_begin',kind='forward')
        for source,target in [(self.a,self.b),(self.b,self.a)]:
            with self.assertRaises(PermissionError):
                self.api(self.a,'forward_set',source=source,target=target,kind='normal',enabled=True,form_expires=f['expires'],form_ticket=f['form_ticket'])
        self.f.toggle(True)
        self.api(self.a,'forward_set',source=self.a,target=self.b,kind='normal',enabled=True,form_expires=f['expires'],form_ticket=f['form_ticket'])
        self.assertTrue(bot.system_routes().get_route(self.a,self.b)['normal_enabled'])
    def test_placement_settings_bound_to_workbook(self):
        sid='A'*35
        with patch.object(gm,'target',return_value=sid):
            self.assertEqual(gm.sheet_position(bot,self.b,1,sid),{'position':'start'})
            self.api(self.b,'google_placement_set',lane=2,position='end')
            self.assertEqual(gm.sheet_position(bot,self.b,2,sid),{'position':'end'})
            client=Mock();client.call.return_value={'sheets':[{'properties':{'sheetId':0,'title':'Первый','index':0}}]}
            with patch.object(gs,'Client',return_value=client):
                self.assertEqual(self.api(self.b,'google_sheet_tabs',lane=1)['tabs'][0]['id'],0)
                self.api(self.b,'google_placement_set',lane=1,position='after',anchor=0)
                with self.assertRaises(ValueError):self.api(self.b,'google_placement_set',lane=1,position='after',anchor=8)
            self.assertEqual(gm.sheet_position(bot,self.b,1,sid),{'position':'after','anchor':0})
            self.assertEqual(gm.sheet_position(bot,self.b,1,'B'*35),{'position':'start'})
            self.assertEqual(gm.sheet_position(bot,self.c,1,sid),{'position':'start'})
    def test_pending_cabinet_not_locked_before_onboarding(self):
        uid=890019;self.api(uid,'bootstrap')
        with self.assertRaises(ValueError):self.lock(uid)
        self.api(uid,'onboarding_save',finance=True,reminder=False)
        self.lock(uid)

class Placement(unittest.TestCase):
    def test_only_new_sheets_are_positioned(self):
        c=gs.Client();sid='A'*35
        body={'requests':[{'addSheet':{'properties':{'sheetId':7,'title':'Report'}}},{'updateSheetProperties':{'properties':{'sheetId':3,'title':'Existing'},'fields':'title'}},{'addSheet':{'properties':{'sheetId':8,'title':'Report 2'}}}]}
        original=copy.deepcopy(body)
        c.sheet_placement=lambda sid:{'position':'start'}
        out=c.place_new_sheets(sid,body)
        self.assertEqual([out['requests'][i]['addSheet']['properties']['index'] for i in (0,2)],[0,1])
        self.assertEqual(out['requests'][1],body['requests'][1]);self.assertEqual(body,original)
        c.sheet_placement=lambda sid:{'position':'end'}
        self.assertEqual(c.place_new_sheets(sid,body),original)
        c.sheet_placement=lambda sid:{'position':'after','anchor':3}
        with patch.object(c,'call',return_value={'sheets':[{'properties':{'sheetId':3,'index':4}}]}):
            self.assertEqual(c.place_new_sheets(sid,body)['requests'][0]['addSheet']['properties']['index'],5)
        with patch.object(c,'call',return_value={'sheets':[]}):
            self.assertEqual(c.place_new_sheets(sid,body)['requests'][0]['addSheet']['properties']['index'],0)
        with patch.object(c,'call',side_effect=AssertionError('no metadata on existing updates')):
            self.assertEqual(c.place_new_sheets(sid,{'requests':[body['requests'][1]]}),{'requests':[body['requests'][1]]})
    def test_actual_request_gets_index(self):
        c=gs.Client();c.token='test';c.sheet_placement=lambda sid:{'position':'start'}
        request={'requests':[{'addSheet':{'properties':{'sheetId':77,'title':'Report'}}}]}
        with patch.object(gs,'_request',return_value={}) as call:
            c.call('A'*35,':batchUpdate',request)
            import json
            self.assertEqual(json.loads(call.call_args.args[1])['requests'][0]['addSheet']['properties']['index'],0)
    def test_diag_success_grouping_and_failure_visible(self):
        key='sql'
        with patch.object(diag,'WINDOWS',{}),patch.object(diag,'mode',return_value='SMART'),patch.object(diag.time,'monotonic',side_effect=[0,1,31,32]),patch.object(diag.LOG,'info') as info,patch.object(diag.LOG,'warning') as warn:
            diag.sample(key,95);diag.sample(key,96);diag.sample(key,4);diag.sample(key,12,True)
        self.assertTrue(any('slow summary' in args.args[0] for args in info.call_args_list))
        self.assertTrue(any('failed=1' in args.args[0] for args in warn.call_args_list))
        self.assertEqual(warn.call_count,1)
        self.assertGreaterEqual(diag.status()['samples'][key]['failed'],1)

if __name__=='__main__':unittest.main()
