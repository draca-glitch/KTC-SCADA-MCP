"""Components, block dialogs, setting a value and acknowledging an alarm, against the stub portal."""
import contextlib
import io
import dataclasses
import json
import os
import stat
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ktc_scada import client  # noqa: E402
from ktc_scada.client import KTCError, KTCUnconfirmed  # noqa: E402
from stub_portal import switch_writes  # noqa: E402
from test_client import Base  # noqa: E402

VC, GT1 = 'Värmecentral', 'VV1-GT1'


class WritesOn(Base):
    writes = '1'

    def setUp(self):
        super().setUp()
        os.environ.update(KTC_VERIFY='0.2')
        switch_writes(self.tmp.name, self.writes)
        self.audit = os.path.join(self.tmp.name, '.local', 'state', 'ktc-scada', 'writes.jsonl')

    def log(self):
        with open(self.audit, encoding='utf-8') as fh:
            return [json.loads(line) for line in fh]

    def sent(self, method):
        return [args for _, m, args in self.stub.calls if m == method]


class MenuParsingTest(unittest.TestCase):
    def test_blocks_and_acknowledgements(self):
        menu = client.parse_symbol_menu('---;SUB_CHART,Givarfelslarm:BLOCK$AV Givarfel,Regulator:BLOCK$RC,;SCRIPT,Hantera  skript:'
                                        'SCR_COM$Manage$9002$180,;ASSIGNED_SCRIPT,,---;ALARM_ACK,Regleravvikelse  Kvittera:ALARMACK$4380$3001')
        self.assertEqual(menu['blocks'], [{'label': 'Givarfelslarm', 'block': 'AV Givarfel'}, {'label': 'Regulator', 'block': 'RC'}])
        self.assertEqual(menu['acks'], [{'label': 'Regleravvikelse Kvittera', 'component_id': 4380, 'var_id': 3001}])

    def test_a_symbol_without_blocks(self):
        menu = client.parse_symbol_menu('---;SUB_CHART,(Det finns inga funktionsblock kopplade till den här komponenten.):,;SCRIPT,'
                                        'Hantera  skript:SCR_COM$Manage$9002$132,;ASSIGNED_SCRIPT,')
        self.assertEqual(menu, {'blocks': [], 'acks': []})

    def test_the_writable_fields_of_a_dialog(self):
        js = ('function showSingleWrite71001(e) { var blockvarIds = new Array(); blockvarIds.push("506"); '
              'g_OPCDynWebClient.showSingleWrite("7100:5", blockvarIds, "0", "P (Förstärkning) Sekvens 1"); } ')
        js += ('function showSingleWrite71002(e) { var blockvarIds = new Array(); blockvarIds.push("501"); '
               'g_OPCDynWebClient.showSingleWrite("7100:25", blockvarIds, "3"); } ')
        fields = client.parse_dialog(f'<script>{js}</script><script>{js}</script>')
        self.assertEqual(fields, [{'element': '7100:5', 'var_id': 506, 'kind': 'choice', 'title': 'P (Förstärkning) Sekvens 1'},
                                  {'element': '7100:25', 'var_id': 501, 'kind': 'number', 'title': ''}])


class ComponentsTest(WritesOn):
    def test_one_component(self):
        out = self.ktc().components(VC, GT1)
        self.assertEqual(out['components'], [{'component': GT1, 'shape': 180,
                                              'blocks': [{'label': 'Givarfelslarm', 'block': 'AV Givarfel'}, {'label': 'Regulator', 'block': 'RC'}],
                                              'alarm_acknowledge': ['Regleravvikelse Kvittera']}])
        self.assertEqual(len(self.sent('GetSymbolContextMenuData')), 1)
        self.assertEqual(self.stub.loaded(), [])

    def test_every_component_of_a_system(self):
        comps = self.ktc().components(VC)['components']
        self.assertEqual(len(comps), 15)
        by = {c['shape']: c for c in comps}
        self.assertEqual((by[212]['component'], by[212]['blocks']), ('Belysning gård', [{'label': 'Termostat', 'block': 'TM'}]))
        self.assertEqual((by[132]['blocks'], by[132]['alarm_acknowledge']), ([], []))
        self.assertEqual([c['shape'] for c in comps if c['component'] is None], [172, 196, 204])      # symbols without a caption

    def test_a_component_is_found_by_name_part_or_shape(self):
        k = self.ktc()
        for given in ('vv1-gt1', 180, '180', 'belysning gard', 'belysning', 196):
            self.assertEqual(len(k.components(VC, given)['components']), 1, given)

    def test_an_unknown_component(self):
        with self.assertRaisesRegex(KTCError, "no component 'XX99' in Värmecentral"):
            self.ktc().components(VC, 'XX99')

    def test_a_name_that_fits_several(self):
        with self.assertRaisesRegex(KTCError, "'GT1' fits several components: FV1-GT1, VS1-GT1, VV1-GT1"):
            self.ktc().components(VC, 'GT1')


