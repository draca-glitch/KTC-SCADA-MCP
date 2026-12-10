"""Config and the pure parsers: no network, no stub."""
import datetime
import json
import os
import re
import sys
import tempfile
import unittest
import zoneinfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ktc_scada import client  # noqa: E402
from ktc_scada.client import KTCError, load_config  # noqa: E402
from plant import flowchart_contents, opc_dynamics, status_details  # noqa: E402
from stub_portal import StubPortal, deep_tree  # noqa: E402

STHLM = zoneinfo.ZoneInfo('Europe/Stockholm')
URL = 'https://portal.example.com/Portal/Login/Login.aspx?kund=demo'


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = os.path.join(self.tmp.name, 'settings.env')
        self.secrets = os.path.join(self.tmp.name, 'secrets.env')

    def write(self, path, text, mode=0o600):
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(text)
        os.chmod(path, mode)

    def load(self, environ=None):
        return load_config(self.settings, self.secrets, environ or {})

    def test_settings_and_secrets_are_two_files(self):
        self.write(self.settings, f'# comment\nKTC_URL={URL}\nKTC_CUSTOMER="Brf Exempel"\nKTC_WAIT=30\n', 0o644)
        self.write(self.secrets, 'KTC_USER=operator\nKTC_PASSWORD=hemligt\n')
        c = self.load()
        self.assertEqual((c.customer, c.user, c.password, c.wait), ('Brf Exempel', 'operator', 'hemligt', 30.0))
        self.assertEqual((c.base, c.login_path), ('https://portal.example.com/Portal/', 'Login/Login.aspx?kund=demo'))

    def test_the_wait_is_a_minute_unless_set(self):
        self.write(self.settings, f'KTC_URL={URL}\nKTC_CUSTOMER=x\n', 0o644)
        self.write(self.secrets, 'KTC_USER=u\nKTC_PASSWORD=p\n')
        self.assertEqual(self.load().wait, 60.0)

    def test_one_private_file_with_everything_works(self):
        self.write(self.secrets, f'KTC_URL={URL}\nKTC_CUSTOMER=Brf Exempel\nKTC_USER=operator\nKTC_PASSWORD=hemligt\n')
        os.remove(self.settings) if os.path.exists(self.settings) else None
        c = load_config(None, self.secrets, {'HOME': self.tmp.name})
        self.assertEqual(c.user, 'operator')

    def test_password_in_settings_file_is_refused(self):
        self.write(self.settings, f'KTC_URL={URL}\nKTC_CUSTOMER=x\nKTC_USER=u\nKTC_PASSWORD=p\n', 0o644)
        self.write(self.secrets, '# empty\n')
        with self.assertRaisesRegex(KTCError, 'KTC_PASSWORD is in the settings file'):
            self.load()

    def test_secrets_readable_by_others_are_refused(self):
        self.write(self.settings, f'KTC_URL={URL}\nKTC_CUSTOMER=x\n', 0o644)
        self.write(self.secrets, 'KTC_USER=u\nKTC_PASSWORD=p\n', 0o644)
        with self.assertRaisesRegex(KTCError, 'chmod 600'):
            self.load()

    def test_missing_values_are_named(self):
        self.write(self.settings, f'KTC_URL={URL}\n', 0o644)
        self.write(self.secrets, 'KTC_USER=u\n')
        with self.assertRaisesRegex(KTCError, 'KTC_CUSTOMER, KTC_PASSWORD not set'):
            self.load()

    def test_url_must_be_the_login_page(self):
        self.write(self.secrets, 'KTC_URL=https://portal.example.com/\nKTC_CUSTOMER=x\nKTC_USER=u\nKTC_PASSWORD=p\n')
        with self.assertRaisesRegex(KTCError, 'login page'):
            load_config(None, self.secrets, {'HOME': self.tmp.name})

    def test_plain_http_is_refused_outside_this_machine(self):
        self.write(self.secrets, 'KTC_URL=http://portal.example.com/Portal/Login/Login.aspx\nKTC_CUSTOMER=x\nKTC_USER=u\nKTC_PASSWORD=p\n')
        with self.assertRaisesRegex(KTCError, 'plain http'):
            load_config(None, self.secrets, {'HOME': self.tmp.name})

    def test_environment_wins_over_files(self):
        self.write(self.secrets, f'KTC_URL={URL}\nKTC_CUSTOMER=x\nKTC_USER=u\nKTC_PASSWORD=p\n')
        c = load_config(None, self.secrets, {'HOME': self.tmp.name, 'KTC_USER': 'other', 'KTC_TZ': 'UTC'})
        self.assertEqual((c.user, c.tz_name), ('other', 'UTC'))


