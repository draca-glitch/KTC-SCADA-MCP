"""An in-process stand-in for the portal, speaking the parts of it the client uses: the
three-step login, the start page with the session GUID and the navigation tree, the
flowchart services (load, poll, status details, unload) and the alarm counters.

Every script-service call is recorded in `calls`, whatever its name, so a test can prove
which methods were sent and which never were. The picture, its values and the status table are
written out from the made-up plant in plant.py: nothing here is a capture of a real portal."""
import copy
import http.server
import json
import os
import secrets
import threading
import time
import urllib.parse

from stub_alarms import AlarmDesk
from plant import DIALOG_TIME, ITEM, PLANT, TAG, dialogs, flowchart_contents, opc_dynamics, status_details, symbol_menus

BASE = '/Portal/'
CUSTOMER, USER, PASSWORD = 'Brf Exempel', 'operator', 'correct horse'
FLOW = 'ScriptServices/Manodo.SCADA.FlowChartWebModule/FlowchartWebService.asmx'
PORTAL = 'ScriptServices/Manodo.Server.Portal.ScriptService/PortalScriptService.asmx'
LOGIN = 'Login/ScriptService/LoginService.asmx'


def node(name, nav, system, category='System', items=(), static=False):
    return {'name': name, 'nav': nav, 'system': system, 'category': category, 'items': list(items), 'static': static}


def small_tree():
    return [node('Brf Exempel', 9001, 7001, 'Kund', static=True, items=[
        node('Ventilation', 9003, 7003), node('Värmecentral', 9002, 7002)])]


def deep_tree():
    """A customer with buildings, the same system name in each, and a folder without a picture."""
    return [node('Fastigheter AB', 100, 200, 'Kund', static=True, items=[
        node('Hus A', 110, 210, 'Byggnad', static=True, items=[node('Värmecentral', 111, 211), node('Ventilation', 112, 212)]),
        node('Hus B', 120, 220, 'Byggnad', static=True, items=[node('Värmecentral', 122, 222)]),
        node('Arkiv', 130, None, 'Mapp')])]


DIALOG = 7100     # item id of the dialog ("sub-chart") of a block
NO_BLOCKS = '(Det finns inga funktionsblock kopplade till den här komponenten.):'


def switch_writes(home, value='1'):
    """KTC_WRITES counts only in the settings file."""
    folder = os.path.join(home, '.config', 'ktc-scada')
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, 'settings.env'), 'w', encoding='utf-8') as fh:
        fh.write(f'KTC_WRITES={value}\n')


def shown(f, wire):
    """The text the portal shows for a value of this field."""
    if f['kind'] in ('1', '3'):
        unit = f['text'].partition(' ')[2]
        return f'{float(wire):.{f.get("decimals", 0)}f}'.replace('.', ',') + (f' {unit}' if unit else '')
    if f['kind'] == '4':
        return f['texts'][wire == 'True']
    if f['kind'] == '0':
        return dict(e.split(':', 1) for e in f['enum'])[wire]
    return wire