class BlockTest(WritesOn):
    def fields(self, **kw):
        out = self.ktc().block(VC, GT1, 'RC', **kw)
        return out, {f['variable']: f for f in out['fields']}

    def test_the_fields_of_a_dialog(self):
        out, f = self.fields()
        self.assertEqual((out['component'], out['block'], out['settled']), (GT1, {'block': 'RC', 'label': 'Regulator'}, True))
        self.assertEqual(f['RC.Setting'], {'variable': 'RC.Setting', 'title': None, 'kind': 'number', 'writable': True, 'value': 52,
                                           'text': '52,0 °C', 'unit': '°C', 'decimals': 1, 'time': '2026-12-09T14:25:16+01:00',
                                           'status': 'fresh'})
        self.assertEqual((f['RC.AlarmPriority']['value'], f['RC.AlarmPriority']['choices'], f['RC.AlarmPriority']['title']),
                         ('B-Larm', ['Ingen', 'C-Larm', 'B-Larm', 'A-Larm'], 'Prioritet'))
        self.assertEqual((f['RC.Enable']['kind'], f['RC.Enable']['value'], f['RC.Enable']['choices']),
                         ('switch', True, ['Blockerad', 'Aktiverad']))
        self.assertEqual((f['RC.Value']['writable'], f['RC.Value']['value']), (False, 52))
        self.assertEqual((f['RC.Offset1']['value'], f['RC.Offset1']['status']), (None, 'waiting'))

    def test_dialog_and_picture_are_closed_again(self):
        self.fields()
        self.assertEqual((self.stub.dialogs_open(), self.stub.loaded()), ([], []))
        self.assertEqual(self.sent('LoadSubChart')[0]['unloadSymbolShapeId'], -1)

    def test_it_waits_for_the_values_of_the_dialog(self):
        self.stub.dialog_ready_after = 3
        _, f = self.fields()
        self.assertEqual(f['RC.Value']['value'], 52)

    def test_a_block_is_found_by_its_label(self):
        self.assertEqual(self.ktc().block(VC, GT1, 'regulator')['block']['block'], 'RC')

    def test_an_unknown_block_names_the_ones_there_are(self):
        with self.assertRaisesRegex(KTCError, r"VV1-GT1 has no block 'Kurva' \(it has: Givarfelslarm \(AV Givarfel\), Regulator \(RC\)\)"):
            self.ktc().block(VC, GT1, 'Kurva')

    def test_no_write_is_sent_by_reading(self):
        self.fields()
        self.assertEqual((self.stub.writes, self.sent('WriteSingleValue')), ([], []))


class PrepareTest(WritesOn):
    def plan(self, value, variable='RC.Setting', block='RC', component=GT1):
        return self.ktc().prepare(VC, component, block, variable, value)

    def test_a_plan_states_the_change_and_sends_nothing(self):
        plan = self.plan(55)
        self.assertEqual((plan['variable'], plan['current'], plan['new']),
                         ('RC.Setting', {'value': 52, 'text': '52,0 °C'}, {'value': 55, 'sends': '55'}))
        self.assertEqual((plan['system']['path'], plan['component'], plan['block']), ('Brf Exempel / Värmecentral', GT1, 'RC'))
        self.assertEqual((self.stub.writes, self.stub.dialogs_open(), self.stub.loaded()), ([], [], []))

    def test_the_variable_can_be_given_short_or_by_its_title(self):
        for given in ('Setting', 'rc.setting'):
            self.assertEqual(self.plan(55, given)['variable'], 'RC.Setting', given)
        self.assertEqual(self.plan(70, 'Höglarm')['variable'], 'RC.AlarmHighLimit')

    def test_an_unknown_variable_lists_what_can_be_set(self):
        with self.assertRaisesRegex(KTCError, "Regulator of VV1-GT1 has no settable 'Value'.*RC.Setting"):
            self.plan(55, 'Value')

    def test_numbers(self):
        self.assertEqual(self.plan('55,5')['new'], {'value': 55.5, 'sends': '55.5'})
        self.assertEqual(self.plan(300, 'RC.AlarmDelay')['new'], {'value': 300, 'sends': '300'})
        for bad, why in (('varm', 'a plain number'), (55.55, 'at most 1 decimal'), (float('nan'), 'a plain number'), (True, 'a plain number')):
            with self.assertRaisesRegex(KTCError, why):
                self.plan(bad)

    def test_a_choice_by_text_or_key(self):
        for given in ('A-Larm', 'a-larm', 3, '3'):
            self.assertEqual(self.plan(given, 'RC.AlarmPriority')['new'], {'value': 'A-Larm', 'sends': '3'}, given)
        with self.assertRaisesRegex(KTCError, 'one of: Ingen, C-Larm, B-Larm, A-Larm'):
            self.plan('D-Larm', 'RC.AlarmPriority')

    def test_a_switch(self):
        for given, sends in ((False, 'False'), ('Blockerad', 'False'), ('false', 'False'), (True, 'True'), ('aktiverad', 'True')):
            self.assertEqual(self.plan(given, 'RC.Enable')['new']['sends'], sends, given)
        with self.assertRaisesRegex(KTCError, 'true, false, Blockerad or Aktiverad'):
            self.plan('kanske', 'RC.Enable')

    def test_text(self):
        self.assertEqual(self.plan('Gård', 'TM.Label', 'TM', 'Belysning gård')['new'], {'value': 'Gård', 'sends': 'Gård'})

    def test_a_kind_that_is_not_built(self):
        with self.assertRaisesRegex(KTCError, 'date and time.*not built'):
            self.plan('2026-01-02 06:00', 'TM.Start', 'TM', 'Belysning gård')

    def test_it_waits_for_the_dialog_to_know_the_current_value(self):
        self.stub.dialog_ready_after = 3
        self.assertEqual(self.plan(55)['current'], {'value': 52, 'text': '52,0 °C'})

    def test_nothing_is_planned_for_a_variable_without_a_current_value(self):
        with self.assertRaisesRegex(KTCError, 'no current value for TM.Dead.*nothing is written blind'):
            self.plan(5, 'TM.Dead', 'TM', 'Belysning gård')

    def test_the_same_value_is_said_to_be_the_same(self):
        self.assertIn('same as the current value', self.plan(52)['note'])
        self.assertNotIn('same as the current value', self.plan(55)['note'])