class ValueTest(unittest.TestCase):
    def test_swedish_numbers(self):
        cases = {'41,37': 41.37, '-4,37': -4.37, '1460': 1460, '0': 0, '30517,42': 30517.42,
                 '1\xa0284,6': 1284.6, '2\xa0750': 2750, '1 234,5': 1234.5}
        for text, want in cases.items():
            got = client.parse_value(text)
            self.assertEqual((got, type(got)), (want, type(want)), text)

    def test_no_value_booleans_and_text(self):
        self.assertIsNone(client.parse_value('---'))
        self.assertIs(client.parse_value('True'), True)
        self.assertIs(client.parse_value('False'), False)
        self.assertEqual(client.parse_value('Mån-Fre 06:00'), 'Mån-Fre 06:00')
        self.assertEqual(client.parse_value(''), '')

    def test_reading_text_splits_number_unit_and_decimals(self):
        self.assertEqual(client.parse_reading('41,4 °C'), (41.4, '°C', 1))
        self.assertEqual(client.parse_reading('1\xa0284,6 MWh'), (1284.6, 'MWh', 1))
        self.assertEqual(client.parse_reading('38 %'), (38.0, '%', 0))
        self.assertEqual(client.parse_reading('--- l/s'), (None, 'l/s', 0))
        self.assertEqual(client.parse_reading('1,62'), (1.62, '', 2))
        self.assertIsNone(client.parse_reading(''))


class StatusDetailsTest(unittest.TestCase):
    def setUp(self):
        self.parsed = client.parse_status_details(status_details())
        self.by_name = {c['component']: c for c in self.parsed['components']}

    def test_every_signal_and_component_is_there(self):
        comps = self.parsed['components']
        self.assertEqual((len(comps), sum(len(c['signals']) for c in comps)), (14, 30))

    def test_the_data_source_row(self):
        self.assertEqual(self.parsed['source'], {'name': 'OPC-EXEMPEL (UA)', 'status': 'fresh', 'time': '14:25:10'})

    def test_a_signal_row(self):
        sig = self.by_name['VS1-GT1']['signals'][1]
        self.assertEqual(sig, {'signal': 'EX1.DUC1.AV06.Value', 'variable': 'AV Ingång.Value', 'text': '41,37',
                               'value': 41.37, 'time': '14:25:08', 'status': 'fresh'})

    def test_a_signal_without_a_value(self):
        sig = self.by_name['FV1-GT1']['signals'][1]
        self.assertEqual((sig['text'], sig['value'], sig['status'], sig['time']), ('---', None, 'waiting', None))

    def test_booleans_and_swedish_names(self):
        self.assertIs(self.by_name['Belysning gård']['signals'][0]['value'], True)
        self.assertIn('Läckagelarm', self.by_name)
        self.assertEqual(self.by_name['VM1']['signals'][3]['variable'], 'MB Värmemätare.Flöde')

    def test_an_empty_answer_has_no_components(self):
        self.assertEqual(client.parse_status_details(''), {'source': None, 'components': []})

    def test_an_unknown_status_icon_keeps_its_title(self):
        html_ = status_details().replace('WEB_OPC_INFO_MINI_3" title="Väntar på värde."',
                                         'WEB_OPC_INFO_MINI_9" title="Kommunikationsfel."')
        sig = {c['component']: c for c in client.parse_status_details(html_)['components']}['FV1-GT1']['signals'][1]
        self.assertEqual(sig['status'], 'Kommunikationsfel.')


