"""The guards of 0.3.0: what a write is bound to, what counts as a current value, broken answers
after a send, the read-back, the alarm list while it moves, the MCP edge, secrets, the log, the
waits. Against the stub portal; everything in it is invented."""
import base64
import contextlib
import io
import json
import os
import sys
import threading
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ktc_scada import client, server  # noqa: E402
from ktc_scada.client import KTCError, KTCUnconfirmed  # noqa: E402
from stub_portal import PASSWORD, switch_writes  # noqa: E402
from test_writes import GT1, VC, WritesOn  # noqa: E402

SETTING = ('RC', 'RC.Setting')


class Guarded(WritesOn):
    def setUp(self):
        super().setUp()
        server.reset()
        self.addCleanup(server.reset)

    def plan(self, value=55, variable='RC.Setting', block='RC', component=GT1, k=None):
        return (k or self.ktc()).prepare(VC, component, block, variable, value)

    def rename(self, old, new):
        for c in self.stub.plant:
            if c['name'] == old:
                c['name'] = new

    def tool(self, name, rid=1, **args):
        res = server.handle({'jsonrpc': '2.0', 'id': rid, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}})
        return res, res['content'][0]['text']


class BoundToTheComponentTest(Guarded):
    def test_the_preview_states_what_the_picture_calls_the_component(self):
        plan = self.plan()
        self.assertEqual(plan['identity'], {'caption': GT1, 'component_name': 'Brf Exempel-VC-VV1-GT1', 'system_id': 7002,
                                            'block': 'RC', 'block_label': 'Regulator', 'variable': 'RC.Setting',
                                            'tag': 'EX1.DUC1.B09.Setting'})

    def test_a_shape_that_shows_another_component_now_stops_the_write(self):
        k = self.ktc()
        plan = self.plan(k=k)
        self.rename(GT1, 'VS9-GT9')
        with self.assertRaisesRegex(KTCError, 'the picture changed since the preview.*caption.*VS9-GT9'):
            k.write(plan)
        self.assertEqual((self.stub.writes, self.sent('WriteSingleValue')), ([], []))
        self.assertFalse(os.path.exists(self.audit))

    def test_the_name_the_portal_gives_the_dialog_is_compared(self):
        k = self.ktc()
        plan = self.plan(k=k)
        self.stub.component_names[180] = 'Brf Exempel-VC-VS9-GT9'
        with self.assertRaisesRegex(KTCError, 'the picture changed since the preview.*component_name'):
            k.write(plan)
        self.assertEqual(self.stub.writes, [])

    def test_a_variable_on_another_tag_now_stops_the_write(self):
        k = self.ktc()
        plan = self.plan(k=k)
        self.stub.field(501)['tag'] = 'EX1.DUC2.RC07.Setting'
        with self.assertRaisesRegex(KTCError, 'the picture changed since the preview.*tag'):
            k.write(plan)
        self.assertEqual(self.stub.writes, [])

    def test_a_block_with_another_label_now_stops_the_write(self):
        k = self.ktc()
        plan = self.plan(k=k)
        blocks, acks = self.stub.menus[180]
        self.stub.menus[180] = ([('Givarfelslarm', 'AV Givarfel'), ('Kurva', 'RC')], acks)
        with self.assertRaisesRegex(KTCError, 'the picture changed since the preview.*block_label'):
            k.write(plan)
        self.assertEqual(self.stub.writes, [])

    def test_result_and_log_name_what_was_read_again_at_the_send(self):
        k = self.ktc()
        res = k.write(self.plan(k=k))
        self.assertEqual((res['checked']['caption'], res['checked']['tag']), (GT1, 'EX1.DUC1.B09.Setting'))
        self.assertEqual(self.log()[0]['checked'], res['checked'])

    def test_an_acknowledgement_whose_label_moved_to_other_ids_is_not_sent(self):
        k = self.ktc()
        plan = k.prepare_acknowledge(VC, 'FV1-GT1', 'Givarfel')
        blocks, (a, b) = self.stub.menus[124]
        self.stub.menus[124] = (blocks, [(b[0], a[1], a[2]), (a[0], b[1], b[2])])
        with self.assertRaisesRegex(KTCError, 'the picture changed since the preview.*Högtemperatur'):
            k.acknowledge(plan)
        self.assertEqual(self.stub.acks, [])

    def test_an_acknowledgement_on_a_shape_that_shows_another_component_is_not_sent(self):
        k = self.ktc()
        plan = k.prepare_acknowledge(VC, GT1)
        self.rename(GT1, 'VS9-GT9')
        with self.assertRaisesRegex(KTCError, 'the picture changed since the preview.*caption'):
            k.acknowledge(plan)
        self.assertEqual(self.stub.acks, [])

    def test_an_acknowledgement_names_what_was_read_again(self):
        k = self.ktc()
        res = k.acknowledge(k.prepare_acknowledge(VC, GT1))
        self.assertEqual(res['checked'], {'caption': GT1, 'alarms': [{'label': 'Regleravvikelse Kvittera', 'component_id': 4380,
                                                                       'var_id': 3001}]})
        self.assertEqual(self.log()[0]['checked'], res['checked'])