class WriteTest(WritesOn):
    def write(self, value=55, variable='RC.Setting', **kw):
        k = self.ktc()
        return k.write(k.prepare(VC, GT1, 'RC', variable, value), **kw)

    def test_a_value_is_written_and_read_back(self):
        res = self.write()
        self.assertEqual(self.stub.writes, [(501, '55')])
        self.assertEqual((res['accepted'], res['portal_shows'], res['verified']), (True, '55,0 °C', True))
        args = self.sent('WriteSingleValue')[0]
        self.assertEqual((args['systemId'], args['blockName'], args['symbolShapeId'], args['blockVarId'], args['newValue']),
                         (7002, 'RC', 180, 501, '55'))
        self.assertEqual((self.stub.dialogs_open(), self.stub.loaded()), ([], []))

    def test_the_write_waits_for_the_dialog_before_it_compares(self):
        k = self.ktc()
        plan = k.prepare(VC, GT1, 'RC', 'RC.Setting', 55)
        self.stub.dialog_ready_after = 3
        self.assertTrue(k.write(plan)['accepted'])

    def test_a_slow_plant_is_not_a_failed_write(self):
        self.stub.write_lag = 10 ** 6
        res = self.write(verify=0.05)
        self.assertEqual((res['accepted'], res['verified'], len(self.stub.writes)), (True, False, 1))
        self.assertIn('Do not send it again', res['note'])

    def test_the_read_back_waits_for_the_plant(self):
        self.stub.write_lag = 3
        self.assertTrue(self.write()['verified'])

    def test_no_read_back_when_none_is_asked_for(self):
        k = self.ktc()
        plan = k.prepare(VC, GT1, 'RC', 'RC.Setting', 55)
        res = k.write(plan, verify=0)
        self.assertEqual((res['accepted'], res['verified']), (True, False))
        methods = self.stub.methods()
        self.assertNotIn('InitSingleWrite', methods[methods.index('WriteSingleValue'):])

    def test_a_value_that_changed_since_the_preview_stops_the_write(self):
        k = self.ktc()
        plan = k.prepare(VC, GT1, 'RC', 'RC.Setting', 55)
        self.stub.field(501).update(value='59', text='59,0 °C')
        with self.assertRaisesRegex(KTCError, 'changed since the preview.*59,0 °C'):
            k.write(plan)
        self.assertEqual(self.stub.writes, [])

    def test_another_variable_behind_the_same_id_stops_the_write(self):
        k = self.ktc()
        plan = k.prepare(VC, GT1, 'RC', 'RC.Setting', 55)
        self.stub.field(501)['variable'] = 'RC.Other'
        with self.assertRaisesRegex(KTCError, 'the portal now has RC.Other where RC.Setting was'):
            k.write(plan)
        self.assertEqual((self.stub.writes, self.sent('WriteSingleValue')), ([], []))

    def test_a_refusal_by_the_portal_is_an_error(self):
        self.stub.write_error = 'Skrivning nekad.'
        with self.assertRaisesRegex(KTCError, 'the portal refused.*Skrivning nekad'):
            self.write()
        self.assertEqual([(e['state'], e.get('error')) for e in self.log()], [('sending', None), ('refused', 'Skrivning nekad.')])
        self.assertEqual(len(self.sent('WriteSingleValue')), 1)

    def test_every_write_is_logged(self):
        self.write()
        sending, accepted, seen = self.log()
        self.assertEqual((sending['event'], sending['state'], sending['system'], sending['component'], sending['block'],
                          sending['variable'], sending['from'], sending['to'], sending['sends'], sending['user'], sending['customer']),
                         ('set_value', 'sending', 'Brf Exempel / Värmecentral', GT1, 'RC', 'RC.Setting', 52, 55, '55',
                          'Test Operator', 'Brf Exempel'))
        self.assertEqual((accepted['state'], accepted['portal_shows'], seen['state'], seen['variable']),
                         ('accepted', '55,0 °C', 'seen', 'RC.Setting'))
        self.assertEqual(len({sending['id'], accepted['id'], seen['id']}), 1)
        self.assertEqual(stat.S_IMODE(os.stat(self.audit).st_mode), 0o600)

    def test_the_line_is_in_the_log_before_anything_is_sent(self):
        seen = []
        self.stub.on_write = lambda: seen.append([e['state'] for e in self.log()])
        self.write()
        self.assertEqual(seen, [['sending']])

    def test_a_log_that_cannot_be_written_stops_the_write(self):
        os.environ['KTC_AUDIT'] = '/dev/full'
        with self.assertRaisesRegex(KTCError, 'cannot be written.*nothing is sent without it'):
            self.write()
        self.assertEqual((self.stub.writes, self.sent('WriteSingleValue')), ([], []))

    def test_a_log_that_is_not_a_plain_file_stops_the_write(self):
        fifo = os.path.join(self.tmp.name, 'pipe')
        os.mkfifo(fifo)
        for path in ('/dev/null', '/dev/zero', fifo, self.tmp.name):
            with self.subTest(path):
                os.environ['KTC_AUDIT'] = path
                with self.assertRaisesRegex(KTCError, 'cannot be written.*nothing is sent without it'):
                    self.write()
        self.assertEqual(self.sent('WriteSingleValue'), [])

    def test_a_line_that_did_not_go_in_whole_stops_the_write(self):
        k = self.ktc()
        plan = k.prepare(VC, GT1, 'RC', 'RC.Setting', 55)
        with mock.patch.object(client.os, 'write', return_value=10):
            with self.assertRaisesRegex(KTCError, 'cannot be written.*nothing is sent without it'):
                k.write(plan)
        self.assertEqual(self.sent('WriteSingleValue'), [])

    def test_an_answer_the_portal_words_oddly_does_not_hide_the_accepted_write(self):
        for shows in ('n/a', ' ', 'Auto', '+59,0 °C'):
            with self.subTest(shows):
                self.stub.field(501).update(value='52', text='52,0 °C', pending=None)
                self.stub.write_shows = shows
                self.assertTrue(self.write(verify=0)['accepted'])

    def test_a_broken_answer_while_closing_does_not_hide_the_accepted_write(self):
        for method, mode in (('UnloadSubChart', 'list'), ('UnloadSubChart', 'garbage'), ('UnloadFlowChart', 'null'),
                             ('UnloadFlowChart', 'list'), ('UnloadFlowChart', 'garbage')):
            with self.subTest(method=method, mode=mode):
                before = len(self.sent('WriteSingleValue'))
                self.stub.field(501).update(value='52', text='52,0 °C', pending=None)
                k = self.ktc()
                plan = k.prepare(VC, GT1, 'RC', 'RC.Setting', 55)
                self.stub.spoil[method] = [mode]
                self.assertTrue(k.write(plan, verify=0)['accepted'])
                self.assertEqual(len(self.sent('WriteSingleValue')) - before, 1)

    def test_a_log_file_named_without_a_folder(self):
        os.environ['KTC_AUDIT'] = 'writes.jsonl'
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.tmp.name)
        self.assertTrue(self.write()['accepted'])
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, 'writes.jsonl')))

    def test_an_answer_that_does_not_arrive_leaves_the_outcome_open(self):
        for mode in ('error', 'login', 'login_first', 'null'):
            with self.subTest(mode):
                before = len(self.sent('WriteSingleValue'))
                self.stub.field(501).update(value='52', text='52,0 °C', pending=None)
                self.stub.spoil['WriteSingleValue'] = [mode]
                with self.assertRaisesRegex(KTCUnconfirmed, 'may or may not have been made.*Do not send it again'):
                    self.write()
                self.assertEqual(len(self.sent('WriteSingleValue')) - before, 1)      # never a second try
                self.assertEqual([e['state'] for e in self.log()][-2:], ['sending', 'unknown'])

    def test_a_session_the_portal_no_longer_takes_is_a_refusal_not_a_retry(self):
        self.stub.spoil['WriteSingleValue'] = ['invalid']
        with self.assertRaisesRegex(KTCError, 'the portal refused the write.*new preview'):
            self.write()
        self.assertEqual((len(self.sent('WriteSingleValue')), self.stub.writes, self.log()[-1]['state']), (1, [], 'refused'))

    def test_a_read_back_that_breaks_does_not_hide_the_accepted_write(self):
        self.stub.write_lag = 10 ** 6
        self.stub.on_write = lambda: self.stub.spoil.update(InitSingleWrite=['null'])
        res = self.write()
        self.assertEqual((res['accepted'], res['verified'], len(self.sent('WriteSingleValue'))), (True, False, 1))

    def test_the_portal_showing_some_other_value_is_said(self):
        self.stub.write_shows = '555,0 °C'
        res = self.write(55.5, verify=0)
        self.assertRegex(res['warning'], 'shows 555,0 °C.*neither')
        self.stub.write_shows = None
        self.assertNotIn('warning', self.write(54, verify=0))

    def test_a_choice_and_a_switch_are_written(self):
        self.write('A-Larm', 'RC.AlarmPriority')
        self.write(False, 'RC.Enable')
        self.assertEqual(self.stub.writes, [(506, '3'), (503, 'False')])

    def test_the_write_calls_cannot_be_made_directly(self):
        for method in ('WriteSingleValue', 'WriteAlarmAck'):
            with self.assertRaisesRegex(KTCError, f'{method} is sent only by'):
                self.ktc().call('flow', method, GUID='x')
        self.assertEqual(self.stub.writes, [])


