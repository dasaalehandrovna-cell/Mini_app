import unittest
from unittest.mock import Mock, patch
from finance_business import parse_financial_message, finance_input_issue, encode_saved_finance, parse_saved_finance
from finance_parser import Transaction
from test_forward_finance_27125 import IndependentFinance, SRC,DST,MID,DAY,KEY
from test_google_production_27129 import Config
from test_google_live_2724 import CID,SID
import bot, google_production as prod, google_selected as selected

class Parser(unittest.TestCase):
    def test_review_contact_quantity_currency(self):
        for text in ('+54 9 11 5555-1234','телефон 1155551234','Calle 400','2 кг','2 кг 3000 ARS','https://example.invalid/123'):
            with self.subTest(text=text):
                self.assertTrue(finance_input_issue(text,parse_financial_message(text)))
        self.assertEqual(parse_financial_message('100 EURope')[0].currency,'ARS')
        zero='0: ост 280.000+19.000+940=299.940+200.000=499.940-524.737=-24.797'
        self.assertEqual(parse_financial_message(zero)[0].amount_minor,0)
        self.assertFalse(finance_input_issue(zero,parse_financial_message(zero)))
        self.assertFalse(finance_input_issue('100 ARS телефон +54 9 11 5555-1234',parse_financial_message('100 ARS телефон +54 9 11 5555-1234')))
    def test_payload_preserves_exact_content(self):
        txs=(Transaction(-10000,'ARS','; -50.00 USD другое\n+1.00 ARS',False),Transaction(0,'USD','zero',False))
        self.assertEqual(parse_saved_finance(encode_saved_finance(txs)),txs)
    def test_legacy_invalid_payload_rejected(self):
        with self.assertRaises(ValueError):parse_saved_finance('/finance-v2 [{"amount_minor":true}]')

class Delivery(IndependentFinance):
    def test_no_second_parse(self):
        tx=Transaction(-10000,'ARS','details; -50.00 USD другое',False)
        self.eng.deliver(self.msg,self.r,[tx],DAY)
        rows=self.fin.source_event_rows(DST,KEY)
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['note'],tx.note)
    def test_normal_reservation_confirmed(self):
        r={**self.r,'finance_enabled':0,'normal_enabled':1}
        self.confirm.return_value=False
        with self.assertRaises(RuntimeError):self.eng.schedule(self.msg,(),DAY,routes=[r])
        self.tg.call.assert_not_called()
        self.assertEqual(self.rules.delivery(SRC,MID,DST)['status'],'queued')
        self.confirm.return_value=True
        self.eng.normal_route_active=lambda *_:False
        self.eng.recover_queued();self.tg.call.assert_not_called()
        self.eng.normal_route_active=lambda *_:True
        self.tg.call.side_effect=None;self.tg.call.return_value={'message_id':511}
        self.eng.recover_queued();self.assertEqual(self.tg.call.call_count,1)
    def test_route_changes_after_claim(self):
        r={**self.r,'finance_enabled':0,'normal_enabled':1}
        self.rules.reserve_batch(SRC,MID,[r],day=DAY)
        def confirm(*_):
            self.eng.normal_route_active=lambda *_:False
            return True
        self.eng.confirm=confirm
        self.eng.deliver(self.msg,r,(),DAY)
        self.tg.call.assert_not_called()
        self.assertEqual(self.rules.delivery(SRC,MID,DST)['status'],'queued')

class Google(Config):
    def test_missed_weeks_and_duplicate_subscriptions(self):
        class Inline:
            def __init__(self,target,**_):self.target=target
            def start(self):self.target()
        with patch.object(bot,'today',return_value='2026-12-25'):
            prod.api(bot,CID,CID,'google_auto_selected',{'lane':2,'recurring':True,'enabled':True,'kind':'thu','style':0})
            prod.api(bot,CID,CID,'google_auto_selected',{'lane':2,'enabled':True,'kind':'thu','report_day':'2026-12-25','style':0})
        seen=[]
        with patch.object(prod,'publish',side_effect=lambda b,c,s,r,record:seen.append(r['start']) or 'https://example.invalid'),patch.object(prod.threading,'Thread',Inline),patch.object(selected,'signature',return_value=('unchanged',)),patch.object(prod,'capacity_available',return_value=True),patch.object(bot,'today',return_value='2027-01-14'):
            for i in range(9):prod.schedule(bot)
        self.assertEqual(seen,['2026-12-24','2026-12-31','2027-01-07','2027-01-14'])
        self.assertEqual(prod.load(bot,CID,SID)['recurring']['completed_start'],'2027-01-14')