class FlowchartTest(unittest.TestCase):
    def test_groups_and_captions(self):
        flow = client.parse_flowchart(flowchart_contents(), 5001)
        self.assertEqual((len(flow['groups']), len(flow['captions'])), (20, 15))
        self.assertEqual(flow['captions'][212], 'Belysning gård')
        self.assertEqual(flow['groups'], sorted(flow['groups']))

    def test_other_pictures_ids_are_ignored(self):
        flow = client.parse_flowchart(flowchart_contents(), 4242)
        self.assertEqual((flow['groups'], flow['captions']), ([], {}))

    def test_the_symbols_that_have_a_context_menu(self):
        flow = client.parse_flowchart(flowchart_contents(), 5001)
        self.assertEqual((len(flow['symbols']), flow['symbols'][:3]), (15, [124, 132, 140]))


class UnitTest(unittest.TestCase):
    def setUp(self):
        parsed = client.parse_status_details(status_details())
        flow = client.parse_flowchart(flowchart_contents(), 5001)
        opc = client.collect_dynamics({}, json.loads(json.dumps(opc_dynamics()))['setCmds'])
        client.assign_units(parsed['components'], flow, opc)
        self.captions = set(flow['captions'].values())
        self.units = {s['signal'].split('.', 1)[1]: s.get('unit')
                      for c in parsed['components'] for s in c['signals']}
        self.comp = {c['component']: c for c in parsed['components']}

    def test_reading_and_setpoint_of_a_captioned_component(self):
        self.assertEqual((self.units['DUC1.AV06.Value'], self.units['DUC1.RC01.Value']), ('°C', '°C'))

    def test_valve_and_meters(self):
        self.assertEqual((self.units['DUC1.AV08.Value'], self.units['DUC2.MB01.Value1'], self.units['DUC2.MB01.Value2']),
                         ('%', 'MWh', 'm³'))
        self.assertEqual((self.units['DUC2.MB01.Value3'], self.units['DUC2.MB01.Value4']), ('kW', 'l/s'))

    def test_a_reading_without_caption_is_matched_when_only_one_value_fits(self):
        self.assertEqual({'GT-UTE', 'VS1-GP1', 'GX-UTE'} & self.captions, set())
        self.assertEqual((self.comp['GT-UTE']['signals'][1]['unit'], self.comp['VS1-GP1']['signals'][0]['unit']), ('°C', 'bar'))

    def test_a_single_missing_value_in_a_component_takes_the_unit_of_its_placeholder(self):
        self.assertEqual((self.units['DUC1.AV01.Value'], self.units['DUC1.AV02.Value']), ('°C', '°C'))

    def test_no_unit_when_the_match_is_not_certain(self):
        # two placeholders and two missing values in one component; a zero without decimals that fits several signals
        # (the light sensor's 0 and the 0,42 of the heat meter's flow)
        self.assertEqual((self.units['DUC2.MB02.Value1'], self.units['DUC2.MB02.Value2'], self.units['DUC1.AV04.Value']),
                         (None, None, None))

    def test_alarm_codes_and_modes_never_get_a_unit(self):
        got = {k: v for k, v in self.units.items() if k.rsplit('.', 1)[1] in ('AlarmStatus', 'AlarmSensorStatus', 'Mode')}
        self.assertEqual(set(got.values()), {None})