class WritesOffTest(WritesOn):
    writes = '0'

    def test_a_plan_can_be_made(self):
        self.assertEqual(self.ktc().prepare(VC, GT1, 'RC', 'RC.Setting', 55)['new']['sends'], '55')

    def test_but_nothing_is_written(self):
        k = self.ktc()
        with self.assertRaisesRegex(KTCError, 'writes are switched off.*KTC_WRITES=1'):
            k.write(k.prepare(VC, GT1, 'RC', 'RC.Setting', 55))
        with self.assertRaisesRegex(KTCError, 'writes are switched off'):
            k.acknowledge(k.prepare_acknowledge(VC, GT1))
        self.assertEqual((self.stub.writes, self.stub.acks, self.sent('WriteSingleValue'), self.sent('WriteAlarmAck')), ([], [], [], []))
        self.assertFalse(os.path.exists(self.audit))


class AcknowledgeTest(WritesOn):
    def test_an_alarm_is_acknowledged(self):
        k = self.ktc()
        plan = k.prepare_acknowledge(VC, GT1)
        self.assertEqual((plan['component'], plan['acknowledges'], self.stub.acks), (GT1, ['Regleravvikelse Kvittera'], []))
        res = k.acknowledge(plan)
        self.assertEqual((self.stub.acks, res['accepted'], res['acknowledged']), ([(4380, 3001)], True, ['Regleravvikelse Kvittera']))
        self.assertEqual(self.stub.loaded(), [])
        self.assertEqual([(e['event'], e['component'], e['alarm'], e['state']) for e in self.log()],
                         [('acknowledge_alarm', GT1, 'Regleravvikelse Kvittera', 'sending'),
                          ('acknowledge_alarm', GT1, 'Regleravvikelse Kvittera', 'accepted')])

    def two(self, k):
        return next(c['component'] or str(c['shape']) for c in k.components(VC)['components'] if c['shape'] == 124)

    def test_several_alarms_on_one_component_need_a_choice(self):
        k = self.ktc()
        name = self.two(k)
        with self.assertRaisesRegex(KTCError, '2 alarms.*Givarfelslarm Kvittera.*Högtemperatur Kvittera.*alarm'):
            k.prepare_acknowledge(VC, name)
        self.assertEqual(k.prepare_acknowledge(VC, name, 'högtemp')['acknowledges'], ['Högtemperatur Kvittera'])
        self.assertEqual(len(k.prepare_acknowledge(VC, name, 'all')['acknowledges']), 2)
        with self.assertRaisesRegex(KTCError, 'no alarm "frost"'):
            k.prepare_acknowledge(VC, name, 'frost')
        k.acknowledge(k.prepare_acknowledge(VC, name, 'Högtemperatur Kvittera'))
        self.assertEqual(self.stub.acks, [(4382, 3003)])

    def test_an_acknowledgement_is_never_sent_twice(self):
        for mode in ('error', 'login', 'login_first', 'null'):
            with self.subTest(mode):
                before = len(self.sent('WriteAlarmAck'))
                k = self.ktc()
                plan = k.prepare_acknowledge(VC, GT1)
                self.stub.spoil['WriteAlarmAck'] = [mode]
                with self.assertRaisesRegex(KTCUnconfirmed, 'may or may not have been made.*Do not send it again'):
                    k.acknowledge(plan)
                self.assertEqual(len(self.sent('WriteAlarmAck')) - before, 1)
                self.assertEqual([e['state'] for e in self.log()][-2:], ['sending', 'unknown'])

    def test_a_plan_of_two_that_stops_halfway_says_what_was_done(self):
        k = self.ktc()
        plan = k.prepare_acknowledge(VC, self.two(k), 'all')
        self.stub.spoil['WriteAlarmAck'] = [None, 'error']
        with self.assertRaisesRegex(KTCUnconfirmed, 'Högtemperatur Kvittera.*Already acknowledged: Givarfelslarm Kvittera'):
            k.acknowledge(plan)
        self.assertEqual(len(self.sent('WriteAlarmAck')), 2)

    def test_an_acknowledgement_with_an_open_outcome_is_warned_about(self):
        k = self.ktc()
        plan = k.prepare_acknowledge(VC, GT1)
        self.assertNotIn('warning', plan)
        self.stub.spoil['WriteAlarmAck'] = ['login_first']
        with self.assertRaises(KTCUnconfirmed):
            k.acknowledge(plan)
        self.assertRegex(self.ktc().prepare_acknowledge(VC, GT1)['warning'], 'Regleravvikelse Kvittera.*outcome is not known')

    def test_a_plant_that_answers_slowly_is_waited_for(self):
        k = self.ktc()
        plan = k.prepare_acknowledge(VC, GT1)
        k.config = dataclasses.replace(k.config, timeout=0.2)
        self.stub.write_wait = 0.6
        self.assertTrue(k.acknowledge(plan)['accepted'])

    def test_a_log_that_cannot_be_written_stops_the_acknowledgement(self):
        k = self.ktc()
        plan = k.prepare_acknowledge(VC, GT1)
        os.environ['KTC_AUDIT'] = '/dev/full'
        k = self.ktc()
        with self.assertRaisesRegex(KTCError, 'nothing is sent without it'):
            k.acknowledge(plan)
        self.assertEqual(self.sent('WriteAlarmAck'), [])

    def test_the_offer_is_read_once_the_picture_has_its_values(self):
        self.stub.ready_after[9002] = 3
        self.assertEqual(self.ktc().prepare_acknowledge(VC, GT1)['acknowledges'], ['Regleravvikelse Kvittera'])

    def test_nothing_to_acknowledge(self):
        with self.assertRaisesRegex(KTCError, 'nothing to acknowledge on Belysning gård'):
            self.ktc().prepare_acknowledge(VC, 'Belysning gård')

    def test_an_alarm_that_is_gone_since_the_preview(self):
        k = self.ktc()
        plan = k.prepare_acknowledge(VC, GT1)
        self.stub.menus[180] = (self.stub.menus[180][0], [])
        with self.assertRaisesRegex(KTCError, 'no longer offers'):
            k.acknowledge(plan)
        self.assertEqual(self.stub.acks, [])

    def test_a_refusal_by_the_portal(self):
        self.stub.write_error = 'Kvittering nekad.'
        k = self.ktc()
        with self.assertRaisesRegex(KTCError, 'the portal refused.*Kvittering nekad'):
            k.acknowledge(k.prepare_acknowledge(VC, GT1))
        self.assertEqual(self.log()[-1]['state'], 'refused')


