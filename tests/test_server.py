"""The MCP server against the stub portal: tools, cache, kept session, JSON-RPC."""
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
from stub_portal import CUSTOMER, PASSWORD, USER, StubPortal, deep_tree, switch_writes  # noqa: E402


class Base(unittest.TestCase):
    extra_env = {}

    def setUp(self):
        self.stub = StubPortal()
        self.addCleanup(self.stub.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {'HOME': self.tmp.name, 'KTC_URL': self.stub.url, 'KTC_CUSTOMER': CUSTOMER, 'KTC_USER': USER,
               'KTC_PASSWORD': PASSWORD, 'KTC_POLL': '0.01', 'KTC_WAIT': '0.3', 'KTC_SETTLE': '0.05', **self.extra_env}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        server.reset()
        self.addCleanup(server.reset)

    def loads(self):
        return self.stub.methods().count('LoadFlowChart')

    def rpc(self, method, **params):
        return server.handle({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})

    def tool(self, name, **args):
        res = self.rpc('tools/call', name=name, arguments=args)
        return res, res['content'][0]['text']


class ToolsTest(Base):
    def test_the_tools_there_are(self):
        names = [t['name'] for t in self.rpc('tools/list')['tools']]
        self.assertEqual(names, ['ktc_whoami', 'ktc_systems', 'ktc_summary', 'ktc_values', 'ktc_alarm_counts',
                                 'ktc_alarms', 'ktc_alarm_list', 'ktc_graphs', 'ktc_documents', 'ktc_component',
                                 'ktc_block', 'ktc_set_value', 'ktc_acknowledge_alarm', 'ktc_write_log'])

    def test_values_of_a_system(self):
        out = server.t_values({'system': 'värmecentral'})
        self.assertEqual((out['counts']['signals'], out['counts']['in_alarm'], len(out['components'])), (30, 3, 14))

    def test_values_narrowed_to_components(self):
        out = server.t_values({'system': 'varmecentral', 'component': 'fv1-gt'})
        self.assertEqual([c['component'] for c in out['components']], ['FV1-GT1', 'FV1-GT2'])
        self.assertEqual(out['counts']['signals'], 30)

    def test_summary_is_text(self):
        res, text = self.tool('ktc_summary', system='Värmecentral')
        self.assertNotIn('isError', res)
        self.assertTrue(text.startswith('Värmecentral, read '))
        self.assertIn('In alarm: VV1-GT1 (AlarmStatus 12)', text)

    def test_alarms_of_one_system(self):
        out = server.t_alarms({'system': 'Värmecentral'})
        self.assertEqual(out['counts']['active_unacknowledged'], 2)
        self.assertEqual([(p['system'], p['component'], p['field'], p['code']) for p in out['points_in_alarm']],
                         [('Brf Exempel / Värmecentral', 'FV1-GT1', 'AlarmSensorStatus', 33),
                          ('Brf Exempel / Värmecentral', 'FV1-GT2', 'AlarmSensorStatus', 35),
                          ('Brf Exempel / Värmecentral', 'VV1-GT1', 'AlarmStatus', 12)])
        self.assertEqual(out['systems_read'], [{'system': 'Brf Exempel / Värmecentral', 'settled': True, 'without_value': 4}])
        self.assertIn('alarm list', out['note'])

    def test_alarms_without_a_system_reads_every_system(self):
        out = server.t_alarms({})
        self.assertEqual([s['system'] for s in out['systems_read']], ['Brf Exempel / Ventilation', 'Brf Exempel / Värmecentral'])
        self.assertEqual(self.loads(), 2)

    def test_alarms_of_a_bigger_tree_skip_what_has_no_values(self):
        self.stub.tree = deep_tree()
        out = server.t_alarms({})
        self.assertEqual([(s['system'], s.get('settled'), 'error' in s) for s in out['systems_read']], [
            ('Fastigheter AB / Hus A', True, False), ('Fastigheter AB / Hus A / Värmecentral', True, False),
            ('Fastigheter AB / Hus A / Ventilation', True, False), ('Fastigheter AB / Hus B', True, False),
            ('Fastigheter AB / Hus B / Värmecentral', True, False), ('Fastigheter AB / Arkiv', None, True)])
        self.assertEqual({p['system'] for p in out['points_in_alarm']}, {
            'Fastigheter AB / Hus A / Värmecentral', 'Fastigheter AB / Hus A / Ventilation', 'Fastigheter AB / Hus B / Värmecentral'})

    def test_whoami_systems_graphs_documents(self):
        self.assertEqual(server.t_whoami({})['user'], 'Test Operator')
        self.assertEqual(len(server.t_systems({})), 3)
        self.assertEqual(server.t_graphs({'system': 'Värmecentral'})[0], {'name': 'Energi per dygn', 'id': 8101})
        self.assertEqual(server.t_documents({'system': 'Värmecentral'})[0]['name'], 'drift.och.skötsel.pdf')

    def test_no_tool_sends_anything_outside_the_read_list(self):
        have = {'system': 'Värmecentral', 'component': 'VV1-GT1', 'block': 'RC', 'variable': 'RC.Setting', 'value': 55}
        for name, _, props, _, fn in server.TOOLS:
            fn({k: v for k, v in have.items() if k in props})
        server.close_session()
        self.assertEqual(set(self.stub.methods()) - set().union(*client.ALLOWED.values()), set())
        self.assertEqual((self.stub.writes, self.stub.acks), ([], []))


class CacheTest(Base):
    def test_a_repeated_question_does_not_load_the_picture_again(self):
        first = server.t_values({'system': 'Värmecentral'})
        second = server.t_values({'system': 'värmecentral', 'component': 'GT1'})
        server.t_summary({'system': 'Värmecentral'})
        self.assertEqual(self.loads(), 1)
        self.assertNotIn('cache_age_seconds', first)
        self.assertIn('cache_age_seconds', second)

    def test_refresh_reads_again(self):
        server.t_values({'system': 'Värmecentral'})
        server.t_values({'system': 'Värmecentral', 'refresh': True})
        self.assertEqual(self.loads(), 2)

    def test_an_old_reading_is_not_reused(self):
        server.t_values({'system': 'Värmecentral'})
        for nav, (at, waited, reading) in list(server._cache.items()):
            server._cache[nav] = (at - 3600, waited, reading)
        server.t_values({'system': 'Värmecentral'})
        self.assertEqual(self.loads(), 2)

    def test_an_unsettled_reading_is_read_again_when_a_longer_wait_is_asked_for(self):
        self.stub.ready_after[9003] = 10 ** 6
        server.t_values({'system': 'Ventilation', 'wait': 0.03})
        server.t_values({'system': 'Ventilation', 'wait': 0.03})
        self.assertEqual(self.loads(), 1)
        server.t_values({'system': 'Ventilation', 'wait': 0.06})
        self.assertEqual(self.loads(), 2)

    def test_the_wait_has_an_upper_limit(self):
        with self.assertRaisesRegex(client.KTCError, 'at most 180'):
            server.t_values({'system': 'Värmecentral', 'wait': 900})


class SessionTest(Base):
    def test_one_login_serves_several_tool_calls(self):
        server.t_whoami({}), server.t_values({'system': 'Värmecentral'}), server.t_alarm_counts({})
        self.assertEqual(self.stub.logins, 1)
        server.close_session()
        self.assertEqual(self.stub.methods()[-1], 'AbandonSession')

    def test_a_session_the_portal_dropped_is_replaced(self):
        server.t_whoami({})
        self.stub.expire_sessions()
        self.assertEqual(server.t_alarm_counts({})['active_acknowledged'], 1)
        self.assertEqual(self.stub.logins, 2)


class NoKeptSessionTest(Base):
    extra_env = {'KTC_SESSION_IDLE': '0'}

    def test_every_call_logs_in_and_out(self):
        server.t_whoami({}), server.t_alarm_counts({})
        self.assertEqual(self.stub.logins, 2)
        self.assertEqual(self.stub.methods().count('AbandonSession'), 2)


class WriteToolsTest(Base):
    extra_env = {'KTC_VERIFY': '0.2'}
    ARGS = {'system': 'Värmecentral', 'component': 'VV1-GT1', 'block': 'RC', 'variable': 'RC.Setting', 'value': 55}
    LABEL = {'system': 'Värmecentral', 'component': 'Belysning gård', 'block': 'TM', 'variable': 'TM.Label'}

    def setUp(self):
        super().setUp()
        switch_writes(self.tmp.name)

    def preview(self, **more):
        return server.t_set_value(dict(self.ARGS, **more))

    def test_component_and_block_tools(self):
        self.assertEqual(server.t_component({'system': 'Värmecentral', 'component': 'VV1-GT1'})['components'][0]['shape'], 180)
        out = server.t_block({'system': 'Värmecentral', 'component': 'VV1-GT1', 'block': 'RC'})
        self.assertEqual({f['variable']: f['value'] for f in out['fields']}['RC.Setting'], 52)

    def test_set_value_is_a_preview_until_the_token_comes_back(self):
        preview = self.preview()
        self.assertEqual((preview['preview'], preview['current'], preview['new'], self.stub.writes),
                         (True, {'value': 52, 'text': '52,0 °C'}, {'value': 55, 'sends': '55'}, []))
        self.assertIn('Nothing has been sent', preview['next'])
        self.assertEqual([k for k in preview if k.startswith('_')], [])
        done = self.preview(confirm_token=preview['confirm_token'])
        self.assertEqual((done['accepted'], done['verified'], self.stub.writes), (True, True, [(501, '55')]))

    def test_a_token_works_once(self):
        token = self.preview()['confirm_token']
        self.preview(confirm_token=token)
        with self.assertRaisesRegex(client.KTCError, 'confirm_token is unknown, used'):
            self.preview(confirm_token=token)
        self.assertEqual(len(self.stub.writes), 1)

    def test_a_token_is_for_one_change_only(self):
        token = self.preview()['confirm_token']
        with self.assertRaisesRegex(client.KTCError, 'belongs to another change'):
            self.preview(value=61, confirm_token=token)
        with self.assertRaisesRegex(client.KTCError, 'confirm_token is unknown, used'):
            server.t_acknowledge_alarm({'system': 'Värmecentral', 'component': 'VV1-GT1', 'confirm_token': token})
        ack = server.t_acknowledge_alarm({'system': 'Värmecentral', 'component': 'VV1-GT1'})['confirm_token']
        with self.assertRaisesRegex(client.KTCError, 'confirm_token is unknown, used'):
            self.preview(confirm_token=ack)
        self.assertEqual((self.stub.writes, self.stub.acks), ([], []))

    def test_the_confirming_call_names_the_very_same_value(self):
        token = server.t_set_value(dict(self.LABEL, value='Gard'))['confirm_token']
        with self.assertRaisesRegex(client.KTCError, 'belongs to another change'):
            server.t_set_value(dict(self.LABEL, value='GÅRD', confirm_token=token))
        token = self.preview()['confirm_token']
        with self.assertRaisesRegex(client.KTCError, 'belongs to another change'):
            self.preview(value='55', confirm_token=token)
        self.assertEqual(self.stub.writes, [])
        self.preview(variable='rc.setting', component='vv1-gt1', confirm_token=token)      # names may be spelled loosely
        self.assertEqual(self.stub.writes, [(501, '55')])

    def test_a_newer_preview_retires_the_older_token(self):
        first = self.preview()['confirm_token']
        second = self.preview(variable='Setting')['confirm_token']
        with self.assertRaisesRegex(client.KTCError, 'replaced by a newer preview'):
            self.preview(confirm_token=first)
        self.preview(variable='Setting', confirm_token=second)
        self.assertEqual(len(self.stub.writes), 1)

    def test_an_open_outcome_is_said_and_warned_about(self):
        token = self.preview()['confirm_token']
        self.stub.spoil['WriteSingleValue'] = ['error']
        with self.assertRaisesRegex(client.KTCUnconfirmed, 'may or may not have been made'):
            self.preview(confirm_token=token)
        self.stub.field(501).update(value='52', text='52,0 °C', pending=None)
        again = self.preview()
        self.assertRegex(again['warning'], 'outcome is not known')
        self.assertIn('and the warning', again['next'])
        self.assertEqual(len(self.stub.writes), 1)

    def test_a_pending_write_outlives_the_server(self):
        self.stub.write_lag = 10 ** 6
        self.preview(confirm_token=self.preview()['confirm_token'], verify_wait=0)
        server.reset()
        fields = {f['variable']: f for f in server.t_block({'system': 'Värmecentral', 'component': 'VV1-GT1', 'block': 'RC'})['fields']}
        self.assertEqual(fields['RC.Setting']['pending_write']['value'], 55)
        self.assertEqual([w['variable'] for w in server.t_write_log({})['not_seen_yet']], ['RC.Setting'])

    def test_a_token_expires(self):
        token = self.preview()['confirm_token']
        with mock.patch.object(server.time, 'monotonic', return_value=server.time.monotonic() + 3600):
            with self.assertRaisesRegex(client.KTCError, 'confirm_token is unknown, used'):
                self.preview(confirm_token=token)
        self.assertEqual(self.stub.writes, [])

    def test_a_made_up_token(self):
        with self.assertRaisesRegex(client.KTCError, 'confirm_token is unknown'):
            self.preview(confirm_token='deadbeef')

    def test_a_write_drops_the_cached_reading(self):
        server.t_values({'system': 'Värmecentral'})
        self.preview(confirm_token=self.preview()['confirm_token'])
        self.assertEqual(server._cache, {})

    def test_a_slow_plant_shows_as_a_pending_write(self):
        self.stub.write_lag = 10 ** 6
        done = self.preview(confirm_token=self.preview()['confirm_token'], verify_wait=0.03)
        self.assertEqual((done['accepted'], done['verified']), (True, False))
        fields = {f['variable']: f for f in server.t_block({'system': 'Värmecentral', 'component': 'VV1-GT1', 'block': 'RC'})['fields']}
        self.assertEqual((fields['RC.Setting']['value'], fields['RC.Setting']['pending_write']['value']), (52, 55))
        self.assertNotIn('pending_write', fields['RC.AlarmDelay'])
        self.assertIn('already sent', self.preview()['warning'])
        self.assertEqual(len(self.stub.writes), 1)

    def test_a_pending_write_is_forgotten_once_the_plant_shows_it(self):
        self.stub.write_lag = 2
        self.preview(confirm_token=self.preview()['confirm_token'], verify_wait=0)
        for _ in range(3):
            fields = {f['variable']: f for f in server.t_block({'system': 'Värmecentral', 'component': 'VV1-GT1', 'block': 'RC'})['fields']}
        self.assertEqual(fields['RC.Setting']['value'], 55)
        self.assertNotIn('pending_write', fields['RC.Setting'])

    def test_an_alarm_is_acknowledged_after_a_preview(self):
        args = {'system': 'Värmecentral', 'component': 'VV1-GT1'}
        preview = server.t_acknowledge_alarm(dict(args))
        self.assertEqual((preview['acknowledges'], self.stub.acks), (['Regleravvikelse Kvittera'], []))
        done = server.t_acknowledge_alarm(dict(args, confirm_token=preview['confirm_token']))
        self.assertEqual((done['acknowledged'], self.stub.acks), (['Regleravvikelse Kvittera'], [(4380, 3001)]))

    def test_one_alarm_of_several_is_named(self):
        two = next(c['component'] or str(c['shape']) for c in server.t_component({'system': 'Värmecentral'})['components']
                   if c['shape'] == 124)
        args = {'system': 'Värmecentral', 'component': two, 'alarm': 'Högtemperatur'}
        with self.assertRaisesRegex(client.KTCError, '2 alarms'):
            server.t_acknowledge_alarm({'system': 'Värmecentral', 'component': two})
        token = server.t_acknowledge_alarm(dict(args))['confirm_token']
        with self.assertRaisesRegex(client.KTCError, 'belongs to another change'):
            server.t_acknowledge_alarm(dict(args, alarm='all', confirm_token=token))
        token = server.t_acknowledge_alarm(dict(args))['confirm_token']
        server.t_acknowledge_alarm(dict(args, confirm_token=token))
        self.assertEqual(self.stub.acks, [(4382, 3003)])

    def test_the_log_of_writes(self):
        self.assertEqual(server.t_write_log({})['entries'], [])
        self.preview(confirm_token=self.preview()['confirm_token'])
        log = server.t_write_log({})
        self.assertEqual([(e['event'], e['variable'], e['state']) for e in log['entries']],
                         [('set_value', 'RC.Setting', s) for s in ('sending', 'accepted', 'seen')])
        self.assertEqual(log['not_seen_yet'], [])
        with open(log['file'], 'a', encoding='utf-8') as fh:
            fh.write('{"event": "set_va')
        self.assertEqual(len(server.t_write_log({})['entries']), 3)
        self.assertEqual(len(server.t_write_log({'limit': 1})['entries']), 1)

    def test_what_is_needed_is_asked_for(self):
        with self.assertRaisesRegex(client.KTCError, 'variable is needed'):
            server.t_set_value({'system': 'Värmecentral', 'component': 'VV1-GT1', 'block': 'RC', 'value': 55})


class RobustnessTest(Base):
    def test_a_line_that_is_no_request_does_not_end_the_server(self):
        out = io.StringIO()
        lines = '[]\n5\n"x"\nnull\n{"jsonrpc": "2.0", "id": 7, "method": "ping"}\n'
        with mock.patch.object(server.sys, 'stdin', io.StringIO(lines)), mock.patch.object(server.sys, 'stdout', out):
            server.serve()
        self.assertEqual(json.loads(out.getvalue().strip().splitlines()[-1]), {'jsonrpc': '2.0', 'id': 7, 'result': {}})

    def test_the_tools_say_which_of_them_change_the_plant(self):
        hints = {t['name']: t['annotations'] for t in self.rpc('tools/list')['tools']}
        changing = {n for n, h in hints.items() if not h['readOnlyHint']}
        self.assertEqual(changing, {'ktc_set_value', 'ktc_acknowledge_alarm'})
        self.assertTrue(all(hints[n]['destructiveHint'] for n in changing))


class WritesOffToolsTest(Base):
    def test_a_preview_comes_without_a_token(self):
        preview = server.t_set_value(dict(WriteToolsTest.ARGS))
        self.assertEqual((preview['new']['sends'], 'confirm_token' in preview), ('55', False))
        self.assertIn('KTC_WRITES=1', preview['next'])

    def test_whoami_says_that_writes_are_off(self):
        self.assertTrue(server.t_whoami({})['client'].endswith('writes off'))


class RpcTest(Base):
    def test_initialize(self):
        res = self.rpc('initialize', protocolVersion='2025-06-18')
        self.assertEqual((res['serverInfo']['name'], res['protocolVersion']), ('ktc-scada', '2025-06-18'))
        self.assertIn('confirm_token', res['instructions'])

    def test_a_tool_result_is_json_text(self):
        res, text = self.tool('ktc_alarm_counts')
        self.assertEqual(json.loads(text)['active_unacknowledged'], 2)

    def test_a_portal_error_is_a_tool_error(self):
        res, text = self.tool('ktc_values', system='Pannrum')
        self.assertEqual((res['isError'], text.startswith("KTC error: no system 'Pannrum'")), (True, True))

    def test_an_unknown_tool(self):
        res, text = self.tool('ktc_write_value')
        self.assertEqual((res['isError'], text), (True, 'unknown tool ktc_write_value'))

    def test_an_unknown_method(self):
        with self.assertRaises(LookupError):
            self.rpc('resources/list')


if __name__ == '__main__':
    unittest.main()