# The portal's three answers in miniature, written by hand with made-up content: the format the
# parsers are built for, and the format the stub's plant (plant.py) has to be written out in.
FRESH = '<img src="getImage.aspx?itemId=WEB_OPC_INFO_MINI_2" title="Värde nyligen mottaget.">'
STATUS_SAMPLE = (
    '<table border="0" cellpadding="3" cellspacing="1"><tr><td colspan="2" class="FlowChart_Status_Caption">OPC-PROV (UA)</td></tr>'
    '<tr><td class="FlowChart_Status_HeaderCenter">Status</td><td class="FlowChart_Status_HeaderCenter">Tidsstämpel</td></tr>'
    f'<tr><td class="FlowChart_Status_Center">{FRESH}</td><td class="FlowChart_Status_Center">08:15:02</td></tr></table><br /><br />'
    '<table border="0" cellpadding="3" cellspacing="1" width="665"><tr><td class="FlowChart_Status_HeaderCenter">Status</td>'
    '<td class="FlowChart_Status_HeaderLeft">Signal</td><td class="FlowChart_Status_HeaderLeft">Värde</td>'
    '<td class="FlowChart_Status_HeaderCenter">Tidsstämpel</td><td class="FlowChart_Status_HeaderLeft">Blockvariabel</td></tr>'
    '<tr><td colspan="5" class="FlowChart_Status_Caption">Pump &amp; ventil</b></td></tr>'
    f'<tr><td class="FlowChart_Status_Center">{FRESH}</td><td class="FlowChart_Status_Left">PROV.DUC9.AV01.Value</td>'
    '<td class="FlowChart_Status_Left">7,25</td><td class="FlowChart_Status_Center">08:15:01</td>'
    '<td class="FlowChart_Status_Left">AV Ingång.Value</td></tr>'
    '<tr><td class="FlowChart_Status_Center"><img src="getImage.aspx?itemId=WEB_OPC_INFO_MINI_3" title="Väntar på värde."></td>'
    '<td class="FlowChart_Status_Left">PROV.DUC9.AV02.Value</td><td class="FlowChart_Status_Left">---</td>'
    '<td class="FlowChart_Status_Center">00:00:00</td><td class="FlowChart_Status_Left">AV Ingång.Value</td></tr>'
    '<tr><td colspan="5" align="left" style="WORD-BREAK:BREAK-ALL;"></td></tr></table>')
MENU_SCRIPT = ('g_FlowChartContainer.registerMouseEvent("77:12", "rightclick", initContextMenuComp7712); '
               'function initContextMenuComp7712(e) { g_FlowChartContainer.initContextMenu("12"); }')
PICTURE_SAMPLE = (
    '<webobject type="FlowChart"><code browser="IE6"><presentation format="Vml"><v:group id="manodoflowchart:77" /></presentation>'
    f'<logic format="JavaScript_IE"><script>{MENU_SCRIPT}</script></logic></code>'
    '<code browser="Ie8Ie9MozWebKit"><presentation format="Svg"><svg id="manodoflowchart:77">'
    '<g id="77:4" x="15" y="25" height="36" width="36"></g>'
    '<g id="77:12" x="65" y="25" height="36" width="36"><text id="77:12:caption" x="65" y="73">Pump@&amp;@ventil</text></g>'
    f'</svg></presentation><logic format="Ie8Ie9MozWebKit"><script>{MENU_SCRIPT}</script></logic></code></webobject>')
POLL_SAMPLE = {'__type': 'Manodo.SCADA.FlowChartWebModule.OPCDynWebService.GetOPCDynamicsRes', 'setCmds': [
    {'ElementId': '77:13', 'AttributeName': 'TextValue:TextBox', 'AttributeValue': '--- bar', 'BlockVarIds': [9101]},
    {'ElementId': '77:14', 'AttributeName': 'ColorBool', 'AttributeValue': '#101010:#202020', 'BlockVarIds': [9102]},
    {'ElementId': '77:15', 'AttributeName': 'TextBool:TextBox', 'AttributeValue': '', 'BlockVarIds': [9103]}],
    'createCmds': [], 'removeCmds': [], 'ErrorString': '', 'FriendlyMessage': None, 'StatusCode': 1}