class WireValueTest(unittest.TestCase):
    def number(self, value, decimals=1):
        return client.wire_value('number', {'InternalTag': 'RC.Setting', 'NoOfDecimals': decimals}, value)[1]

    def test_plain_numbers(self):
        for value, decimals, wire in ((55, 1, '55'), ('55,5', 1, '55.5'), (55.5, 1, '55.5'), ('-3', 0, '-3'), ('+5', 0, '5'),
                                      ('52,0', 1, '52'), (52.0, 0, '52'), ('0.00001', 5, '0.00001'), (1e-05, 5, '0.00001'),
                                      ('-0', 0, '0'), (' 55 ', 1, '55'), ('0,125', 3, '0.125')):
            with self.subTest(value):
                self.assertEqual(self.number(value, decimals), wire)

    def test_what_only_looks_like_a_number_is_refused(self):
        for value in ('5 5', '1e3', '1_000', '5_5', '٥٥', '0x10', '55.', '.5', '−5', '1,000.5', 'nan', 'inf', '', '55 °C',
                      True, None, [55], 10 ** 400, '9007199254740993', 1e308, float('nan'), float('inf')):
            with self.subTest(value):
                with self.assertRaisesRegex(KTCError, 'RC.Setting takes a plain number'):
                    self.number(value)

    def test_more_decimals_than_the_portal_takes(self):
        with self.assertRaisesRegex(KTCError, 'at most 1 decimal'):
            self.number('1,25')
        with self.assertRaisesRegex(KTCError, 'a whole number'):
            self.number('55,5', 0)

    def test_a_choice_by_name_or_number(self):
        init = {'InternalTag': 'RC.AlarmPriority', 'EnumList': ['0:Ingen', '1:C-Larm', '2:B-Larm', '3:A-Larm']}
        for value in ('A-Larm', 'a-larm', '3', 3, '3:A-Larm'):
            self.assertEqual(client.wire_value('choice', init, value), ('A-Larm', '3'))
        with self.assertRaisesRegex(KTCError, 'takes one of: Ingen, C-Larm'):
            client.wire_value('choice', init, 'D-Larm')

    def test_a_choice_that_could_be_two_is_refused(self):
        init = {'InternalTag': 'X.Step', 'EnumList': ['0:1', '1:2', '2:3']}
        with self.assertRaisesRegex(KTCError, 'X.Step: 2 could be "1:2" or "2:3"'):
            client.wire_value('choice', init, '2')
        self.assertEqual(client.wire_value('choice', init, '1:2'), ('2', '1'))
        self.assertEqual(client.wire_value('choice', init, '0'), ('1', '0'))

    def test_a_choice_takes_a_name_or_a_number_and_nothing_else(self):
        init = {'InternalTag': 'X.Mode', 'EnumList': ['0:Av', '1:På', '2:', 'trasig']}
        for value in (True, None, 1.5, [], ''):
            with self.subTest(value):
                with self.assertRaisesRegex(KTCError, 'X.Mode takes one of: Av, På'):
                    client.wire_value('choice', init, value)
        self.assertEqual(client.wire_value('choice', init, 'på'), ('På', '1'))

    def test_a_choice_whose_text_looks_like_another_entry(self):
        init = {'InternalTag': 'X.Time', 'EnumList': ['1:30', '2:1:30']}
        with self.assertRaisesRegex(KTCError, 'could be'):
            client.wire_value('choice', init, '1:30')
        self.assertEqual(client.wire_value('choice', init, '2:1:30'), ('1:30', '2'))
        self.assertEqual(client.wire_value('choice', init, '1'), ('30', '1'))

    def test_a_number_too_long_to_print_is_refused_like_any_other(self):
        with self.assertRaisesRegex(KTCError, 'takes a plain number'):
            self.number(10 ** 5000)

    def test_a_text_has_a_sane_length_and_no_line_breaks(self):
        init = {'InternalTag': 'TM.Label'}
        for value in ('x' * 201, 'två\nrader', 'rad\u2028brytning'):
            with self.subTest(value[:10]):
                with self.assertRaisesRegex(KTCError, 'TM.Label takes a text'):
                    client.wire_value('text', init, value)

    def test_a_text_must_be_a_text_that_can_be_sent(self):
        init = {'InternalTag': 'TM.Label'}
        self.assertEqual(client.wire_value('text', init, 'Gård'), ('Gård', 'Gård'))
        for value in ('Ute \ud83d', 5, True, None):
            with self.assertRaisesRegex(KTCError, 'TM.Label takes a text'):
                client.wire_value('text', init, value)