class CurrentValueTest(Guarded):
    def test_a_number_field_that_holds_no_number_is_not_written(self):
        for shown in (' ', '?', 'n/a', '-', 'Error', 'NaN', '---', '--', 'inf', '1e3', '5 5', '55 °C 2'):
            with self.subTest(shown):
                self.stub.field(501).update(value=shown, text=shown)
                with self.assertRaisesRegex(KTCError, 'no current value for RC.Setting.*nothing is written blind'):
                    self.plan()
        self.assertEqual(self.stub.writes, [])

    def test_a_number_with_its_unit_counts(self):
        self.stub.field(501).update(value='52,0 °C')
        self.assertEqual(self.plan()['current']['value'], 52)

    def test_a_choice_must_be_one_of_its_options(self):
        self.stub.field(506).update(value='9', text='Okänd')
        with self.assertRaisesRegex(KTCError, 'no current value for RC.AlarmPriority'):
            self.plan('A-Larm', 'RC.AlarmPriority')

    def test_a_switch_must_be_on_or_off(self):
        for shown in ('1', 'Kanske', ' '):
            with self.subTest(shown):
                self.stub.field(503).update(value=shown)
                with self.assertRaisesRegex(KTCError, 'no current value for RC.Enable'):
                    self.plan(False, 'RC.Enable')

    def test_a_text_that_is_a_placeholder_is_no_value(self):
        for shown in ('---', 'n/a', ' ', 'Error'):
            with self.subTest(shown):
                self.stub.field(530).update(value=shown)
                with self.assertRaisesRegex(KTCError, 'no current value for TM.Label'):
                    self.plan('Gård', 'TM.Label', 'TM', 'Belysning gård')

    def test_the_rules_one_by_one(self):
        has = lambda kind, raw, **init: client.current_value(kind, dict(init, CurrentValue=raw))[0]  # noqa: E731
        self.assertEqual([has('number', v) for v in ('52', '52,5', '-3', '0', 0, 52.5, '1 234')], [52, 52.5, -3, 0, 0, 52.5, None])
        enum = ['0:Ingen', '2:B-Larm']
        self.assertEqual([has('choice', v, EnumList=enum) for v in ('B-Larm{{{2', 'Ingen', '2', 'X{{{7', '')],
                         ['B-Larm', 'Ingen', 'B-Larm', None, None])
        texts = ['Blockerad', 'Aktiverad']
        self.assertEqual([has('switch', v, TextBoolUserDefRes=texts) for v in ('True', 'false', 'Aktiverad', '1', None)],
                         [True, False, True, None, None])
        self.assertEqual([has('text', v) for v in ('Gård', '', '---', '?', 'NaN')], ['Gård', None, None, None, None])


