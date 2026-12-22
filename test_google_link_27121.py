"""Link-only binding: signed cabinet selection, explicit consent and owner-style verification."""
import unittest
from unittest.mock import Mock, patch
import bot
import google_menu as gm
import google_sheets as gs
import mini_app
import test_directive_27117 as fixtures

class LinkOnly(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.Directive();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.a,self.b,self.c,self.group=self.f.a,self.f.b,self.f.c,self.f.g
        self.api=self.f.api;self.f.toggle()
        self.f.stack.enter_context(patch.object(gs,'service_email',return_value='test@example.invalid'))
        self.client=self.f.stack.enter_context(patch.object(gs,'Client',return_value=Mock()))
        self.sid='test_workbook_'+('x'*24)
    def finish(self,actor,cid,proof,**extra):
        form=self.api(actor,'form_begin',cid,kind='dates')
        return self.api(actor,'google_connect_finish',cid,form_expires=form['expires'],form_ticket=form['form_ticket'],**proof,**extra)
    def test_link_only_and_consent(self):
        proof=self.api(self.a,'google_connect_begin',self.b,lane=0)
        self.assertNotIn('code',proof)
        url='https://docs.google.com/spreadsheets/d/'+self.sid+'/edit#gid=123'
        with self.assertRaises(ValueError):self.finish(self.a,self.b,proof,link=url)
        with self.assertRaises(ValueError):self.finish(self.a,self.b,proof,link=url,consent=False)
        self.client.return_value.verify.assert_not_called()
        self.finish(self.a,self.b,proof,link=url,consent=True)
        self.client.return_value.verify.assert_called_once_with(self.sid)
        self.assertEqual([gm.target(bot,self.b,n) for n in (1,2)],[self.sid]*2)
        self.assertEqual(gm.target(bot,self.a,1),gs.owner_target(1))
        self.assertEqual(gm.target(bot,self.c,1),'')
    def test_retry_after_google_error_no_new_code(self):
        proof=self.api(self.b,'google_connect_begin',self.b,lane=1)
        self.client.return_value.verify.side_effect=gs.GoogleError('no editor')
        with self.assertRaises(gs.GoogleError):self.finish(self.b,self.b,proof,link=self.sid,consent=True)
        self.assertEqual(gm.target(bot,self.b,1),'')
        self.client.return_value.verify.side_effect=None
        self.finish(self.b,self.b,proof,link=self.sid,consent=True)
        self.assertEqual(gm.target(bot,self.b,1),self.sid)
    def test_claimed_file_rejected_before_verification(self):
        proof=self.api(self.b,'google_connect_begin',self.b,lane=0)
        self.finish(self.b,self.b,proof,link=self.sid,consent=True)
        other=self.api(self.c,'google_connect_begin',self.c,lane=0)
        self.client.return_value.verify.reset_mock()
        with self.assertRaises(gs.GoogleError):self.finish(self.c,self.c,other,link=self.sid,consent=True)
        with self.assertRaises(gs.GoogleError):self.finish(self.c,self.c,other,link=gs.owner_target(1),consent=True)
        with self.assertRaises(gs.GoogleError):self.finish(self.c,self.c,other,link='https://example.net/sheet',consent=True)
        self.client.return_value.verify.assert_not_called()
    def test_stale_or_wrong_actor_after_module_revocation(self):
        proof=self.api(self.a,'google_connect_begin',self.b,lane=1)
        with self.assertRaises(ValueError):self.finish(self.b,self.b,proof,link=self.sid,consent=True)
        with self.assertRaises(ValueError):self.finish(self.a,self.b,{**proof,'expires':0},link=self.sid,consent=True)
        self.api(self.a,'module_policy_set',self.b,module='google',enabled=False)
        with self.assertRaises(PermissionError):self.finish(self.a,self.b,proof,link=self.sid,consent=True)
        self.client.return_value.verify.assert_not_called()

class AtomicGoogleCheck(unittest.TestCase):
    def test_owner_style_does_not_modify_existing_worksheets(self):
        sid='test_workbook_'+('x'*24)
        c=gs.Client()
        metadata={'sheets':[{'properties':{'sheetId':37,'title':'Existing financial data'}}]}
        with patch.object(c,'call',side_effect=[metadata,{'replies':[{},{}]}]) as call, patch.object(gs.secrets,'randbelow',return_value=99):
            c.verify(sid)
        self.assertEqual(call.call_count,2)
        self.assertEqual(call.call_args_list[0].args,(sid,'?fields=sheets.properties(sheetId,title)'))
        requests=call.call_args_list[1].args[2]['requests']
        self.assertEqual(len(requests),2)
        self.assertEqual(requests[0]['addSheet']['properties']['sheetId'],100)
        self.assertEqual(requests[1],{'deleteSheet':{'sheetId':100}})
if __name__=='__main__':unittest.main()