class PendingTest(WritesOn):
    def setting(self, k=None):
        fields = (k or self.ktc()).block(VC, GT1, 'RC')['fields']
        return {f['variable']: f for f in fields}['RC.Setting']

    def test_a_write_the_plant_has_not_shown_is_marked_on_the_variable(self):
        self.stub.write_lag = 10 ** 6
        k = self.ktc()
        k.write(k.prepare(VC, GT1, 'RC', 'RC.Setting', 55), verify=0)
        field = self.setting()                                     # another client: the mark comes from the log
        self.assertEqual((field['value'], field['pending_write']['value'], field['pending_write']['state']), (52, 55, 'accepted'))
        self.assertEqual([(w['variable'], w['value']) for w in self.ktc().pending_writes()], [('RC.Setting', 55)])

    def test_the_log_says_when_the_plant_showed_it_later(self):
        self.stub.write_lag = 2
        k = self.ktc()
        k.write(k.prepare(VC, GT1, 'RC', 'RC.Setting', 55), verify=0)
        for _ in range(3):
            field = self.setting()
        self.assertEqual((field['value'], 'pending_write' in field), (55, False))
        last = self.log()[-1]
        self.assertEqual((last['state'], last['late'], last['variable']), ('seen', True, 'RC.Setting'))
        self.assertEqual([e['state'] for e in self.log()].count('seen'), 1)

    def test_a_write_with_an_open_outcome_is_marked_too(self):
        k = self.ktc()
        plan = k.prepare(VC, GT1, 'RC', 'RC.Setting', 55)
        self.stub.spoil['WriteSingleValue'] = ['login_first']
        with self.assertRaises(KTCUnconfirmed):
            k.write(plan)
        self.assertEqual(self.setting()['pending_write']['state'], 'unknown')

    def test_a_refused_write_is_not_pending(self):
        self.stub.write_error = 'Skrivning nekad.'
        k = self.ktc()
        with self.assertRaises(KTCError):
            k.write(k.prepare(VC, GT1, 'RC', 'RC.Setting', 55))
        self.assertNotIn('pending_write', self.setting())

    def test_a_log_that_is_no_file_is_read_as_empty(self):
        self.assertEqual(client.read_log('/dev/full'), [])
        self.assertEqual(client.read_log(os.path.join(self.tmp.name, 'none.jsonl')), [])

    def test_a_refused_second_write_does_not_hide_the_first_one(self):
        k = self.ktc()
        plan = k.prepare(VC, GT1, 'RC', 'RC.Setting', 55)
        self.stub.spoil['WriteSingleValue'] = ['login_first']
        with self.assertRaises(KTCUnconfirmed):
            k.write(plan)
        self.stub.write_error = 'Skrivning nekad.'
        with self.assertRaisesRegex(KTCError, 'refused'):
            k.write(k.prepare(VC, GT1, 'RC', 'RC.Setting', 54))
        self.assertEqual([(w['value'], w['state']) for w in k.pending_writes()], [(55, 'unknown')])

    def test_the_mark_belongs_to_one_symbol(self):
        self.stub.write_lag = 10 ** 6
        k = self.ktc()
        k.write(k.prepare(VC, GT1, 'RC', 'RC.Setting', 55), verify=0)
        self.assertEqual(k.pending_writes()[0]['shape'], 180)
        with open(self.audit, encoding='utf-8') as fh:
            moved = fh.read().replace('"shape": 180', '"shape": 9999')
        with open(self.audit, 'w', encoding='utf-8') as fh:
            fh.write(moved)
        self.assertNotIn('pending_write', self.setting())

    def test_a_damaged_log_breaks_nothing(self):
        os.makedirs(os.path.dirname(self.audit))
        with open(self.audit, 'w', encoding='utf-8') as fh:
            fh.write('[' * 200000 + '\n')
            fh.write('5\n"text"\n\x00\x01\n')
            for bad in ({'system': ['x']}, {'sends': ['59']}, {'sends': 1}, {'at': 5}, {'at': '2020-01-01T00:00:00'}, {'id': None}):
                fh.write(json.dumps({'event': 'set_value', 'state': 'sending', 'id': 'a1', 'system': 'Brf Exempel / Värmecentral',
                                     'component': GT1, 'shape': 180, 'block': 'RC', 'variable': 'RC.Setting', 'to': 59,
                                     'sends': '59', 'at': '2026-12-09T12:00:00+01:00', **bad}) + '\n')
        k = self.ktc()
        self.assertIsInstance(k.pending_writes(), list)
        self.assertEqual(self.setting(k)['value'], 52)
        self.assertEqual(k.prepare(VC, GT1, 'RC', 'RC.Setting', 55)['new']['sends'], '55')

    def test_an_old_line_without_a_time_zone_is_not_pending_for_ever(self):
        entry = {'event': 'set_value', 'state': 'sending', 'id': 'a1', 'system': 's', 'component': 'c', 'shape': 1, 'block': 'b',
                 'variable': 'v', 'to': 1, 'sends': '1'}
        now = self.ktc()._clock()
        self.assertEqual(client.open_writes([dict(entry, at='2020-01-01T00:00:00')], now), [])
        self.assertEqual(client.open_writes([dict(entry, at='rubbish')], now), [])
        self.assertEqual(len(client.open_writes([dict(entry, at=now.isoformat())], now)), 1)

    def test_a_text_with_an_odd_line_end_stays_one_line_in_the_log(self):
        k = self.ktc()
        k._log({'event': 'set_value', 'state': 'sending', 'id': 'a1', 'variable': 'TM.Label', 'sends': 'rad\u2028två\x85tre'})
        self.assertEqual(len(client.read_log(self.audit)), 1)

    def test_a_torn_line_in_the_log_is_skipped(self):
        k = self.ktc()
        k.write(k.prepare(VC, GT1, 'RC', 'RC.Setting', 55), verify=0)
        with open(self.audit, 'a', encoding='utf-8') as fh:
            fh.write('{"event": "set_va')
        self.assertEqual([e['state'] for e in client.read_log(self.audit)], ['sending', 'accepted'])