class AfterTheSendTest(Guarded):
    def test_a_broken_answer_to_the_unloads_after_an_accepted_write(self):
        for method in ('UnloadSubChart', 'UnloadFlowChart'):
            for mode in ('cut', 'deep'):
                with self.subTest(method=method, mode=mode):
                    self.stub.field(501).update(value='52', text='52,0 °C', pending=None)
                    k = self.ktc()
                    plan = self.plan(k=k)
                    self.stub.spoil[method] = [mode]
                    self.assertTrue(k.write(plan, verify=0)['accepted'])

    def test_a_broken_answer_to_the_unload_after_an_acknowledgement(self):
        for mode in ('cut', 'deep'):
            with self.subTest(mode):
                k = self.ktc()
                plan = k.prepare_acknowledge(VC, GT1)
                self.stub.spoil['UnloadFlowChart'] = [mode]
                self.assertTrue(k.acknowledge(plan)['accepted'])

    def test_a_change_on_its_way_is_never_tried_again_with_a_new_login(self):
        calls = []

        def value(self, plan, guid, chart, sub, verify, checked, sent):
            calls.append('value')
            sent['sending'] = True
            raise client._StaleGuid('the session went away')

        def acks(self, plan, guid, checked, sent):
            calls.append('acks')
            sent['sending'] = True
            raise client._StaleGuid('the session went away')
        k = self.ktc()
        plan, ack = self.plan(k=k), k.prepare_acknowledge(VC, GT1)
        with mock.patch.object(client.KTC, '_send_value', value), mock.patch.object(client.KTC, '_send_acks', acks):
            with self.assertRaisesRegex(KTCError, 'already on its way'):
                k.write(plan, verify=0)
            with self.assertRaisesRegex(KTCError, 'already on its way'):
                k.acknowledge(ack)
        self.assertEqual(calls, ['value', 'acks'])

    def test_a_broken_error_answer_is_a_ktc_error(self):
        for mode in ('cut', 'deep'):
            with self.subTest(mode):
                k = self.ktc().login()
                self.stub.spoil['GetCoreVersion'] = [mode]
                with self.assertRaises(KTCError):
                    k.whoami()

    def test_a_failure_after_the_send_is_a_note_on_the_outcome(self):
        k = self.ktc()
        plan = self.plan(k=k)
        real = client.KTC.call

        def call(self, service, method, **args):
            if method == 'UnloadFlowChart':
                raise RuntimeError('the socket went away')
            return real(self, service, method, **args)
        with mock.patch.object(client.KTC, 'call', call):
            res = k.write(plan, verify=0)
        self.assertEqual((res['accepted'], len(self.stub.writes)), (True, 1))
        self.assertIn('the socket went away', res['note'])

    def test_a_read_back_that_fails_in_any_way_does_not_hide_the_write(self):
        k = self.ktc()
        plan = self.plan(k=k)
        real = client.KTC._init

        def init(self, *args):
            if self is k and len(self_writes()) == 1:
                raise RuntimeError('read-back broke')
            return real(self, *args)
        self_writes = lambda: self.stub.writes  # noqa: E731
        with mock.patch.object(client.KTC, '_init', init):
            res = k.write(plan)
        self.assertEqual((res['accepted'], res['verified'], len(self.stub.writes)), (True, False, 1))
        self.assertNotIn('read-back broke', res['note'])
        self.assertEqual(self.log()[-1]['state'], 'not_seen')

    def test_an_answer_without_error_string_leaves_the_outcome_open(self):
        for mode in ('noerr', 'null'):
            with self.subTest(mode):
                self.stub.field(501).update(value='52', text='52,0 °C', pending=None)
                with self.assertRaisesRegex(KTCUnconfirmed, 'may or may not'):
                    k = self.ktc()
                    plan = self.plan(k=k)
                    self.stub.spoil['WriteSingleValue'] = [mode]
                    k.write(plan)
                self.assertEqual(self.log()[-1]['state'], 'unknown')

    def test_a_log_that_fails_after_an_open_outcome_is_said(self):
        k = self.ktc()
        plan = self.plan(k=k)

        def break_log():
            os.remove(self.audit)
            os.mkdir(self.audit)
        self.stub.on_write = break_log
        self.stub.spoil['WriteSingleValue'] = ['error']
        with self.assertRaisesRegex(KTCUnconfirmed, 'may or may not.*log of writes could not be written afterwards'):
            k.write(plan)


class ReadBackTest(Guarded):
    def test_an_answer_about_another_variable_is_no_proof(self):
        k = self.ktc()
        plan = self.plan(k=k)
        self.stub.on_write = lambda: self.stub.field(501).update(variable='RC.Other')
        res = k.write(plan)
        self.assertEqual((res['accepted'], res['verified']), (True, False))
        self.assertEqual(self.log()[-1]['state'], 'not_seen')

    def test_a_third_value_on_the_plant_is_said_whatever_the_answer_showed(self):
        self.stub.write_lands = '555'
        self.stub.write_shows = ''
        k = self.ktc()
        res = k.write(self.plan(55.5, k=k))
        self.assertEqual(res['verified'], False)
        self.assertRegex(res['warning'], '555.*neither.*mis-scaled')
        self.assertEqual(res['plant_shows'], '555,0 °C')

    def test_a_higher_value_is_not_the_value_asked_for(self):
        self.stub.write_lands = '60'
        k = self.ktc()
        self.assertFalse(k.write(self.plan(55, k=k))['verified'])

    def test_the_wire_value_is_what_the_log_says_was_sent(self):
        k = self.ktc()
        k.write(self.plan('A-Larm', 'RC.AlarmPriority', k=k))
        self.assertEqual((self.log()[0]['to'], self.log()[0]['sends']), ('A-Larm', '3'))