class HandWrittenSampleTest(unittest.TestCase):
    def test_the_status_table(self):
        self.assertEqual(client.parse_status_details(STATUS_SAMPLE), {
            'source': {'name': 'OPC-PROV (UA)', 'status': 'fresh', 'time': '08:15:02'},
            'components': [{'component': 'Pump & ventil', 'signals': [
                {'signal': 'PROV.DUC9.AV01.Value', 'variable': 'AV Ingång.Value', 'text': '7,25', 'value': 7.25, 'time': '08:15:01',
                 'status': 'fresh'},
                {'signal': 'PROV.DUC9.AV02.Value', 'variable': 'AV Ingång.Value', 'text': '---', 'value': None, 'time': None,
                 'status': 'waiting'}]}]})

    def test_the_picture(self):
        self.assertEqual(client.parse_flowchart(PICTURE_SAMPLE, 77), {'groups': [4, 12], 'captions': {12: 'Pump & ventil'}, 'symbols': [12]})

    def test_a_later_poll_changes_only_what_it_carries(self):
        seen = client.collect_dynamics({}, POLL_SAMPLE['setCmds'])
        later = [{'ElementId': '77:13', 'AttributeName': 'TextValue:TextBox', 'AttributeValue': '7,3 bar', 'BlockVarIds': [9101]}]
        self.assertEqual(client.collect_dynamics(seen, later), {
            ('77:13', 'TextValue:TextBox'): '7,3 bar', ('77:14', 'ColorBool'): '#101010:#202020', ('77:15', 'TextBool:TextBox'): ''})
        self.assertEqual(client.collect_dynamics(seen, None), seen)
        parsed = client.parse_status_details(STATUS_SAMPLE)
        client.assign_units(parsed['components'], client.parse_flowchart(PICTURE_SAMPLE, 77), seen)
        self.assertEqual([s.get('unit') for s in parsed['components'][0]['signals']], ['bar', None])

    def test_the_stub_writes_its_plant_in_the_same_format(self):
        def rows(table):                        # the kinds of row a table has, without what is written in them
            return set(re.findall(r'<tr>.*?</tr>', re.sub(r'>[^<]+<', '><', table)))

        def tags(picture):                      # the kinds of tag a picture has, whatever its numbers
            return set(re.findall(r'<[^>]+>', re.sub(r'\d+', 'N', picture)))

        def scripts(picture):
            return set(re.findall(r'g_FlowChartContainer\.registerMouseEvent.*?\}', re.sub(r'\d+', 'N', picture)))
        self.assertEqual(rows(status_details()), rows(STATUS_SAMPLE))
        self.assertEqual(re.sub(r'<tr>.*?</tr>', '', status_details()), re.sub(r'<tr>.*?</tr>', '', STATUS_SAMPLE))
        self.assertEqual((tags(flowchart_contents()), scripts(flowchart_contents())), (tags(PICTURE_SAMPLE), scripts(PICTURE_SAMPLE)))
        self.assertIn('>Belysning@gård</text>', flowchart_contents())                  # a space of a name is an @ in its caption
        poll = opc_dynamics()
        self.assertEqual({k: v for k, v in poll.items() if k != 'setCmds'}, {k: v for k, v in POLL_SAMPLE.items() if k != 'setCmds'})
        self.assertEqual({(tuple(cmd), cmd['AttributeName'], len(cmd['BlockVarIds'])) for cmd in poll['setCmds']},
                         {(tuple(cmd), cmd['AttributeName'], 1) for cmd in POLL_SAMPLE['setCmds']})


class TimeTest(unittest.TestCase):
    def test_clock_time_becomes_a_local_timestamp(self):
        now = datetime.datetime(2026, 12, 9, 14, 26, 0, tzinfo=STHLM)
        self.assertEqual(client.local_time('14:25:08', now), '2026-12-09T14:25:08+01:00')

    def test_a_time_later_than_now_is_from_yesterday(self):
        now = datetime.datetime(2026, 12, 9, 0, 2, 0, tzinfo=STHLM)
        self.assertEqual(client.local_time('22:59:10', now), '2026-12-08T22:59:10+01:00')

    def test_a_few_seconds_ahead_is_still_today(self):
        now = datetime.datetime(2026, 12, 9, 14, 25, 5, tzinfo=STHLM)
        self.assertEqual(client.local_time('14:25:08', now), '2026-12-09T14:25:08+01:00')

    def test_no_time(self):
        now = datetime.datetime(2026, 12, 9, 14, 26, 0, tzinfo=STHLM)
        self.assertIsNone(client.local_time(None, now))
        self.assertIsNone(client.local_time('nonsense', now))