class SwitchTest(WritesOn):
    writes = '0'

    def test_the_environment_alone_does_not_switch_writes_on(self):
        os.environ['KTC_WRITES'] = '1'
        k = self.ktc()
        self.assertFalse(k.config.writes)
        with self.assertRaisesRegex(KTCError, 'writes are switched off.*settings file'):
            k.write(k.prepare(VC, GT1, 'RC', 'RC.Setting', 55))
        self.assertEqual(self.stub.writes, [])


class CommandLineTest(WritesOn):
    def run_cli(self, *argv, tty=True, answer='yes'):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(client, '_terminal', return_value=tty), mock.patch('builtins.input', return_value=answer) as asked:
            client.main(list(argv))
        return json.loads(out.getvalue()), asked

    def test_set_shows_what_would_be_sent(self):
        out, asked = self.run_cli('set', VC, GT1, 'RC', 'Setting', '55')
        self.assertEqual((out['new']['sends'], out['sent'], self.stub.writes, asked.called), ('55', False, [], False))

    def test_send_asks_on_the_terminal_first(self):
        out, asked = self.run_cli('set', VC, GT1, 'RC', 'Setting', '55', '--send', '--verify', '0')
        self.assertEqual((out['accepted'], self.stub.writes, asked.call_count), (True, [(501, '55')], 1))

    def test_any_other_answer_sends_nothing(self):
        out, _ = self.run_cli('set', VC, GT1, 'RC', 'Setting', '55', '--send', answer='y')
        self.assertEqual((out['sent'], self.stub.writes), (False, []))

    def test_without_a_terminal_nothing_is_sent(self):
        with self.assertRaisesRegex(SystemExit, 'needs a terminal'):
            self.run_cli('set', VC, GT1, 'RC', 'Setting', '55', '--send', tty=False)
        with self.assertRaisesRegex(SystemExit, 'needs a terminal'):
            self.run_cli('ack', VC, GT1, '--send', tty=False)
        self.assertEqual((self.stub.writes, self.stub.acks), ([], []))

    def test_ack_asks_too(self):
        out, asked = self.run_cli('ack', VC, GT1, '--send')
        self.assertEqual((out['acknowledged'], self.stub.acks, asked.call_count), (['Regleravvikelse Kvittera'], [(4380, 3001)], 1))


if __name__ == '__main__':
    unittest.main()