class StubPortal:
    def __init__(self):
        self.plant = copy.deepcopy(PLANT)   # what every picture shows: see plant.py
        self.dialogs = dialogs()
        self.menus = symbol_menus(self.plant)
        self.dialog_ready_after = 0   # polls that still show "---" in a dialog after it opened
        self.write_lag = 0            # reads of a written field that still give the old value
        self.write_error = ''         # WriteSingleValue / WriteAlarmAck answer this ErrorString
        self.write_shows = None       # WriteSingleValue answers this DisplayValue instead of the new value's text
        self.write_lands = None       # the value the plant ends at after a write, instead of the one sent
        self.component_names = {}     # shape -> the ComponentName LoadSubChart gives, instead of one made from the plant
        self.on_write = None          # called when a WriteSingleValue arrives, before it is carried out
        self.spoil = {}               # method -> how its next calls are answered, one entry per call: None (as usual),
                                      # 'login' (done, but the answer is the login page), 'login_first' (not done, login page),
                                      # 'error' (done, HTTP 500), 'null' (done, d is null), 'invalid' (not done, InvalidGUID),
                                      # 'list' (done, the body is a JSON list), 'garbage' (done, the answer is not HTTP),
                                      # 'cut' (done, an HTTP 500 whose body breaks off), 'deep' (done, JSON nested too deep),
                                      # 'noerr' (done, an answer without ErrorString), 'echo' (not done, HTTP 500 that
                                      # repeats the request, as an ASP.NET error page can)
        self.writes = []              # (block variable id, value) of every WriteSingleValue
        self.acks = []                # (component id, variable id) of every WriteAlarmAck
        self.calls = []               # (service path, method, args) of every script-service call
        self.pages = []               # (http method, path) of every page request
        self.sessions = {}            # auth cookie -> {'guid', 'loaded': (system, item) or None, 'details': n}
        self.logins = 0               # successful LoginService calls
        self.form_posts = 0           # login form posts
        self.desk = AlarmDesk()       # the alarm list and the alarm history, modules of the main page
        self.write_wait = 0           # seconds a write takes to be answered
        self.change_password = False  # LoginService answers ChangePassword: true
        self.guid_override = None     # start page shows this GUID (e.g. '-99')
        self.ready_after = {}         # nav id -> status-details calls answered "waiting" first
        self.invalid_guid = 0         # this many LoadFlowChart calls answer InvalidGUID
        self.load_error = ''          # LoadFlowChart answers this ErrorString
        self.fail_poll = False        # GetOPCDynamics answers HTTP 500
        self.alarms = {'Active_UnAcked': 2, 'Active_Acked': 1, 'InActive_UnAcked': 0}
        self.graphs = {7002: ';SYSTEM_GRAPH,Energi per dygn:8101,Framledning + ute:8102,Tappvarmvatten:8103',
                       7003: ';SYSTEM_GRAPH,(Det finns inga grafer för den här noden.):0'}
        self.files = {7002: ';SYSTEM_FILES,drift.och.skötsel.pdf:6101#.pdf', 7003: ';SYSTEM_FILES,driftkort.pdf:6102#.pdf'}
        self.tree = small_tree()
        for d in self.dialogs.values():
            for n, f in enumerate(d['fields']):
                f['row'] = 5 + n
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), self._handler())
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True).start()

    @property
    def url(self):
        return f'http://127.0.0.1:{self.port}{BASE}Login/Login.aspx?kund=demo'

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def methods(self):
        return [m for _, m, _ in self.calls]

    def loaded(self):
        return [s['loaded'] for s in self.sessions.values() if s['loaded']]

    def expire_sessions(self):
        self.sessions.clear()

    def dialogs_open(self):
        return [s['sub'] for s in self.sessions.values() if s.get('sub')]

    def field(self, var_id):
        return next(f for d in self.dialogs.values() for f in d['fields'] if f['id'] == var_id)

    def _settle(self, f):
        """A written value shows after write_lag further reads of the field."""
        if f['pending']:
            wire, left = f['pending']
            if left <= 0:
                f.update(value=wire, text=shown(f, wire), pending=None)
            else:
                f['pending'] = (wire, left - 1)

    def _menu(self, shape, nav, values_in):
        blocks, acks = self.menus.get(shape, ([], []))
        if not values_in:                     # the portal knows the alarm state only once the picture has its values
            acks = []
        sub = ''.join(f'{label}:BLOCK${name},' for label, name in blocks) or NO_BLOCKS + ','
        out = f'---;SUB_CHART,{sub};SCRIPT,Hantera  skript:SCR_COM$Manage${nav}${shape},;ASSIGNED_SCRIPT,'
        if acks:
            out += ',---;ALARM_ACK,' + ','.join(f'{label}:ALARMACK${comp}${var}' for label, comp, var in acks)
        return out

    def _dialog_contents(self, dialog):
        script = ''
        for n, f in enumerate((f for f in dialog['fields'] if f['id']), 1):
            el = f'{DIALOG}:{f["row"]}'
            script += (f'g_FlowChartContainer.registerMouseEvent("{el}", "dblclick", showSingleWrite{DIALOG}{n}); '
                       f'g_FlowChartContainer.drawBorderOnWriteElem("{el}"); g_SubChartIsForm = false; '
                       f'function showSingleWrite{DIALOG}{n}(e) {{ var blockvarIds = new Array(); blockvarIds.push("{f["id"]}"); '
                       f'g_OPCDynWebClient.showSingleWrite("{el}", blockvarIds, "{f["kind"]}"'
                       + (f', "{f["title"]}"' if f['title'] else '') + '); } ')        # a field without a title has no fourth argument
        return ('<webobject type="SubChart">'
                f'<code browser="IE6"><presentation format="Vml"><v:group id="manodoflowchart:{DIALOG}" /></presentation>'
                f'<logic format="JavaScript_IE"><script>{script}</script></logic></code>'
                f'<code browser="Ie8Ie9MozWebKit"><presentation format="Svg"><svg id="manodoflowchart:{DIALOG}"></svg></presentation>'
                f'<logic format="Ie8Ie9MozWebKit"><script>{script}</script></logic></code></webobject>')

    def _dialog_rows(self, dialog, ready):
        cell = '<td class="FlowChart_Status_{}">{}</td>'
        rows = f'<tr><td colspan="5" class="FlowChart_Status_Caption">{dialog["label"]}</b></td></tr>'
        for f in dialog['fields']:
            has = ready and f['value'] is not None
            icon = ('<img src="getImage.aspx?itemId=WEB_OPC_INFO_MINI_2" title="Värde nyligen mottaget.">' if has else
                    '<img src="getImage.aspx?itemId=WEB_OPC_INFO_MINI_3" title="Väntar på värde.">')
            tag = f.get('tag') or f'{TAG}DUC1.B{f["row"]:02}.{f["variable"].split(".")[-1]}'
            rows += ('<tr>' + cell.format('Center', icon) + cell.format('Left', tag)
                     + cell.format('Left', f['value'] if has else '---') + cell.format('Center', DIALOG_TIME if has else '')
                     + cell.format('Left', f['variable']) + '</tr>')
        return rows

    def flat(self, nodes=None):
        nodes = self.tree if nodes is None else nodes
        return [n for top in nodes for n in [top] + self.flat(top['items'])]

    # -- pages -----------------------------------------------------------------------
    def login_page(self):
        return ('<html><body><form method="post" action="./Login.aspx?kund=demo" id="form1">'
                '<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="/wEPDwUKstub&#43;state==" />'
                '<input type="hidden" name="__VIEWSTATEGENERATOR" id="__VIEWSTATEGENERATOR" value="C2EE9ABB" />'
                '<input type="hidden" name="__EVENTVALIDATION" id="__EVENTVALIDATION" value="/wEdAAstub" />'
                '<input name="txtCustomer" type="text" id="txtCustomer" /><input name="txtLogin" type="text" id="txtLogin" />'
                '<input name="txtPassword" type="password" id="txtPassword" /></form></body></html>')

    def home_page(self, session):
        def data(nodes):
            out = []
            for n in nodes:
                d = {'value': str(n['nav']), 'category': n['category'],
                     'attributes': {'nodeTypeId': '2', 'OwnUid': str(n['nav'] + 100), 'ExtId': str(n['system'] or '')}}
                if n['items']:
                    d.update(expanded=1, items=data(n['items']))
                out.append(d)
            return out

        def markup(nodes):
            return ''.join(f'<li class="rtLI"><div class="rtTop"><span class="rtSp"></span><span class="rtIn">{n["name"]}</span></div>'
                           + (f'<ul class="rtUL">{markup(n["items"])}</ul>' if n['items'] else '') + '</li>' for n in nodes)
        node_data = data(self.tree)
        guid = self.guid_override or session['guid']
        return (
            '<html><head><title>Portal</title></head><body><form method="post" action="./Default.aspx" id="form1">'
            f"<script type=\"text/javascript\">var NoChart = 'x'; MANODO_OPC_DYNAMICS_GUID = '{guid}';</script>"
            '<div id="topright"><div id="x_pnlUserInfo" class="PortalUserInfo_InfoPanel">Test Operator</div></div>'
            '<div id="c_ntEditTree" class="RadTreeView RadTreeView_Manodo"><ul class="rtUL rtLines">'
            f'{markup(self.tree)}</ul>'
            '<input id="c_ntEditTree_ClientState" name="c_ntEditTree_ClientState" type="hidden" /></div>'
            '<script type="text/javascript">Sys.Application.add_init(function() { $create(Telerik.Web.UI.RadTreeView, '
            '{"_postBackOnExpand":true,"_selectedValue":"9001","_skin":"Manodo","_uniqueId":"c$ntEditTree",'
            f'"nodeData":{json.dumps(node_data)},"selectedIndexes":["0"]}}, {{"nodeClicked":_Manodo.Server.NavTree.ClientNodeClicked}}, '
            'null, $get("c_ntEditTree")); });</script>'
            "<script type=\"text/javascript\">top.PortalController=new Manodo.Server.Portal.Core.PortalController('__PORTALCONTROLLER',"
            "{Id:501,Info_InfoConnection_Id:36,Name:'Test Operator',Customer_Id:12,CustomerName:'Brf Exempel',Language_Id:2,"
            "CultureName:'sv-SE',UserGroup_Id:13,NumberOfCustomers:1},{Id:12,Name:'Brf Exempel',Guid:'0000'},"
            "{Customer_Id:12,CustomerName:'Brf Exempel',UserId:501,UserName:'Test Operator',SecurityRole_Id:6},"
            "9001,{Id:9001,NodeType_Id:7,Name:'Brf Exempel',ExtId:'7001',HasChildren:true,SecurityRole_Id:6,WriteLevel:3});</script>"
            + self.desk.in_page(session) + '</form></body></html>')

    # -- script services -------------------------------------------------------------
    def service(self, path, method, args, session):
        if path == LOGIN and method == 'Login':
            ok = (args.get('customerName'), args.get('login'), args.get('password')) == (CUSTOMER, USER, PASSWORD)
            if ok and not self.change_password:
                self.logins += 1
            return {'__type': 'LoginResult', 'Success': ok, 'ChangePassword': ok and self.change_password,
                    'PasswordExpires': '', 'Message': '' if ok else 'Felaktigt användarnamn eller lösenord.'}
        if session is None:
            return None                       # handled as a redirect to the login page
        if path == PORTAL:
            if method == 'CheckForUpdates':
                a = dict(self.alarms)
                a.update({'Root' + k: v for k, v in self.alarms.items()})
                return [{'AlarmStatus': [a], 'ToolTip': f"Aktiva okvitterade larm: {a['Active_UnAcked']} på valda system"}, []]
            if method == 'GetCoreVersion':
                return {'Version': '3.5.5641.4846', 'Build': 'Manodo Server v3.05.0004', 'CompileTimeStr': '2015-06-12 02:48'}
            if method == 'GetUserCustomers':
                return {'Customers': [{'Id': 12, 'Name': CUSTOMER}]}
            if method == 'RefreshSession':
                return {'SessionStartTime': '/Date(1796822400000)/', 'SessionTimeout': 60}
            if method == 'AbandonSession':
                session['abandoned'] = True
                return None
        if path == FLOW:
            if method == 'LoadFlowChart':
                nav = int(args['systemIdStr'].split(':')[1])
                node = next((n for n in self.flat() if n['nav'] == nav), None)
                res = {'Contents': '', 'SystemId': -1, 'ItemId': -1, 'ErrorString': '', 'IsDynamic': True,
                       'InvalidGUID': False, 'NewNavTreeId': nav}
                if self.invalid_guid > 0 or args['GUID'] != session['guid']:
                    self.invalid_guid -= 1
                    return dict(res, InvalidGUID=True)
                if self.load_error or node is None or node['system'] is None:
                    return dict(res, ErrorString=self.load_error or 'Flödesbild saknas')
                session.update(loaded=(node['system'], ITEM), nav=nav, details=0, polls=0, static=node['static'], sub=None, subpolls=0)
                return dict(res, Contents=flowchart_contents(self.plant), SystemId=node['system'], ItemId=ITEM, IsDynamic=not node['static'])
            if method == 'UnloadFlowChart':
                session.update(loaded=None, sub=None)
                return {'ErrorString': ''}
            dialog = self.dialogs.get(session.get('sub'))
            ready = dialog is not None and session['subpolls'] > self.dialog_ready_after
            if method == 'GetOPCDynamics':
                if self.fail_poll:
                    raise RuntimeError('poll failed')
                opc = opc_dynamics(self.plant)
                if not session['loaded']:
                    return dict(opc, setCmds=[], ErrorString='no chart loaded')
                session['polls'] += 1
                if dialog is None:
                    return opc
                session['subpolls'] += 1
                ready = session['subpolls'] > self.dialog_ready_after
                cmds = [{'ElementId': f'{DIALOG}:{f["row"]}', 'AttributeName': 'TextBool:TextBox' if f['kind'] == '4' else 'TextValue:TextBox',
                         'AttributeValue': f['text'] if ready and f['value'] is not None else '---',
                         'BlockVarIds': [f['id']] if f['id'] else []} for f in dialog['fields']]
                return dict(opc, setCmds=opc['setCmds'] + cmds)
            if method == 'GetStatusDetails':
                if not session['loaded'] or session['static']:
                    return ''
                session['details'] += 1
                if session['details'] <= self.ready_after.get(session['nav'], 0):
                    return status_details(self.plant, waiting=True)
                return status_details(self.plant, more=self._dialog_rows(dialog, ready) if dialog else '')
            if method == 'GetSymbolContextMenuData':
                return {'SymbolShapeId': args['symbolShapeId'], 'ErrorMessage': None,
                        'MenuData': self._menu(int(args['symbolShapeId']), session['nav'], session['polls'] > 0)}
            if method == 'LoadSubChart':
                key = (int(args['symbolShapeId']), args['blockName'])
                int(args['unloadSymbolShapeId'])              # the real service refuses anything but a number here
                res = {'SymbolShapeId': key[0], 'BlockName': key[1], 'Contents': '', 'ComponentName': '???', 'HeaderValue': '---',
                       'ErrorString': '', 'FriendlyMessage': 'No sub chart', 'IsDynamic': False, 'IsSchedule': False, 'ScheduleGroupId': -1}
                if not session['loaded'] or key not in self.dialogs:
                    return res
                session.update(sub=key, subpolls=0)
                name = next((c['name'] for c in self.plant if c['shape'] == key[0]), '???')
                return dict(res, Contents=self._dialog_contents(self.dialogs[key]),
                            ComponentName=self.component_names.get(key[0], f'Brf Exempel-VC-{name}'),
                            FriendlyMessage=None, IsDynamic=True)
            if method == 'UnloadSubChart':
                session['sub'] = None
                return {'ErrorString': '', 'FriendlyMessage': None}
            if method in ('InitSingleWrite', 'WriteSingleValue'):
                key = (int(args['symbolShapeId']), args['blockName'])
                f = next((f for f in self.dialogs.get(key, {'fields': []})['fields'] if f['id'] == int(args['blockVarId'])), None)
                if f is None or session.get('sub') != key:
                    return {'ErrorString': 'Blockvariabeln finns inte.', 'InternalTag': None, 'CurrentValue': None, 'DisplayValue': None}
                if method == 'WriteSingleValue':
                    if self.on_write:
                        self.on_write()
                    if self.write_error:
                        return {'ErrorString': self.write_error, 'FriendlyMessage': None, 'InternalTag': f['variable'], 'DisplayValue': None}
                    self.writes.append((f['id'], args['newValue']))
                    f['pending'] = (self.write_lands or args['newValue'], self.write_lag)
                    return {'ErrorString': '', 'FriendlyMessage': None, 'InternalTag': f['variable'],
                            'DisplayValue': shown(f, args['newValue']) if self.write_shows is None else self.write_shows}
                if not ready or f['value'] is None:     # a dialog knows its values only a moment after it opened
                    return {'InternalTag': f['variable'], 'CurrentValue': None, 'EnumList': f.get('enum'), 'ErrorString': '',
                            'FriendlyMessage': None, 'FormatString': '', 'DisplayValue': None, 'TextBoolUserDefRes': f.get('texts'),
                            'BaseUnitIsOK': True, 'NoOfDecimals': f.get('decimals', 1)}
                self._settle(f)
                current = f['value'] if f['kind'] != '0' else f'{f["text"]}{{{{{{{f["value"]}'
                return {'InternalTag': f['variable'], 'CurrentValue': current, 'EnumList': f.get('enum'), 'ErrorString': '',
                        'FriendlyMessage': None, 'FormatString': '', 'DisplayValue': f['text'], 'TextBoolUserDefRes': f.get('texts'),
                        'BaseUnitIsOK': True, 'NoOfDecimals': f.get('decimals', 1)}
            if method == 'WriteAlarmAck':
                time.sleep(self.write_wait)
                if self.write_error:
                    return {'ErrorString': self.write_error, 'FriendlyMessage': None}
                self.acks.append((args['componentId'], args['intVarId']))
                return {'ErrorString': '', 'FriendlyMessage': None}
            if method == 'GetSystemGraphMenuData':
                return self.graphs.get(args['systemId'], ';SYSTEM_GRAPH,(Det finns inga grafer för den här noden.):0')
            if method == 'GetSystemFilesMenuData':
                return self.files.get(args['systemId'], ';SYSTEM_FILES')
        raise LookupError(f'{path}/{method}')

    # -- http ------------------------------------------------------------------------
    def _handler(stub):  # noqa: N805
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def _session(self):
                cookies = dict(p.strip().split('=', 1) for p in self.headers.get('Cookie', '').split(';') if '=' in p)
                return stub.sessions.get(cookies.get('.ASPXAUTH'))

            def _send(self, status, body=b'', ctype='text/html; charset=utf-8', headers=()):
                if isinstance(body, str):
                    body = body.encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(body)))
                for k, v in headers:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _to_login(self):
                self._send(302, headers=[('Location', BASE + 'Login/Login.aspx?ReturnUrl=x')])

            def do_GET(self):
                parts = urllib.parse.urlsplit(self.path)
                stub.pages.append(('GET', parts.path))
                if parts.path == BASE + 'Login/Login.aspx':
                    return self._send(200, stub.login_page(), headers=[('Set-Cookie', 'ASP.NET_SessionId=abc; path=/; HttpOnly')])
                if parts.path == BASE + 'Default.aspx':
                    session = self._session()
                    return self._send(200, stub.home_page(session)) if session else self._to_login()
                self._send(404, 'not found')

            def do_POST(self):
                parts = urllib.parse.urlsplit(self.path)
                raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                if parts.path == BASE + 'Login/Login.aspx':
                    stub.pages.append(('POST', parts.path))
                    stub.form_posts += 1
                    form = dict(urllib.parse.parse_qsl(raw.decode('utf-8'), keep_blank_values=True))
                    good = ((form.get('txtCustomer'), form.get('txtLogin'), form.get('txtPassword')) == (CUSTOMER, USER, PASSWORD)
                            and form.get('__VIEWSTATE') == '/wEPDwUKstub+state==' and form.get('__EVENTTARGET') == 'btnLogin')
                    if not good:
                        return self._send(200, stub.login_page())
                    token = secrets.token_hex(8)
                    stub.sessions[token] = {'guid': secrets.token_hex(4) + '-stub', 'loaded': None, 'details': 0, 'polls': 0, 'static': False}
                    return self._send(302, headers=[('Location', BASE + 'Default.aspx'),
                                                    ('Set-Cookie', f'.ASPXAUTH={token}; path=/; HttpOnly')])
                if parts.path == BASE + 'Default.aspx':
                    stub.pages.append(('POST', parts.path))
                    session = self._session()
                    form = dict(urllib.parse.parse_qsl(raw.decode('utf-8'), keep_blank_values=True))
                    answer = stub.desk.postback(session, form, self.headers, BASE) if session else stub.desk.to_login(BASE)
                    return self._send(200, answer, 'text/plain; charset=utf-8')
                if not parts.path.startswith(BASE) or '.asmx/' not in parts.path:
                    return self._send(404, 'not found')
                path, method = parts.path[len(BASE):].rsplit('/', 1)
                args = json.loads(raw or b'{}')
                stub.calls.append((path, method, args))
                session = self._session()
                mode = stub.spoil[method].pop(0) if stub.spoil.get(method) else None
                if mode == 'login_first':
                    return self._send(200, stub.login_page())
                if mode == 'invalid':
                    return self._send(200, json.dumps({'d': {'InvalidGUID': True, 'ErrorString': ''}}), 'application/json; charset=utf-8')
                if mode == 'echo':
                    return self._send(500, json.dumps({'Message': f'Invalid JSON primitive near: {args}', 'ExceptionType': 'System.Exception'}),
                                      'application/json; charset=utf-8')
                try:
                    result = stub.service(path, method, args, session)
                except LookupError as e:
                    return self._send(500, json.dumps({'Message': f'Unknown web method {e}.', 'ExceptionType': 'System.InvalidOperationException'}),
                                      'application/json; charset=utf-8')
                except RuntimeError as e:
                    return self._send(500, json.dumps({'Message': str(e), 'ExceptionType': 'System.Exception'}),
                                      'application/json; charset=utf-8')
                if session is None and path != LOGIN:
                    return self._to_login()
                if mode == 'login':
                    return self._send(200, stub.login_page())
                if mode == 'list':
                    return self._send(200, '[]', 'application/json; charset=utf-8')
                if mode == 'garbage':
                    self.wfile.write(b'this is not http\r\n\r\n')
                    self.close_connection = True
                    return None
                if mode == 'error':
                    return self._send(500, json.dumps({'Message': 'Servern svarade inte.', 'ExceptionType': 'System.Exception'}),
                                      'application/json; charset=utf-8')
                if mode == 'cut':
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', '5000')
                    self.end_headers()
                    self.wfile.write(b'{"Message":"Serv')
                    self.close_connection = True
                    return None
                if mode == 'deep':
                    return self._send(200, '[' * 200000, 'application/json; charset=utf-8')
                if mode == 'noerr':
                    return self._send(200, json.dumps({'d': {'DisplayValue': 'x'}}), 'application/json; charset=utf-8')
                self._send(200, json.dumps({'d': None if mode == 'null' else result}), 'application/json; charset=utf-8')
        return Handler
