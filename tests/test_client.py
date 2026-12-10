"""The client against the stub portal: login, session handling, the read cycle, the allow-list."""
import datetime
import os
import sys
import tempfile
import unittest
import zoneinfo
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ktc_scada import client  # noqa: E402
from ktc_scada.client import KTC, KTCError  # noqa: E402
from stub_portal import CUSTOMER, FLOW, PASSWORD, USER, StubPortal, deep_tree  # noqa: E402

STHLM = zoneinfo.ZoneInfo('Europe/Stockholm')
NOW = datetime.datetime(2026, 12, 9, 14, 26, 0, tzinfo=STHLM)


class Base(unittest.TestCase):
    def setUp(self):
        self.stub = StubPortal()
        self.addCleanup(self.stub.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {'HOME': self.tmp.name, 'KTC_URL': self.stub.url, 'KTC_CUSTOMER': CUSTOMER, 'KTC_USER': USER,
               'KTC_PASSWORD': PASSWORD, 'KTC_POLL': '0.01', 'KTC_WAIT': '0.3', 'KTC_SETTLE': '0.05'}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ktc(self):
        k = KTC(clock=lambda: NOW)
        self.addCleanup(k.logout)
        return k


class LoginTest(Base):
    def test_login_reads_the_start_page(self):
        k = self.ktc().login()
        self.assertEqual((k.home['user'], k.home['customer'], self.stub.logins, self.stub.form_posts), ('Test Operator', CUSTOMER, 1, 1))

    def test_wrong_password(self):
        os.environ['KTC_PASSWORD'] = 'wrong'
        with self.assertRaisesRegex(KTCError, 'login failed: Felaktigt'):
            self.ktc().login()
        self.assertEqual(self.stub.form_posts, 0)

    def test_a_demanded_password_change_stops_the_login(self):
        self.stub.change_password = True
        with self.assertRaisesRegex(KTCError, 'new password'):
            self.ktc().login()
        self.assertEqual((self.stub.form_posts, self.stub.methods()), (0, ['Login']))

    def test_logout_ends_the_session_on_the_portal(self):
        k = self.ktc().login()
        k.logout()
        self.assertEqual(self.stub.methods()[-1], 'AbandonSession')
        self.assertIsNone(k.home)

    def test_context_manager_logs_in_and_out(self):
        with KTC() as k:
            self.assertEqual(k.home['write_level'], 3)
        self.assertEqual(self.stub.methods(), ['Login', 'AbandonSession'])

    def test_whoami(self):
        who = self.ktc().whoami()
        self.assertEqual((who['user'], who['customer'], who['write_level'], who['portal']['build'], who['session_timeout_minutes']),
                         ('Test Operator', CUSTOMER, 3, 'Manodo Server v3.05.0004', 60))


class AllowListTest(Base):
    def test_every_write_method_is_refused_before_any_request(self):
        k = self.ktc().login()
        sent = len(self.stub.calls)
        for method in sorted(client.NEVER):
            for service in client.SERVICES:
                with self.assertRaisesRegex(KTCError, f'{method} .*never'):
                    k.call(service, method, GUID='x', newValue='1')
        self.assertEqual(len(self.stub.calls), sent)

    def test_a_method_that_is_not_listed_is_refused(self):
        k = self.ktc().login()
        with self.assertRaisesRegex(KTCError, 'not on the list'):
            k.call('flow', 'GetCurrentSignals')
        with self.assertRaisesRegex(KTCError, 'not on the list'):
            k.call('portal', 'LoadFlowChart')
        with self.assertRaisesRegex(KTCError, 'unknown service'):
            k.call('schedule', 'RetrieveScheduleRows')
        self.assertNotIn('GetCurrentSignals', self.stub.methods())

    def test_write_methods_are_not_on_the_allow_list(self):
        allowed = set().union(*client.ALLOWED.values())
        self.assertEqual(allowed & (client.NEVER | client.WRITES), set())
        self.assertEqual(client.WRITES, {'WriteSingleValue', 'WriteAlarmAck'})
        # InitSingleWrite only fills the portal's write dialog with the current value: a read
        self.assertEqual({m for m in allowed if m.startswith(('Write', 'Update', 'Save', 'Delete', 'Set', 'Edit', 'Init'))},
                         {'InitSingleWrite'})

    def test_a_whole_session_of_reads_sends_only_listed_methods(self):
        k = self.ktc()
        k.whoami(), k.systems(), k.values('Värmecentral'), k.alarm_counts(), k.graphs('Värmecentral'), k.documents('Värmecentral')
        k.logout()
        allowed = set().union(*client.ALLOWED.values())
        self.assertEqual(set(self.stub.methods()) - allowed, set())


class SystemsTest(Base):
    def test_systems(self):
        self.assertEqual([(n['name'], n['nav_id'], n['system_id']) for n in self.ktc().systems()],
                         [('Brf Exempel', 9001, 7001), ('Ventilation', 9003, 7003), ('Värmecentral', 9002, 7002)])

    def test_a_system_is_found_by_name_without_case_or_diacritics_and_by_id(self):
        k = self.ktc()
        for given in ('Värmecentral', 'värmecentral', 'VARMECENTRAL', 'varmec', 9002, '9002', 7002):
            self.assertEqual(k.resolve(given)['nav_id'], 9002, given)
        for given in ('Ventilation', 'VENT', 9003, '9003', 7003):
            self.assertEqual(k.resolve(given)['nav_id'], 9003, given)

    def test_an_unknown_system_names_the_ones_there_are(self):
        with self.assertRaisesRegex(KTCError, "no system 'Pannrum'.*Ventilation, Värmecentral"):
            self.ktc().resolve('Pannrum')

    def test_no_system_given_and_several_to_choose_from(self):
        with self.assertRaisesRegex(KTCError, 'which system'):
            self.ktc().resolve(None)


class DeepTreeTest(Base):
    """Another customer: buildings with the same system names, a folder, pictures without values."""

    def setUp(self):
        super().setUp()
        self.stub.tree = deep_tree()

    def test_a_name_that_several_systems_share_asks_for_the_path(self):
        with self.assertRaisesRegex(KTCError, "'Värmecentral' fits several systems: Fastigheter AB / Hus A / Värmecentral, "
                                              "Fastigheter AB / Hus B / Värmecentral"):
            self.ktc().resolve('Värmecentral')

    def test_a_system_is_found_by_the_end_of_its_path(self):
        k = self.ktc()
        for given in ('Hus B / Värmecentral', 'hus b/varmecentral', 'Fastigheter AB / Hus B / Värmecentral', 122):
            self.assertEqual(k.resolve(given)['nav_id'], 122, given)
        self.assertEqual(k.resolve('ventilation')['nav_id'], 112)

    def test_values_of_a_system_two_levels_down(self):
        r = self.ktc().values('Hus A / Värmecentral')
        self.assertEqual((r['system']['path'], r['counts']['signals']), ('Fastigheter AB / Hus A / Värmecentral', 30))

    def test_a_picture_without_live_values_answers_at_once(self):
        r = self.ktc().values('Hus A')
        self.assertEqual((r['counts']['signals'], r['settled']), (0, True))
        self.assertIn('no live values', r['note'])
        self.assertNotIn('GetStatusDetails', self.stub.methods())
        self.assertEqual(self.stub.loaded(), [])

    def test_a_node_without_a_picture_is_an_error_that_names_it(self):
        with self.assertRaisesRegex(KTCError, 'Flödesbild saknas'):
            self.ktc().values('Arkiv')

    def test_no_system_given_lists_the_paths(self):
        with self.assertRaisesRegex(KTCError, 'which system.*Hus A / Värmecentral.*Hus B / Värmecentral'):
            self.ktc().resolve(None)


class ValuesTest(Base):
    def test_all_signals_of_a_picture(self):
        r = self.ktc().values('Värmecentral')
        self.assertEqual(r['system'], {'name': 'Värmecentral', 'path': 'Brf Exempel / Värmecentral', 'nav_id': 9002, 'system_id': 7002})
        self.assertEqual(r['counts'], {'components': 14, 'signals': 30, 'with_value': 26, 'without_value': 4, 'in_alarm': 3})
        self.assertEqual((r['settled'], r['read_at']), (True, '2026-12-09T14:26:00+01:00'))
        self.assertEqual(r['source'], {'name': 'OPC-EXEMPEL (UA)', 'status': 'fresh', 'time': '2026-12-09T14:25:10+01:00'})

    def test_a_signal_carries_number_text_unit_and_time(self):
        comp = {c['component']: c for c in self.ktc().values('Värmecentral')['components']}
        self.assertEqual(comp['VS1-GT1']['signals'][1], {
            'signal': 'EX1.DUC1.AV06.Value', 'variable': 'AV Ingång.Value', 'value': 41.37, 'text': '41,37',
            'unit': '°C', 'time': '2026-12-09T14:25:08+01:00', 'status': 'fresh'})

    def test_alarms_are_named_on_their_component(self):
        comp = {c['component']: c for c in self.ktc().values('Värmecentral')['components']}
        self.assertEqual(comp['VV1-GT1']['alarms'], [{'signal': 'EX1.DUC1.RC02.AlarmStatus', 'field': 'AlarmStatus', 'code': 12}])
        self.assertEqual(comp['FV1-GT1']['alarms'], [{'signal': 'EX1.DUC1.AV01.AlarmSensorStatus', 'field': 'AlarmSensorStatus', 'code': 33}])
        self.assertNotIn('alarms', comp['VS1-GT1'])

    def test_a_signal_without_a_value_is_kept(self):
        comp = {c['component']: c for c in self.ktc().values('Värmecentral')['components']}
        sig = comp['FV1-GT1']['signals'][1]
        self.assertEqual((sig['value'], sig['text'], sig['time'], sig['status'], sig['unit']), (None, '---', None, 'waiting', '°C'))

    def test_the_picture_is_unloaded_afterwards(self):
        self.ktc().values('Värmecentral')
        self.assertEqual(self.stub.loaded(), [])
        methods = self.stub.methods()
        self.assertEqual((methods[1], methods[-1]), ('LoadFlowChart', 'UnloadFlowChart'))

    def test_it_waits_until_the_values_have_arrived(self):
        self.stub.ready_after[9002] = 3
        r = self.ktc().values('Värmecentral')
        self.assertEqual((r['counts']['with_value'], r['settled']), (26, True))
        self.assertGreaterEqual(self.stub.methods().count('GetStatusDetails'), 4)

    def test_values_that_never_arrive_are_reported_not_dropped(self):
        self.stub.ready_after[9003] = 10 ** 6
        r = self.ktc().values('Ventilation', wait=0.05)
        self.assertEqual((r['counts']['with_value'], r['counts']['without_value'], r['settled']), (0, 30, False))
        self.assertIn('longer wait', r['note'])
        self.assertEqual(self.stub.loaded(), [])

    def test_the_picture_is_unloaded_when_a_poll_fails(self):
        self.stub.fail_poll = True
        with self.assertRaisesRegex(KTCError, 'GetOPCDynamics.*poll failed'):
            self.ktc().values('Värmecentral')
        self.assertEqual(self.stub.loaded(), [])

    def test_an_expired_session_logs_in_again_once(self):
        k = self.ktc().login()
        self.stub.expire_sessions()
        self.assertEqual(k.values('Värmecentral')['counts']['signals'], 30)
        self.assertEqual(self.stub.logins, 2)

    def test_an_invalid_guid_logs_in_again_once(self):
        k = self.ktc().login()
        self.stub.invalid_guid = 1
        self.assertEqual(k.values('Värmecentral')['counts']['signals'], 30)
        self.assertEqual(self.stub.logins, 2)

    def test_an_invalid_guid_twice_is_an_error(self):
        self.stub.invalid_guid = 5
        with self.assertRaisesRegex(KTCError, 'session GUID'):
            self.ktc().values('Värmecentral')
        self.assertEqual(self.stub.logins, 2)

    def test_an_error_from_the_flowchart_service_is_passed_on(self):
        self.stub.load_error = 'Systemet saknar flödesbild'
        with self.assertRaisesRegex(KTCError, 'Systemet saknar flödesbild'):
            self.ktc().values('Värmecentral')

    def test_a_portal_whose_live_data_side_is_down(self):
        self.stub.guid_override = '-99'
        with self.assertRaisesRegex(KTCError, 'live values'):
            self.ktc().values('Värmecentral')
        self.assertNotIn('LoadFlowChart', self.stub.methods())


class OtherReadsTest(Base):
    def test_alarm_counts(self):
        self.assertEqual(self.ktc().alarm_counts(), {
            'active_unacknowledged': 2, 'active_acknowledged': 1, 'inactive_unacknowledged': 0,
            'total': {'active_unacknowledged': 2, 'active_acknowledged': 1, 'inactive_unacknowledged': 0},
            'summary': 'Aktiva okvitterade larm: 2 på valda system'})

    def test_alarm_counts_after_the_session_expired(self):
        k = self.ktc().login()
        self.stub.expire_sessions()
        self.assertEqual(k.alarm_counts()['active_unacknowledged'], 2)

    def test_graphs_and_documents(self):
        k = self.ktc()
        self.assertEqual([g['name'] for g in k.graphs('Värmecentral')], ['Energi per dygn', 'Framledning + ute', 'Tappvarmvatten'])
        self.assertEqual(k.graphs('Ventilation'), [])
        self.assertEqual(k.documents('Ventilation'), [{'name': 'driftkort.pdf', 'id': 6102, 'type': '.pdf'}])
        self.assertEqual(self.stub.calls[-1], (FLOW, 'GetSystemFilesMenuData', {'systemId': 7003}))


class SummaryTest(Base):
    def setUp(self):
        super().setUp()
        self.text = client.format_summary(self.ktc().values('Värmecentral'))

    def test_header_counts(self):
        self.assertIn('Värmecentral, read 2026-12-09 14:26:00', self.text)
        self.assertIn('30 signals in 14 components: 26 with a value, 4 without', self.text)

    def test_alarms_and_missing_values_come_first(self):
        head = self.text.split('\n\n')[1]
        self.assertIn('In alarm: VV1-GT1 (AlarmStatus 12)', head)
        self.assertIn('Sensor fault: FV1-GT1 (AlarmSensorStatus 33), FV1-GT2 (AlarmSensorStatus 35)', head)
        self.assertIn('No value: EM1, FV1-GT1, FV1-GT2', head)

    def test_a_reading_with_its_setpoint(self):
        line = next(ln for ln in self.text.splitlines() if ln.startswith('VS1-GT1'))
        self.assertEqual(line.split(), ['VS1-GT1', '41.37', '°C', 'setpoint', '42.5', '°C'])

    def test_a_component_with_two_readings_gets_a_line_each(self):
        lines = [ln for ln in self.text.splitlines() if ln.startswith('EM1')]
        self.assertEqual([ln.split('  ')[0] for ln in lines], ['EM1 · Energi', 'EM1 · Ström'])
        self.assertTrue(all(ln.rstrip().endswith('no value') for ln in lines))

    def test_the_readings_of_a_meter_come_with_their_units(self):
        lines = [ln.split() for ln in self.text.splitlines() if ln.startswith('VM1')]
        self.assertEqual(lines, [['VM1', '·', 'Energi', '1284.6', 'MWh'], ['VM1', '·', 'Volym', '30517.42', 'm³'],
                                 ['VM1', '·', 'Effekt', '61.4', 'kW'], ['VM1', '·', 'Flöde', '0.42', 'l/s']])

    def test_a_reading_the_picture_shows_without_a_name_still_gets_its_unit(self):
        lines = [ln.split() for ln in self.text.splitlines() if ln.startswith(('GT-UTE', 'GX-UTE', 'VS1-GP1'))]
        self.assertEqual(lines, [['GT-UTE', '-4.37', '°C'], ['GX-UTE', '0'], ['VS1-GP1', '1.62', 'bar']])

    def test_quiet_alarm_points_are_one_line(self):
        self.assertIn('Alarm points without alarm: Läckagelarm, Summalarm', self.text.splitlines())

    def test_an_unsettled_reading_says_so(self):
        self.stub.ready_after[9003] = 10 ** 6
        text = client.format_summary(self.ktc().values('Ventilation', wait=0.05))
        self.assertIn('longer wait', text)


if __name__ == '__main__':
    unittest.main()
