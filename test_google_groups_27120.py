import unittest
from unittest.mock import Mock,patch
import bot,mini_app as m,google_menu as g,google_sheets as gs,google_selected,google_auto
import test_directive_27117 as fixtures
from tenant_auth import set_group_role

class GoogleGroups(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.Directive();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.a,self.b,self.c,self.group=self.f.a,self.f.b,self.f.c,self.f.g
        self.api=self.f.api;self.f.toggle()
        self.email=self.f.stack.enter_context(patch.object(gs,'service_email',return_value='test@example.invalid'))
        self.client=self.f.stack.enter_context(patch.object(gs,'Client',return_value=Mock()))
        self.one='one_sheet_'+('a'*24);self.two='two_sheet_'+('b'*24);self.three='three_sheet_'+('c'*24)
    def sign(self,actor,cid,action,**kw):
        form=self.api(actor,'form_begin',cid,kind='dates')
        return self.api(actor,action,cid,form_expires=form['expires'],form_ticket=form['form_ticket'],**kw)
    def connect(self,actor,cid,lane,sid):
        proof=self.api(actor,'google_connect_begin',cid,lane=lane)
        return self.sign(actor,cid,'google_connect_finish',**proof,consent=True,link=sid)
    def test_directive_connect_and_personal_no_binding(self):
        d=self.api(self.a,'google',self.b)
        self.assertTrue(d['connection']['can_bind']);self.assertTrue(d['managed'])
        self.assertEqual(d['links'],[])
        self.connect(self.a,self.b,0,self.one)
        self.client.return_value.verify.assert_called_once_with(self.one)
        self.assertEqual([g.target(bot,self.b,n) for n in (1,2)],[self.one,self.one])
        self.connect(self.b,self.b,2,self.two)
        self.assertEqual(g.target(bot,self.b,1),self.one);self.assertEqual(g.target(bot,self.b,2),self.two)
        self.assertEqual(g.target(bot,self.c,1),'')
        self.sign(self.a,self.b,'google_disconnect',lane=1)
        self.assertEqual(g.target(bot,self.b,1),'');self.assertEqual(g.target(bot,self.b,2),self.two)
        with self.assertRaises(gs.GoogleError):self.connect(self.c,self.c,1,self.one)
    def test_group_access_separate_and_owner_fixed(self):
        d=self.api(self.b,'google',self.group)
        self.assertTrue(d['connection']['group']);self.assertFalse(d['tech_allowed'])
        self.connect(self.b,self.group,1,self.one)
        self.connect(self.a,self.group,2,self.two)
        self.assertEqual(g.target(bot,self.group,1),self.one)
        self.assertEqual(g.target(bot,self.b,1),'')
        with self.assertRaises(gs.GoogleError):self.connect(self.b,self.b,1,self.one)
        with self.assertRaises(PermissionError):self.api(self.a,'google_connect_begin',self.a,lane=1)
        with self.assertRaises(PermissionError):self.api(self.b,'google_mode',self.group,mode=3,enabled=True)
        self.assertTrue(google_auto.own_scope(bot,self.group));self.assertTrue(google_selected.allowed(bot,self.group))
        self.api(self.b,'google_auto_native',self.group,lane=1,enabled=False)
        self.assertFalse(google_auto.native_enabled(bot,self.group,1))
        self.assertTrue(google_auto.native_enabled(bot,self.b,1))
    def test_legacy_fallback_technical_destination(self):
        bot.tenant_rules(self.b).set_setting(self.b,g.KEY,self.one)
        self.assertEqual(g.target(bot,self.b,2),self.one)
        self.connect(self.b,self.b,1,self.two)
        self.assertEqual(g.target(bot,self.b,1),self.two)
        self.assertEqual(g.technical_target(bot,self.b),self.one)
        self.sign(self.b,self.b,'google_disconnect',lane=2)
        self.assertEqual(g.target(bot,self.b,2),'')
    def test_signed_for_actor_target_lane_and_previous(self):
        proof=self.api(self.a,'google_connect_begin',self.b,lane=1)
        for actor,cid,lane in [(self.a,self.c,1),(self.b,self.b,1),(self.a,self.b,2)]:
            with self.assertRaises(ValueError):self.sign(actor,cid,'google_connect_finish',**{**proof,'lane':lane},consent=True,link=self.one)
        self.connect(self.b,self.b,2,self.two)
        with self.assertRaises(ValueError):self.sign(self.a,self.b,'google_connect_finish',**proof,consent=True,link=self.one)
    def test_lock_initial_only(self):
        self.api(self.a,'directive_lock_set',self.b,enabled=True)
        self.connect(self.b,self.b,1,self.one)
        with self.assertRaises(PermissionError):self.api(self.b,'google_connect_begin',self.b,lane=1)
        with self.assertRaises(PermissionError):self.sign(self.b,self.b,'google_disconnect',lane=1)
        self.connect(self.b,self.b,2,self.two)
        self.connect(self.a,self.b,1,self.three)
    def test_group_roles_and_disabled(self):
        from tenant_auth import set_group_role
        r=bot.chat_rules(self.group)
        # explicit assignment via storage; actual authorizer rechecks the same role
        set_group_role(r,self.group,self.c,'operator')
        self.assertFalse(self.api(self.c,'scope_context',self.group)['permissions']['google'])
        self.api(self.b,'google_group_policy',self.group,key='view',enabled=True)
        self.assertTrue(self.api(self.c,'google',self.group)['connection']['group'])
        with self.assertRaises(PermissionError):self.api(self.c,'google_report',self.group,kind='today')
        with self.assertRaises(PermissionError):self.api(self.c,'google_connect_begin',self.group,lane=1)
        self.api(self.b,'google_group_policy',self.group,key='report',enabled=True)
        self.assertTrue(self.api(self.c,'google',self.group)['google_report'])
        self.connect(self.b,self.group,2,self.two)
        rec=self.api(self.b,'google_auto_selected',self.group,lane=2,kind='thu',report_day='2026-12-19',style=20,enabled=True)['auto_report']
        entry=next(x for x in google_selected.entries(bot,self.group) if x['id']==rec['id'])
        guard=google_selected.guard_for(bot,self.group,entry);guard()
        def publish(b,cid,sid,spec,check):
            self.assertEqual((cid,sid),(self.group,self.two));check()
            return 'https://docs.google.com/spreadsheets/d/'+sid+'/edit#gid=1'
        with patch.object(google_selected,'publish',side_effect=publish):
            self.assertIn(self.two,self.sign(self.c,self.group,'google_period',kind='thu',report_day='2026-12-19',style=20)['url'])
        self.api(self.a,'module_policy_set',self.group,module='google',enabled=False)
        with self.assertRaises(PermissionError):self.api(self.c,'google',self.group)
        with self.assertRaises(gs.GoogleError):guard()
    def test_active_jobs_and_no_verification_commit(self):
        self.connect(self.b,self.b,1,self.one)
        proof=self.api(self.b,'google_connect_begin',self.b,lane=1)
        self.client.return_value.verify.side_effect=gs.GoogleError('no editor')
        with self.assertRaises(gs.GoogleError):self.sign(self.b,self.b,'google_connect_finish',**proof,consent=True,link=self.two)
        self.assertEqual(g.target(bot,self.b,1),self.one)
        self.client.return_value.verify.side_effect=None
        google_auto.RUNNING.add((self.b,'all'))
        try:
            with self.assertRaises(gs.GoogleError):self.sign(self.b,self.b,'google_connect_finish',**proof,consent=True,link=self.two)
        finally:google_auto.RUNNING.discard((self.b,'all'))
        self.assertEqual(g.target(bot,self.b,1),self.one)
        self.sign(self.b,self.b,'google_connect_finish',**proof,consent=True,link=self.two)

if __name__=='__main__':unittest.main()