class SingleUseTest(Guarded):
    def test_a_plan_is_sent_once(self):
        self.stub.write_lag = 10 ** 6
        k = self.ktc()
        plan = self.plan(k=k)
        k.write(plan, verify=0)
        with self.assertRaisesRegex(KTCError, 'used already'):
            k.write(plan, verify=0)
        self.assertEqual(len(self.stub.writes), 1)

    def test_one_plan_in_several_threads_is_sent_once(self):
        self.stub.write_lag = 10 ** 6
        plan = self.plan()

        def go():
            k = client.KTC()
            with contextlib.suppress(KTCError):
                k.write(plan, verify=0)
            k.logout()
        threads = [threading.Thread(target=go) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.stub.writes), 1)

    def test_an_acknowledgement_plan_is_sent_once(self):
        k = self.ktc()
        plan = k.prepare_acknowledge(VC, GT1)
        k.acknowledge(plan)
        with self.assertRaisesRegex(KTCError, 'used already'):
            k.acknowledge(plan)
        self.assertEqual(len(self.stub.acks), 1)

    def test_a_dict_that_is_no_plan(self):
        k = self.ktc()
        plan = dict(self.plan(k=k))
        del plan['_id']
        with self.assertRaisesRegex(KTCError, 'not a plan'):
            k.write(plan)


class SecondAcknowledgementTest(Guarded):
    def test_an_alarm_this_program_acknowledged_is_warned_about(self):
        k = self.ktc()
        k.acknowledge(k.prepare_acknowledge(VC, GT1))
        again = self.ktc().prepare_acknowledge(VC, GT1)
        self.assertRegex(again['warning'], 'Regleravvikelse Kvittera.*acknowledged by this program.*accepted')
        self.assertNotIn('warning', self.ktc().prepare_acknowledge(VC, 'FV1-GT1', 'Hög'))


class LastWriteCountsTest(Guarded):
    def test_the_last_write_of_a_variable_is_the_pending_one(self):
        self.stub.write_lag = 10 ** 6
        k = self.ktc()
        k.write(self.plan(55, k=k), verify=0)
        k.write(self.plan(54, k=k), verify=0)
        self.assertEqual([w['value'] for w in k.pending_writes()], [54])


class LogTest(Guarded):
    def test_the_sending_line_is_on_disk_before_the_send(self):
        synced = []
        real = os.fsync
        with mock.patch.object(client.os, 'fsync', side_effect=lambda fd: (synced.append(fd), real(fd))):
            self.stub.on_write = lambda: synced.append('send')
            k = self.ktc()
            k.write(self.plan(k=k), verify=0)
        self.assertGreaterEqual(synced.index('send'), 2)          # the file, and its new folder

    def test_a_log_under_proc_sys_or_dev_is_refused(self):
        link = os.path.join(self.tmp.name, 'link')
        os.symlink('/proc/self/comm', link)
        shm = f'/dev/shm/ktc-writes-test-{os.getpid()}.jsonl'
        for path in ('/proc/self/comm', '/sys/kernel/x.jsonl', shm, link):
            with self.subTest(path):
                os.environ['KTC_AUDIT'] = path
                with self.assertRaisesRegex(KTCError, 'cannot be written.*nothing is sent without it'):
                    self.ktc().write(self.plan())
        self.assertEqual(self.sent('WriteSingleValue'), [])
        self.assertFalse(os.path.exists(shm))


