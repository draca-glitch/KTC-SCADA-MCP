"""The alarm list and the alarm history: read from the portal's main page, which is a form."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ktc_scada import client, server  # noqa: E402
from ktc_scada.client import KTC, KTCError  # noqa: E402
from stub_alarms import ACTIVE, ALARMS, HISTORY, PANEL, delta  # noqa: E402
from stub_portal import CUSTOMER, PASSWORD, USER, StubPortal  # noqa: E402

PLACE = 'Brf Exempel / Värmecentral'
KVITT = 'Larmet är aktivt i anläggningen och kvitterat på DHC-nivå'
AKTIVT = 'Larmet är aktivt i anläggningen och ej kvitterat på DHC-nivå'
LIST = [
    {'status': KVITT, 'acknowledged': True, 'priority': 'B-Larm', 'system': PLACE, 'tag': 'Brf Exempel-VC-FV1-GT1',
     'text': 'Givarfelslarm', 'raised': '2026-12-09 11:20:05', 'forwarding': 'Förmedling lyckad'},
    {'status': AKTIVT, 'acknowledged': False, 'priority': 'B-Larm', 'system': PLACE, 'tag': 'Brf Exempel-VC-FV1-GT2',
     'text': 'Givarfelslarm', 'raised': '2026-12-09 11:20:05', 'forwarding': 'Förmedling lyckad'},
    {'status': AKTIVT, 'acknowledged': False, 'priority': 'A-Larm', 'system': PLACE, 'tag': 'Brf Exempel-VC-VV1-GT1-',
     'text': 'Låg temp & "larm" <1>', 'raised': '2026-12-09 10:51:12', 'forwarding': 'Förmedling lyckad'},
]


class Base(unittest.TestCase):
    def setUp(self):
        self.stub = StubPortal()
        self.addCleanup(self.stub.close)
        self.desk = self.stub.desk
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {'HOME': self.tmp.name, 'KTC_URL': self.stub.url, 'KTC_CUSTOMER': CUSTOMER, 'KTC_USER': USER,
               'KTC_PASSWORD': PASSWORD, 'KTC_POLL': '0.01', 'KTC_WAIT': '0.3', 'KTC_SETTLE': '0.05'}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        server.reset()
        self.addCleanup(server.reset)

    def ktc(self):
        k = KTC()
        self.addCleanup(k.logout)
        return k


class AlarmListTest(Base):
    def test_the_alarm_list_as_the_portal_shows_it(self):
        out = self.ktc().alarms()
        self.assertEqual(out['alarms'], LIST)
        self.assertEqual((out['history'], out['complete']), (False, True))
        self.assertRegex(out['read_at'], r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$')

    def test_reading_presses_none_of_the_buttons_of_the_page(self):
        k = self.ktc()
        k.alarms()
        k.alarms(history=True)
        self.assertEqual(self.desk.pressed, [])
        self.assertEqual(self.stub.methods().count('WriteAlarmAck'), 0)

    def test_the_form_goes_back_whole(self):
        self.ktc().alarms()
        form = self.desk.posts[0]
        self.assertEqual(form['__SCRIPTMGR'], f'{PANEL}|{PANEL.replace("$", "_")}')
        self.assertEqual(form['__HFD_PORTALPOSTBACKARGS'], f'PortalModuleGroup_Id=2,PortalModule_Id={ALARMS}')
        self.assertEqual((form[ACTIVE], form['x$tbNodeSearch'], form['__EVENTARGUMENT']), ('18', '', ''))
        self.assertTrue(any(n.endswith('$txtNote') for n in form))

    def test_a_list_without_alarms(self):
        self.desk.alarms = []
        out = self.ktc().alarms()
        self.assertEqual((out['alarms'], out['complete']), ([], True))

    def test_the_list_already_open_is_read_without_a_switch(self):
        k = self.ktc()
        k.alarms()
        self.desk.alarms[1]['state'] = 'acked'
        out = k.alarms()
        self.assertEqual(self.desk.switches, 1)
        self.assertEqual([a['acknowledged'] for a in out['alarms']], [True, True, False])

    def test_more_alarms_than_one_page(self):
        self.desk.alarms = [dict(self.desk.alarms[n % 3], id=7100 + n, tag=f'Brf Exempel-VC-X{n}') for n in range(23)]
        out = self.ktc().alarms()
        self.assertEqual([a['tag'] for a in out['alarms']], [f'Brf Exempel-VC-X{n}' for n in range(23)])
        self.assertEqual((out['complete'], self.desk.turns), (True, 2))


class HistoryTest(Base):
    def test_the_history_over_its_pages(self):
        out = self.ktc().alarms(history=True)
        self.assertEqual(len(out['alarms']), 12)
        self.assertEqual(out['alarms'][0], {'priority': 'A-Larm', 'system': PLACE, 'tag': 'Brf Exempel-V-TF1 Driftlarm', 'text': 'Larm',
                                            'raised': '2026-11-20 08:00:00', 'returned': '2026-11-21 09:00:30'})
        self.assertEqual(out['alarms'][11]['tag'], 'Brf Exempel-V-TF12 Driftlarm')
        self.assertEqual(out['alarms'][1]['system'], 'Brf Exempel / Ventilation')
        self.assertEqual((out['history'], out['complete'], self.desk.turns), (True, True, 1))

    def test_a_limit_stops_the_reading(self):
        out = self.ktc().alarms(history=True, limit=4)
        self.assertEqual((len(out['alarms']), out['complete'], self.desk.turns), (4, False, 0))
        out = self.ktc().alarms(history=True, limit=10)
        self.assertEqual((len(out['alarms']), out['complete'], self.desk.turns), (10, False, 0))

    def test_one_list_after_the_other_in_one_session(self):
        k = self.ktc()
        self.assertEqual(len(k.alarms(history=True)['alarms']), 12)
        self.assertEqual(k.alarms()['alarms'], LIST)
        self.assertEqual(len(k.alarms(history=True)['alarms']), 12)
        self.assertEqual(self.stub.form_posts, 1)

    def test_a_pager_without_an_end_stops_at_the_limit(self):
        self.desk.endless = True
        out = self.ktc().alarms(history=True, limit=35)
        self.assertEqual((len(out['alarms']), out['complete'], self.desk.turns), (35, False, 3))
        self.assertEqual(len(self.ktc().alarms(history=True, limit=10 ** 9)['alarms']), client.MAX_ALARMS)

    def test_a_pager_that_does_not_move_ends_the_reading(self):
        self.desk.stuck = True
        out = self.ktc().alarms(history=True)
        self.assertEqual((len(out['alarms']), out['complete'], self.desk.turns), (12, False, 2))

    def test_a_limit_that_is_no_number(self):
        for limit in (0, -3, 'many', None, 2.5, True):
            with self.subTest(limit):
                with self.assertRaisesRegex(KTCError, 'limit'):
                    self.ktc().alarms(limit=limit)


class TroubleTest(Base):
    def test_a_session_the_portal_dropped_is_opened_again(self):
        k = self.ktc()
        k.alarms()
        self.stub.sessions.clear()
        self.assertEqual(k.alarms()['alarms'], LIST)
        self.assertEqual(self.stub.form_posts, 2)

    def test_a_session_dropped_between_the_page_and_the_switch(self):
        k = self.ktc()
        k.whoami()
        self.desk.spoil = ['login']
        self.assertEqual(k.alarms()['alarms'], LIST)
        self.assertEqual(self.stub.form_posts, 2)

    def test_an_error_of_the_portal_is_told(self):
        self.desk.spoil = ['error']
        with self.assertRaisesRegex(KTCError, r'the portal answered with an error: System\.Web\.HttpException \(0x80004005\): Det gick inte\.$'):
            self.ktc().alarms()

    def test_an_answer_that_is_no_partial_page(self):
        for mode, told in (('garbage', 'did not answer with a part of its page'), ('no_panel', 'did not send the alarm list back')):
            with self.subTest(mode):
                self.desk.spoil = [mode]
                with self.assertRaisesRegex(KTCError, told):
                    self.ktc().alarms()

    def test_a_portal_without_the_alarm_modules(self):
        del self.desk.names['Manodo.Scada.AlarmHistory']
        k = self.ktc()
        self.assertEqual(k.alarms()['alarms'], LIST)
        with self.assertRaisesRegex(KTCError, 'offers no alarm history to this login'):
            k.alarms(history=True)

    def test_pictures_are_still_read_after_the_alarm_list(self):
        k = self.ktc()
        k.alarms()
        self.assertGreater(len(k.systems()), 1)
        self.assertIn('active_unacknowledged', k.alarm_counts())


class PartsTest(unittest.TestCase):
    def test_the_parts_of_a_partial_answer(self):
        text = delta([('updatePanel', 'p1', 'a|b|c ö'), ('hiddenField', '__VIEWSTATE', ''), ('scriptBlock', 'x', '3|a|b|')])
        self.assertEqual(client.parse_delta(text), [('updatePanel', 'p1', 'a|b|c ö'), ('hiddenField', '__VIEWSTATE', ''),
                                                    ('scriptBlock', 'x', '3|a|b|')])

    def test_what_is_no_partial_answer(self):
        for text in ('', '<html></html>', '12|updatePanel|p1|short|', 'x|y|z|', '5|updatePanel|p1|12345'):
            with self.subTest(text):
                with self.assertRaises(KTCError):
                    client.parse_delta(text)

    def test_a_grid_inside_another_part_of_the_page_does_not_count(self):
        row = '<table><tbody><tr class="rgRow"><td>{}</td><td>t</td><td>2026-01-01 00:00:00</td></tr></tbody></table>'
        page = f'<div id="other">{row.format("fel")}</div><span id="grp">{row.format("rätt")}</span>'
        self.assertEqual([r['tag'] for r in client.parse_alarm_grid(page, within='grp')['rows']], ['rätt'])
        self.assertEqual(len(client.parse_alarm_grid(page)['rows']), 2)


class ToolTest(Base):
    def tool(self, name, **args):
        res = server.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}})
        text = res['content'][0]['text']
        return text if res.get('isError') else json.loads(text)

    def test_the_alarm_list_as_a_tool(self):
        self.assertEqual(self.tool('ktc_alarm_list')['alarms'], LIST)
        out = self.tool('ktc_alarm_list', history=True, limit=3)
        self.assertEqual((len(out['alarms']), out['history'], out['complete']), (3, True, False))
        self.assertRegex(self.tool('ktc_alarm_list', limit='x'), 'KTC error: .*limit')

    def test_the_tool_only_reads(self):
        tools = {t['name']: t for t in server.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})['tools']}
        self.assertTrue(tools['ktc_alarm_list']['annotations']['readOnlyHint'])
        self.assertEqual(set(tools['ktc_alarm_list']['inputSchema']['properties']), {'history', 'limit'})


class CommandLineTest(Base):
    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = client.main(list(argv))
        return code, out.getvalue()

    def test_the_alarm_list_beside_the_counters(self):
        code, out = self.run_cli('alarm-list')
        self.assertEqual((code or 0, json.loads(out)['alarms']), (0, LIST))
        code, out = self.run_cli('alarm-list', '--history', '--limit', '2')
        self.assertEqual(len(json.loads(out)['alarms']), 2)
        code, out = self.run_cli('alarms')
        self.assertIn('active_unacknowledged', json.loads(out))


if __name__ == '__main__':
    unittest.main()