class MenuTest(unittest.TestCase):
    def test_saved_graphs(self):
        self.assertEqual(client.parse_menu(';SYSTEM_GRAPH,Energi per dygn:8101,Framledning + ute:8102,VS1:8104'),
                         [{'name': 'Energi per dygn', 'id': 8101}, {'name': 'Framledning + ute', 'id': 8102}, {'name': 'VS1', 'id': 8104}])

    def test_a_node_without_graphs(self):
        self.assertEqual(client.parse_menu(';SYSTEM_GRAPH,(Det finns inga grafer för den här noden.):0'), [])

    def test_files_keep_their_type(self):
        self.assertEqual(client.parse_menu(';SYSTEM_FILES,drift.och.skötsel.pdf:6101#.pdf'),
                         [{'name': 'drift.och.skötsel.pdf', 'id': 6101, 'type': '.pdf'}])

    def test_a_comma_inside_a_name(self):
        self.assertEqual(client.parse_menu(';SYSTEM_GRAPH,Tillopp, retur:7,VS1:8'),
                         [{'name': 'Tillopp, retur', 'id': 7}, {'name': 'VS1', 'id': 8}])

    def test_empty(self):
        self.assertEqual(client.parse_menu(''), [])


class HomeTest(unittest.TestCase):
    def setUp(self):
        stub = StubPortal()
        self.addCleanup(stub.close)
        self.home = client.parse_home(stub.home_page({'guid': 'abcd-1234'}))

    def test_session_guid_and_identity(self):
        h = self.home
        self.assertEqual((h['guid'], h['user'], h['customer'], h['customer_id'], h['write_level']),
                         ('abcd-1234', 'Test Operator', 'Brf Exempel', 12, 3))

    def test_tree_with_names_and_ids(self):
        self.assertEqual(self.home['tree'], [
            {'name': 'Brf Exempel', 'path': 'Brf Exempel', 'nav_id': 9001, 'system_id': 7001, 'category': 'Kund', 'parent': None},
            {'name': 'Ventilation', 'path': 'Brf Exempel / Ventilation', 'nav_id': 9003, 'system_id': 7003, 'category': 'System',
             'parent': 9001},
            {'name': 'Värmecentral', 'path': 'Brf Exempel / Värmecentral', 'nav_id': 9002, 'system_id': 7002, 'category': 'System',
             'parent': 9001}])

    def test_a_deeper_tree_keeps_its_levels(self):
        stub = StubPortal()
        self.addCleanup(stub.close)
        stub.tree = deep_tree()
        tree = client.parse_home(stub.home_page({'guid': 'g'}))['tree']
        self.assertEqual([(n['path'], n['nav_id'], n['system_id'], n['parent']) for n in tree], [
            ('Fastigheter AB', 100, 200, None), ('Fastigheter AB / Hus A', 110, 210, 100),
            ('Fastigheter AB / Hus A / Värmecentral', 111, 211, 110), ('Fastigheter AB / Hus A / Ventilation', 112, 212, 110),
            ('Fastigheter AB / Hus B', 120, 220, 100), ('Fastigheter AB / Hus B / Värmecentral', 122, 222, 120),
            ('Fastigheter AB / Arkiv', 130, None, 100)])

    def test_escaped_names(self):
        page = ("MANODO_OPC_DYNAMICS_GUID = 'g'; new Manodo.Server.Portal.Core.PortalController('__P',{Id:1,Name:'Ann O\\'Hara',"
                "Customer_Id:5,CustomerName:'Brf \\u00C4ngen'},{});")
        h = client.parse_home(page)
        self.assertEqual((h['user'], h['customer'], h['tree'], h['write_level']), ("Ann O'Hara", 'Brf Ängen', [], None))

    def test_a_page_that_is_not_the_start_page(self):
        with self.assertRaisesRegex(KTCError, 'start page'):
            client.parse_home('<html>Login</html>')


if __name__ == '__main__':
    unittest.main()