class SecretTest(Guarded):
    def forms(self, value):
        b = value.encode()
        return [value, urllib.parse.quote(value), urllib.parse.quote_plus(value), json.dumps(value)[1:-1],
                base64.b64encode(b).decode(), b.hex()]

    def test_an_error_that_repeats_the_login_is_scrubbed(self):
        self.stub.spoil['Login'] = ['echo']
        res, text = self.tool('ktc_whoami')
        self.assertTrue(res['isError'])
        self.assertIn('Invalid JSON primitive', text)
        for form in self.forms(PASSWORD):
            self.assertNotIn(form, text)

    def test_an_error_that_repeats_the_session_guid_is_scrubbed_in_the_answer_and_the_log(self):
        res, text = self.tool('ktc_set_value', system=VC, component=GT1, block='RC', variable='Setting', value=55)
        token = json.loads(text)['confirm_token']
        guid = next(iter(self.stub.sessions.values()))['guid']
        cookie = next(iter(self.stub.sessions))
        self.stub.spoil['WriteSingleValue'] = ['echo']
        res, text = self.tool('ktc_set_value', system=VC, component=GT1, block='RC', variable='Setting', value=55, confirm_token=token)
        with open(self.audit, encoding='utf-8') as fh:
            log = fh.read()
        self.assertIn('may or may not', text)
        for form in self.forms(guid) + self.forms(cookie):
            self.assertNotIn(form, text)
            self.assertNotIn(form, log)

    def test_the_session_cookie_is_a_secret(self):
        self.ktc().login()
        cookie = next(iter(self.stub.sessions))
        for form in self.forms(cookie):
            self.assertNotIn(form, client.scrub(f'the portal said: {form}'))

    def test_the_configuration_does_not_show_the_password(self):
        self.assertNotIn(PASSWORD, repr(self.ktc().config))


class McpEdgeTest(Guarded):
    ARGS = {'system': VC, 'component': GT1, 'block': 'RC', 'variable': 'Setting', 'value': 55}

    def preview(self):
        return json.loads(self.tool('ktc_set_value', **self.ARGS)[1])

    def test_a_call_without_an_id_runs_nothing(self):
        token = self.preview()['confirm_token']
        req = {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'ktc_set_value', 'arguments': dict(self.ARGS, confirm_token=token)}}
        out = io.StringIO()
        with mock.patch.object(server.sys, 'stdin', io.StringIO(json.dumps(req) + '\n' + json.dumps(dict(req, id=None)) + '\n')), \
                mock.patch.object(server.sys, 'stdout', out):
            server.serve()
        self.assertEqual((self.stub.writes, out.getvalue()), ([], ''))
        self.assertIsNone(server.handle(req))

    def test_an_unknown_argument_is_an_error(self):
        token = self.preview()['confirm_token']
        res, text = self.tool('ktc_set_value', **self.ARGS, confirm_tokn=token)
        self.assertTrue(res['isError'])
        self.assertIn('confirm_tokn', text)
        res, text = self.tool('ktc_set_value', **self.ARGS, confirm_token=token, extra=1)
        self.assertTrue(res['isError'])
        self.assertIn('has no argument extra', text)
        self.assertEqual(self.stub.writes, [])

    def test_every_schema_closes_its_arguments(self):
        tools = server.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})['tools']
        self.assertTrue(all(t['inputSchema']['additionalProperties'] is False for t in tools))

    def test_odd_shapes_give_a_clean_error(self):
        for params in ([], 'x', {'name': {'x': 1}}, {'name': ['ktc_whoami']}, {'name': 'ktc_whoami', 'arguments': []},
                       {'name': 'ktc_whoami', 'arguments': 'x'}):
            with self.subTest(params):
                res = server.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': params})
                self.assertTrue(res['isError'])
                self.assertNotRegex(res['content'][0]['text'], r'^\w+Error:')

    def test_a_token_of_the_wrong_type(self):
        self.preview()
        for token in (0, True, [], {'x': 1}, '', 1.5):
            with self.subTest(token):
                res, text = self.tool('ktc_set_value', **self.ARGS, confirm_token=token)
                self.assertTrue(res['isError'])
                self.assertIn('confirm_token', text)
        self.assertEqual(self.stub.writes, [])

    def test_a_wait_of_the_wrong_type(self):
        for wait in ('abc', True, [1]):
            with self.subTest(wait):
                res, text = self.tool('ktc_values', system=VC, wait=wait)
                self.assertTrue(res['isError'])
                self.assertIn('wait', text)
                self.assertNotRegex(text, r'^\w+Error:')

    def test_the_writes_switch_is_read_at_every_preview_and_send(self):
        token = self.preview()['confirm_token']
        switch_writes(self.tmp.name, '0')
        res, text = self.tool('ktc_set_value', **self.ARGS, confirm_token=token)
        self.assertTrue(res['isError'])
        self.assertIn('switched off', text)
        self.assertNotIn('confirm_token', self.preview())
        switch_writes(self.tmp.name, '1')
        token = self.preview()['confirm_token']
        self.tool('ktc_set_value', **self.ARGS, confirm_token=token)
        self.assertEqual(len(self.stub.writes), 1)

    def test_a_token_lives_five_minutes(self):
        token = self.preview()['confirm_token']
        now = server.time.monotonic()
        with mock.patch.object(server.time, 'monotonic', return_value=now + 301):
            res, _ = self.tool('ktc_set_value', **self.ARGS, confirm_token=token)
        self.assertTrue(res['isError'])
        token = self.preview()['confirm_token']
        with mock.patch.object(server.time, 'monotonic', return_value=server.time.monotonic() + 290):
            res, _ = self.tool('ktc_set_value', **self.ARGS, confirm_token=token)
        self.assertNotIn('isError', res)

    def test_a_newer_preview_with_another_value_retires_the_older_token(self):
        first = self.preview()['confirm_token']
        self.tool('ktc_set_value', **dict(self.ARGS, value=56))
        res, text = self.tool('ktc_set_value', **self.ARGS, confirm_token=first)
        self.assertTrue(res['isError'])
        self.assertIn('replaced by a newer preview', text)
        self.assertEqual(self.stub.writes, [])

    def test_the_texts_say_what_the_code_does(self):
        tools = {t[0]: t for t in server.TOOLS}
        self.assertIn('(60)', server.WAIT['description'])
        self.assertIn('ktc_alarm_list', server.ALARM_NOTE)
        self.assertNotIn('not read by this version', server.ALARM_NOTE)
        self.assertIn('reason', tools['ktc_alarm_list'][1])


class NumberTest(unittest.TestCase):
    def number(self, value, decimals=1):
        return client.wire_value('number', {'InternalTag': 'RC.Setting', 'NoOfDecimals': decimals}, value)[1]

    def test_an_integral_float_and_a_json_exponent(self):
        self.assertEqual((self.number(55.0), self.number(1e3, 0), self.number(json.loads('1e3'), 0)), ('55', '1000', '1000'))
        with self.assertRaisesRegex(KTCError, 'plain number'):
            self.number('1e3')

    def test_a_thousands_separator_is_refused(self):
        for value in ('1,000', '1.000', '-12,500', '999,999'):
            with self.subTest(value):
                with self.assertRaisesRegex(KTCError, 'thousands'):
                    self.number(value, 3)
        self.assertEqual((self.number('0,125', 3), self.number('1234,567', 3), self.number('1,5', 3)), ('0.125', '1234.567', '1.5'))

    def test_twelve_digits_and_no_more(self):
        self.assertEqual(self.number('123456789012', 0), '123456789012')
        with self.assertRaisesRegex(KTCError, 'plain number'):
            self.number('1234567890123', 0)

    def test_a_switch_word_never_means_the_other_state(self):
        init = {'InternalTag': 'X.On', 'TextBoolUserDefRes': ['True', 'False']}
        for word in ('true', 'false', 'TRUE'):
            with self.subTest(word):
                with self.assertRaisesRegex(KTCError, 'could mean'):
                    client.wire_value('switch', init, word)
        self.assertEqual((client.wire_value('switch', init, True)[1], client.wire_value('switch', init, False)[1]), ('True', 'False'))
        init = {'InternalTag': 'X.On', 'TextBoolUserDefRes': ['Blockerad', 'Aktiverad']}
        self.assertEqual([client.wire_value('switch', init, w)[1] for w in ('true', 'blockerad', 'Aktiverad')], ['True', 'False', 'True'])
        with self.assertRaisesRegex(KTCError, 'could mean'):
            client.wire_value('switch', {'InternalTag': 'X.On', 'TextBoolUserDefRes': ['På', 'På']}, 'på')


class WaitTest(Guarded):
    def dead(self, n):
        """n signals of the picture that never get a value."""
        for c in self.stub.plant:
            for i, (tag, variable, value, shown) in enumerate(c['signals']):
                if value is not None and n > 0:
                    c['signals'][i] = (tag, variable, None, shown)
                    n -= 1

    def test_a_picture_with_many_dead_signals_returns_once_nothing_more_comes(self):
        self.dead(13)
        os.environ.update(KTC_WAIT='20', KTC_SETTLE='0.2')
        started = time.monotonic()
        r = self.ktc().values(VC)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual((r['settled'], r['counts']['without_value']), (True, 17))
        self.assertRegex(r['note'], '17 of 30 signals have no value')

    def test_the_wait_still_ends_it(self):
        self.stub.ready_after[9002] = 10 ** 6
        os.environ.update(KTC_WAIT='0.2', KTC_SETTLE='10')
        started = time.monotonic()
        r = self.ktc().values(VC)
        self.assertLess(time.monotonic() - started, 3)
        self.assertFalse(r['settled'])

    def test_a_dialog_waits_for_its_value_beyond_the_settle_time(self):
        self.stub.dialog_ready_after = 8
        os.environ.update(KTC_WAIT='5', KTC_SETTLE='0.01')
        self.assertEqual(self.plan()['current']['value'], 52)

    def test_settle_is_a_setting(self):
        os.environ['KTC_SETTLE'] = '7'
        self.assertEqual(client.load_config().settle, 7.0)
        del os.environ['KTC_SETTLE']
        self.assertEqual(client.load_config().settle, 15.0)


class AlarmPagingTest(Guarded):
    def many(self, n, history=False):
        rows = [{'id': 8000 + i, 'state': 'active', 'priority': 'B', 'system': ('Brf Exempel', 'Värmecentral'), 'tag': f'T{i:03d}',
                 'text': f'Larm {i}', 'raised': f'2026-12-09 10:{i // 60:02d}:{i % 60:02d}', 'returned': '2026-12-09 11:00:00'}
                for i in range(n)]
        if history:
            self.stub.desk.history = rows
        else:
            self.stub.desk.alarms = rows

    def on_post(self, n, change):
        desk, real, count = self.stub.desk, self.stub.desk.postback, [0]

        def postback(session, form, headers, base):
            count[0] += 1
            if count[0] in n:
                change()
            return real(session, form, headers, base)
        desk.postback = postback

    def tags(self, out):
        return [a['tag'] for a in out['alarms']]

    def test_an_alarm_that_arrives_while_paging_is_read_again(self):
        self.many(25)
        self.on_post({2}, lambda: self.stub.desk.alarms.insert(0, dict(self.stub.desk.alarms[0], id=1, tag='NEW')))
        out = self.ktc().alarms()
        self.assertEqual((len(out['alarms']), len(set(self.tags(out))), out['complete']), (26, 26, True))
        self.assertEqual(self.tags(out)[0], 'NEW')

    def test_a_list_that_keeps_moving_is_not_complete(self):
        self.many(25)
        rows = self.stub.desk.alarms
        self.on_post(set(range(2, 50)), lambda: rows.insert(0, dict(rows[0], id=len(rows), tag=f'NEW{len(rows)}')))
        out = self.ktc().alarms()
        self.assertFalse(out['complete'])
        self.assertIn('changed while', out['reason'])
        self.assertEqual(len(self.tags(out)), len(set(self.tags(out))))

    def test_an_alarm_that_leaves_while_paging(self):
        self.many(25)
        self.on_post({2}, lambda: self.stub.desk.alarms.pop(0))
        out = self.ktc().alarms()
        self.assertEqual((self.tags(out), out['complete']), ([f'T{i:03d}' for i in range(1, 25)], True))

    def test_an_alarm_that_leaves_further_down_is_seen_by_the_count(self):
        self.many(25)
        self.stub.desk.info = True
        self.on_post({3}, lambda: self.stub.desk.alarms.pop(12))
        out = self.ktc().alarms()
        self.assertEqual((len(out['alarms']), out['complete']), (24, True))
        self.assertNotIn('T012', self.tags(out))
        self.assertIn('T020', self.tags(out))

    def test_a_pager_that_shows_ten_numbers_at_a_time(self):
        self.many(150, history=True)
        self.stub.desk.window = 10
        out = self.ktc().alarms(history=True, limit=500)
        self.assertEqual((len(out['alarms']), len(set(self.tags(out))), out['complete']), (150, 150, True))

    def test_complete_says_why_not(self):
        self.many(25)
        out = self.ktc().alarms(limit=5)
        self.assertEqual(out['complete'], False)
        self.assertIn('limit', out['reason'])
        self.assertNotIn('reason', self.ktc().alarms())


if __name__ == '__main__':
    unittest.main()
