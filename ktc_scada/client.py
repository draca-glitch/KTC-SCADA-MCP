"""KTC Online (Manodo Server) client: stdlib only, no browser.

Library:
    from ktc_scada import KTC
    with KTC() as k:                               # logs in, ends the session on exit
        reading = k.values('Värmecentral')         # every signal of that picture
        counts = k.alarm_counts()
        dialog = k.block('Värmecentral', 'VV1-GT1', 'RC')       # setpoints and limits of a regulator
        plan = k.prepare('Värmecentral', 'VV1-GT1', 'RC', 'Setting', 55)    # what a write would send
        k.write(plan)                              # sends it, only with KTC_WRITES=1

CLI (python3 -m ktc_scada, or the `ktc` command when installed):
    ktc whoami | systems | summary [system] | values [system] | alarms | graphs [system] | documents [system]
    ktc components [system] [component] | block <system> <component> <block>
    ktc set <system> <component> <block> <variable> <value> [--send] | ack <system> <component> [alarm] [--send]
    ktc pending

Settings come from ~/.config/ktc-scada/settings.env (or KTC_SETTINGS), the login from
~/.config/ktc-scada/secrets.env (or KTC_SECRETS, must be mode 600); KTC_* variables in the
process environment win over both. See settings.env.example and secrets.env.example.

The portal has no documented API. Its pages call ASP.NET script services with JSON, and the
same calls work from a plain HTTP client with the session cookies: docs/protocol.md.

The client sends the methods in ALLOWED (reads) through call(). The two methods in WRITES
change the plant: only write() and acknowledge() send them, only with KTC_WRITES=1 in the
settings file, after a plan made by prepare() / prepare_acknowledge(). Each is written to the
log of writes before it goes out and is sent once: an answer that does not arrive raises
KTCUnconfirmed and is never a reason for a second try. The methods in NEVER are not sent at
all; they are listed so that a refusal can say why.
"""
import argparse
import base64
import contextlib
import dataclasses
import datetime
import decimal
import errno
import html
import html.parser
import http.client
import http.cookiejar
import json
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zoneinfo

from . import __version__

CONFIG_DIR = '~/.config/ktc-scada'
LOOPBACK = {'127.0.0.1', 'localhost', '::1'}
LOGIN_PAGE = re.compile(r'^(?P<base>.*/)(?P<login>Login/Login\.aspx)$', re.I)

SERVICES = {
    'login': 'Login/ScriptService/LoginService.asmx',
    'flow': 'ScriptServices/Manodo.SCADA.FlowChartWebModule/FlowchartWebService.asmx',
    'portal': 'ScriptServices/Manodo.Server.Portal.ScriptService/PortalScriptService.asmx',
}
# Everything this client is able to send. A method that is not here is refused before any
# request is made.
ALLOWED = {
    'login': frozenset({'Login'}),
    'flow': frozenset({'LoadFlowChart', 'UnloadFlowChart', 'LoadSubChart', 'UnloadSubChart', 'GetOPCDynamics',
                       'GetSystemData', 'GetStatusDetails', 'GetSystemGraphMenuData', 'GetSystemFilesMenuData',
                       'GetSymbolContextMenuData', 'GetNoteTimeStamp', 'GetNote', 'GetLanguageTexts', 'InitSingleWrite'}),
    'portal': frozenset({'CheckForUpdates', 'GetUserCustomers', 'GetCoreVersion', 'RefreshSession', 'AbandonSession'}),
}
# The two calls that change the plant. Only write() and acknowledge() send them, and only when
# the installation has switched writes on.
WRITES = frozenset({'WriteSingleValue', 'WriteAlarmAck'})
# Other methods of the portal that write to the controller or change what the portal stores.
NEVER = frozenset({
    'WriteMultipleValues', 'UpdateNote', 'EditScheduleGroup',
    'RegisterWebClient', 'SwitchCustomer', 'ChangePassword', 'AddLog', 'SaveChartSettingsToDb', 'DeleteChartSettingsFromDb',
    'DeleteRealTimeLogFromDb', 'ActivateSignals', 'DeactivateSignals', 'CommitChangesDS', 'SetRealTimeSettings', 'SendToDuc',
})

STATUS_ICONS = {'WEB_OPC_INFO_MINI_2': 'fresh', 'WEB_OPC_INFO_MINI_3': 'waiting'}
ALARM_FIELDS = ('AlarmStatus', 'AlarmSensorStatus')
NOT_A_READING = ALARM_FIELDS + ('Mode',)
# how the portal's write dialog treats a field (the "blockVarType" of its showSingleWrite call)
KINDS = {'0': 'choice', '1': 'number', '2': 'text', '3': 'number', '4': 'switch', '5': 'date and time', '7': 'weekdays'}
AUDIT_FILE = '~/.local/state/ktc-scada/writes.jsonl'
PENDING_HOURS = 24             # how long a write the plant has not shown is still pointed out
OPEN_STATES = ('sending', 'accepted', 'unknown', 'not_seen')
PLAIN_NUMBER = re.compile(r'[+-]?[0-9]+(?:[.,][0-9]+)?')
MAX_DIGITS = 12
LOG_TAIL = 2 * 1024 * 1024       # bytes of the log of writes that are read back
MAX_TEXT = 200                   # characters of a text value
MAX_ALARMS = 500                 # rows of the alarm list or the alarm history in one answer
SEND_TIMEOUT = 120.0             # seconds a write may take to be answered: the plant is asked before the portal answers
DEFAULT_WAIT, DEFAULT_SETTLE, DEFAULT_VERIFY = 60.0, 15.0, 30.0
NO_LOG_ROOTS = ('/proc', '/sys', '/dev')          # a file there keeps nothing
PLACEHOLDERS = frozenset({'', '-', '--', '---', '?', '??', 'n/a', 'na', 'nan', 'error', 'err', 'none', 'null', '#', '*'})
_WITH_UNIT = re.compile(r'([+-]?[0-9]+(?:[.,][0-9]+)?)\s*([^\d\s.,+-][^\d]*)?')
_THOUSANDS = re.compile(r'\s*[+-]?[1-9][0-9]{0,2}[.,][0-9]{3}\s*')
ALARM_MODULES = {False: ('Manodo.SCADA.AlarmHandler', 'alarm list'), True: ('Manodo.Scada.AlarmHistory', 'alarm history')}
NUMBER = re.compile(r'-?\d+(?:\.\d+)?')
SPACES = dict.fromkeys(map(ord, ' \xa0  '))


_secrets = {}                    # a secret of this process -> the forms it may take in a text, longest first
_secrets_lock = threading.Lock()


def remember_secret(value):
    """A value that must never leave in an error text or a log line: the password, a session
    cookie, the session GUID. Short values are left alone: they would blank out ordinary words."""
    if not isinstance(value, str) or len(value) < 4:
        return
    raw = value.encode('utf-8')
    forms = {value, urllib.parse.quote(value, safe=''), urllib.parse.quote(value), urllib.parse.quote_plus(value),
             json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], repr(value)[1:-1],
             html.escape(value), html.escape(value, quote=False), raw.hex(), raw.hex().upper()}
    for b64 in (base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()):
        forms |= {b64, b64.rstrip('=')}
    with _secrets_lock:
        _secrets.setdefault(value, sorted((f for f in forms if f), key=len, reverse=True))


def scrub(text):
    """A text with every secret of this process replaced by ***, in each of its common encodings."""
    if not isinstance(text, str):
        return text
    with _secrets_lock:
        forms = [f for fs in _secrets.values() for f in fs]
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, '***')
    return text


class KTCError(Exception):
    def __init__(self, *args):
        super().__init__(*(scrub(a) for a in args))


# ---------------------------------------------------------------- configuration
class KTCUnconfirmed(KTCError):
    """A change was sent and the portal's answer did not arrive or could not be read: it may or
    may not have been made. Never a reason to send it again."""


def read_env_file(path):
    """KEY=value lines; blank lines and # comments skipped, optional `export `, matching quotes stripped."""
    env = {}
    with open(path, encoding='utf-8') as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.removeprefix('export ').strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in '\'"':
                value = value[1:-1]
            env[key] = value
    return env


@dataclasses.dataclass
class Config:
    url: str
    customer: str
    user: str
    password: str = dataclasses.field(repr=False)
    tz_name: str = 'Europe/Stockholm'
    wait: float = DEFAULT_WAIT
    settle: float = DEFAULT_SETTLE  # a picture is done once no new value has come for this long
    poll: float = 3.0
    cache: float = 45.0
    session_idle: float = 300.0
    timeout: float = 40.0
    allow_http: bool = False
    writes: bool = False           # KTC_WRITES=1: set-value and alarm acknowledge may be sent
    verify: float = DEFAULT_VERIFY  # seconds a write waits to see the new value come back
    audit: str = AUDIT_FILE        # every write is appended here
    switch_files: tuple = dataclasses.field(default=(), repr=False)   # where KTC_WRITES is read again before each change

    def __post_init__(self):
        remember_secret(self.password)
        parts = urllib.parse.urlsplit(self.url)
        match = LOGIN_PAGE.match(parts.path)
        if parts.scheme not in ('http', 'https') or not parts.hostname or not match:
            raise KTCError('KTC_URL must be the address of the login page as the browser shows it, e.g. '
                           f'https://portal.example.com/Portal/Login/Login.aspx?kund=name (got {self.url!r})')
        if parts.scheme == 'http' and not (self.allow_http or parts.hostname in LOOPBACK):
            raise KTCError('KTC_URL is plain http: refused, because the login and every call would travel in '
                           'the clear. Use https, or set KTC_ALLOW_HTTP=1 if that really is intended')
        self.base = urllib.parse.urlunsplit((parts.scheme, parts.netloc, match.group('base'), '', ''))
        self.login_path = match.group('login') + ('?' + parts.query if parts.query else '')

    @property
    def tz(self):
        return zoneinfo.ZoneInfo(self.tz_name)

    def writes_now(self):
        """Whether changing the plant is switched on right now: KTC_WRITES as the files say it at
        this moment, so that switching it off takes effect without a restart. A file that cannot be
        read counts as off. A configuration made without files keeps the value it was made with."""
        if not self.switch_files:
            return self.writes
        values = {}
        try:
            for path in self.switch_files:
                if os.path.exists(path):
                    values.update(read_env_file(path))
        except (OSError, ValueError):
            return False
        return values.get('KTC_WRITES') == '1'


def _read_optional(explicit, default):
    path = os.path.expanduser(explicit or default)
    if os.path.exists(path):
        return path, read_env_file(path)
    if explicit:
        raise KTCError(f'{path} does not exist')
    return path, {}


def load_config(settings_file=None, secrets_file=None, environ=None):
    """Settings (where the portal is, time zone, waits) can be read by anyone; secrets (the
    login) must be private to the owner. One private file holding everything works too. A
    KTC_* variable in the process environment overrides both files, except KTC_WRITES, which
    counts only in a file."""
    environ = os.environ if environ is None else environ
    home = environ.get('HOME') or os.path.expanduser('~')
    folder = os.path.join(home, CONFIG_DIR[2:])
    secrets_path, secrets = _read_optional(secrets_file or environ.get('KTC_SECRETS'), os.path.join(folder, 'secrets.env'))
    if secrets and os.stat(secrets_path).st_mode & 0o077:
        raise KTCError(f'{secrets_path} holds the portal password and is readable by others: chmod 600 it')
    settings_path, settings = _read_optional(settings_file or environ.get('KTC_SETTINGS'), os.path.join(folder, 'settings.env'))
    if 'KTC_PASSWORD' in settings:
        raise KTCError(f'KTC_PASSWORD is in the settings file {settings_path}: move it to the secrets file {secrets_path}')
    values = {**secrets, **settings}
    writes = values.get('KTC_WRITES') == '1'        # from a file only: one command line must not be able to switch it on
    values.update({k: v for k, v in environ.items() if k.startswith('KTC_') and v})
    missing = [k for k in ('KTC_URL', 'KTC_CUSTOMER', 'KTC_USER', 'KTC_PASSWORD') if not values.get(k)]
    if missing:
        raise KTCError(f'{", ".join(missing)} not set (looked in the environment, {settings_path} and {secrets_path})')
    return Config(
        url=values['KTC_URL'], customer=values['KTC_CUSTOMER'], user=values['KTC_USER'], password=values['KTC_PASSWORD'],
        tz_name=values.get('KTC_TZ', 'Europe/Stockholm'), wait=float(values.get('KTC_WAIT', DEFAULT_WAIT)),
        settle=float(values.get('KTC_SETTLE', DEFAULT_SETTLE)),
        poll=float(values.get('KTC_POLL', 3)), cache=float(values.get('KTC_CACHE', 45)),
        session_idle=float(values.get('KTC_SESSION_IDLE', 300)), timeout=float(values.get('KTC_TIMEOUT', 40)),
        allow_http=values.get('KTC_ALLOW_HTTP') == '1', writes=writes,
        verify=float(values.get('KTC_VERIFY', DEFAULT_VERIFY)), audit=values.get('KTC_AUDIT') or AUDIT_FILE,
        switch_files=(secrets_path, settings_path))


# ---------------------------------------------------------------- parsers
def parse_value(text):
    """A cell of the status table: a number (decimal comma, spaces between thousands), True or
    False, None for the portal's '---', anything else as the text it is."""
    text = text.strip()
    if text == '---':
        return None
    if text in ('True', 'False'):
        return text == 'True'
    plain = text.translate(SPACES).replace(',', '.')
    if NUMBER.fullmatch(plain):
        return float(plain) if '.' in plain else int(plain)
    return text


def parse_reading(text):
    """A text box of the picture, '44,8 °C' or '--- kW': (number or None, unit, decimals shown)."""
    m = re.fullmatch(r'(---|-?[\d \xa0  ]*\d(?:,\d+)?)\s*(.*)', text.strip())
    if not m:
        return None
    number, unit = m.group(1), m.group(2).strip()
    if number == '---':
        return None, unit, 0
    decimals = len(number.split(',')[1]) if ',' in number else 0
    return float(number.translate(SPACES).replace(',', '.')), unit, decimals


class _Rows(html.parser.HTMLParser):
    """The rows of every table in a fragment: each row a list of cells {text, cls, icon, title}."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self._cell = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'tr':
            self.rows.append([])
        elif tag == 'td' and self.rows:
            self._cell = {'text': '', 'cls': attrs.get('class', ''), 'icon': None, 'title': None}
            self.rows[-1].append(self._cell)
        elif tag == 'img' and self._cell is not None:
            self._cell['icon'] = (re.search(r'itemId=(\w+)', attrs.get('src', '')) or [None, None])[1]
            self._cell['title'] = attrs.get('title')

    def handle_endtag(self, tag):
        if tag == 'td':
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell['text'] += data


def _status(cell):
    return STATUS_ICONS.get(cell['icon']) or cell['title'] or 'unknown'


def parse_status_details(fragment):
    """The portal's status table for the loaded picture (GetStatusDetails): the data source
    with its last update, then one block per component with a row per signal."""
    parser = _Rows()
    parser.feed(fragment if isinstance(fragment, str) else '')
    source, components, current = None, [], None
    pending_source = None
    for row in parser.rows:
        classes = [c['cls'] for c in row]
        if len(row) == 1 and classes[0] == 'FlowChart_Status_Caption':
            name = row[0]['text'].strip()
            if source is None and pending_source is None and not components:
                pending_source = name                 # the first caption heads the data-source table
                continue
            current = {'component': name, 'signals': []}
            components.append(current)
        elif len(row) == 2 and row[0]['icon'] and pending_source is not None and source is None:
            source = {'name': pending_source, 'status': _status(row[0]), 'time': row[1]['text'].strip()}
        elif len(row) == 5 and row[0]['icon'] and current is not None:
            text = row[2]['text'].strip()
            value = parse_value(text)
            clock = row[3]['text'].strip()
            current['signals'].append({
                'signal': row[1]['text'].strip(), 'variable': row[4]['text'].strip(), 'text': text, 'value': value,
                'time': None if value is None and clock == '00:00:00' else clock, 'status': _status(row[0])})
    return {'source': source, 'components': components}


def parse_flowchart(contents, item_id):
    """What the picture (LoadFlowChart Contents) says about its components: the element id of
    each component group and the captions shown. Only some components carry a caption."""
    start = contents.find('<presentation format="Svg"')
    svg = contents[start:] if start >= 0 else ''
    groups = sorted({int(n) for n in re.findall(rf'<g id="{item_id}:(\d+)"', svg)})
    captions = {int(m.group(1)): html.unescape(m.group(2)).replace('@', ' ').strip()
                for m in re.finditer(rf'<text id="{item_id}:(\d+):caption"[^>]*>([^<]*)</text>', svg)}
    symbols = sorted({int(n) for n in re.findall(r'initContextMenu\("(\d+)"\)', contents)})
    return {'groups': groups, 'captions': captions, 'symbols': symbols}


def parse_symbol_menu(text):
    """The context menu of a symbol (GetSymbolContextMenuData MenuData): the blocks whose dialog
    can be opened and the alarm acknowledgements on offer."""
    blocks, acks = [], []
    for section in (text if isinstance(text, str) else '').split(';'):
        kind, _, rest = section.partition(',')
        for entry in rest.split(','):
            label, _, command = entry.rpartition(':')
            label = ' '.join(html.unescape(label).split())
            if kind == 'SUB_CHART' and command.startswith('BLOCK$') and command[6:]:
                blocks.append({'label': label, 'block': html.unescape(command[6:])})
            elif kind == 'ALARM_ACK' and command.startswith('ALARMACK$'):
                ids = command[9:].split('$')
                if len(ids) == 2 and all(i.isdigit() for i in ids):
                    acks.append({'label': label, 'component_id': int(ids[0]), 'var_id': int(ids[1])})
    return {'blocks': blocks, 'acks': acks}


_WRITE_FIELD = re.compile(r'var blockvarIds = new Array\(\);(?P<pushes>(?:\s*blockvarIds\.push\("\d+"\);)+)\s*'
                          r'g_OPCDynWebClient\.showSingleWrite\("(?P<element>[^"]+)",\s*blockvarIds,\s*"(?P<kind>\d+)",?'
                          r'(?:\s*"(?P<title>(?:[^"\\]|\\.)*)")?\s*\)')


def parse_dialog(contents):
    """The fields of a block dialog (LoadSubChart Contents) that the portal lets a user write:
    element, block-variable id, kind of value, and the title the portal gives its write dialog
    (many fields have none). The dialog comes once per browser family, so every field is there twice."""
    fields = {}
    for m in _WRITE_FIELD.finditer(contents or ''):
        var_id = int(re.findall(r'\d+', m['pushes'])[-1])          # the portal's dialog takes the last id pushed
        fields.setdefault(var_id, {'element': m['element'], 'var_id': var_id, 'kind': KINDS.get(m['kind'], f'kind {m["kind"]}'),
                                   'title': html.unescape(m['title'] or '').replace('@', ' ').strip()})
    return list(fields.values())


def _plain_number(value):
    return int(value) if float(value).is_integer() else float(value)


def _number_in(raw):
    """The number a current value of a number field holds, read by the rules of _number_wire once a
    unit after it is set aside ('52,0 °C'); None when it holds no number."""
    if type(raw) in (int, float):
        wire = _number_wire(raw, MAX_DIGITS, digits=30)
    elif isinstance(raw, str):
        m = _WITH_UNIT.fullmatch(raw.strip())
        wire = _number_wire(m.group(1), MAX_DIGITS, digits=30) if m else None
    else:
        wire = None
    if not wire:
        return None
    return float(wire) if '.' in wire else int(wire)


def _switch_states(texts):
    """What a word means for a switch: {folded word: the states it can stand for}. The field's own
    texts count beside true and false; a word that can stand for both states is ambiguous."""
    states = {'false': {False}, 'true': {True}}
    for i, text in enumerate((texts or [])[:2] if isinstance(texts, list) else []):
        if isinstance(text, str) and text.strip():
            states.setdefault(_fold(text.strip()), set()).add(bool(i))
    return states


def _switch_in(raw, texts):
    if not isinstance(raw, str):
        return raw if isinstance(raw, bool) else None
    if _fold(raw.strip()) in ('true', 'false'):
        return _fold(raw.strip()) == 'true'
    meant = _switch_states(texts).get(_fold(raw.strip()), set())
    return next(iter(meant)) if len(meant) == 1 else None


def _choices(init):
    return [e.split(':', 1) for e in init.get('EnumList') or [] if isinstance(e, str) and ':' in e]


def _choice_in(raw, init):
    """The text of the option a current value of a choice names; None unless it is one of them."""
    if type(raw) not in (str, int) or not str(raw).strip():
        return None
    choices = _choices(init)
    text, sep, key = str(raw).rpartition('{{{')
    if sep:
        return next((t for k, t in choices if k == key), None)
    return next((t for k, t in choices if str(raw) in (k, t)), None)


def _text_in(raw):
    if not isinstance(raw, str) or '---' in raw or _fold(raw.strip()) in PLACEHOLDERS:
        return None
    return raw


def current_value(kind, init):
    """What InitSingleWrite says a field holds, as a value: (value, choices or None). The value
    is None unless the field plainly holds one: a number for a number field, one of the options
    for a choice or a switch, a text that is not a placeholder such as '---' or 'n/a'."""
    raw = init.get('CurrentValue')
    if kind == 'number':
        return _number_in(raw), None
    if kind == 'switch':
        return _switch_in(raw, init.get('TextBoolUserDefRes')), init.get('TextBoolUserDefRes') or None
    if kind == 'choice':
        return _choice_in(raw, init), [t for _, t in _choices(init)]
    return _text_in(raw), None


def _number_wire(value, decimals, digits=MAX_DIGITS):
    """A number as the portal's write call takes it: plain digits with a decimal point, never
    an exponent. None for anything that is not plainly a number."""
    if type(value) not in (int, float, str):
        return None
    try:
        if isinstance(value, float):
            text = str(int(value)) if value.is_integer() else format(decimal.Decimal(repr(value)), 'f')
        else:
            text = str(value).strip()
    except (ValueError, OverflowError, decimal.InvalidOperation):
        return None
    if not PLAIN_NUMBER.fullmatch(text) or sum(c.isdigit() for c in text) > digits:
        return None
    whole, _, fraction = text.lstrip('+').replace(',', '.').partition('.')
    if len(fraction) > decimals:
        return ''
    fraction = fraction.rstrip('0')
    digits = whole.lstrip('-').lstrip('0') or '0'
    wire = digits + ('.' + fraction if fraction else '')
    return wire if wire == '0' or not whole.startswith('-') else '-' + wire


def _brief(value):
    try:
        return repr(value)[:40]
    except ValueError:                      # an integer too long to print
        return 'a number that long'


def wire_value(kind, init, value):
    """A value someone asked for, as (value, the string the portal's write call takes)."""
    tag = init.get('InternalTag')
    if kind == 'number':
        decimals = int(init.get('NoOfDecimals') or 0)
        if isinstance(value, str) and _THOUSANDS.fullmatch(value):
            raise KTCError(f'{tag}: {value.strip()} could be a number with a thousands separator or one with three decimals: '
                           'write it without the separator (1000), or with the decimals it needs (1,5)')
        wire = _number_wire(value, decimals)
        if wire is None:
            raise KTCError(f'{tag} takes a plain number such as 55 or 55,5, not {_brief(value)}')
        if wire == '':
            raise KTCError(f'{tag} takes ' + ('a whole number' if decimals == 0 else
                                              f'at most {decimals} decimal{"" if decimals == 1 else "s"}') + f', not {value!r}')
        return (float(wire) if '.' in wire else int(wire)), wire
    if kind == 'choice':
        choices = _choices(init)
        said = str(value) if type(value) in (str, int) else ''
        hits = [c for c in choices if said and (said in (':'.join(c), c[0]) or _fold(said) == _fold(c[1]))]
        if len(hits) > 1:
            raise KTCError(f'{tag}: {said} could be ' + ' or '.join(f'"{k}:{t}"' for k, t in hits) + ': say it in that form')
        if not hits:
            raise KTCError(f'{tag} takes one of: {", ".join(text or key for key, text in choices)}')
        return hits[0][1], hits[0][0]
    if kind == 'switch':
        texts = init.get('TextBoolUserDefRes') or []
        if not isinstance(value, bool):
            meant = _switch_states(texts).get(_fold(value.strip()), set()) if isinstance(value, str) else set()
            if len(meant) > 1:
                raise KTCError(f'{tag}: "{value.strip()}" could mean off or on here (off is called "{texts[0]}", on "{texts[1]}"): '
                               'give it as true or false without quotes')
            if not meant:
                raise KTCError(f'{tag} takes ' + (f'true, false, {texts[0]} or {texts[1]}' if len(texts) >= 2 else 'true or false'))
            value = meant.pop()
        return value, 'True' if value else 'False'
    if kind == 'text':
        try:
            if type(value) is not str or len(value) > MAX_TEXT or not value.isprintable():
                raise ValueError
            value.encode('utf-8')
        except ValueError:
            raise KTCError(f'{tag} takes a text of at most {MAX_TEXT} characters on one line, not {_brief(value)}') from None
        return value, value
    raise KTCError(f'{tag} is a {kind} value: setting those is not built yet')


def _same_value(kind, raw, wire):
    if raw in (None, ''):
        return False
    if kind == 'number':
        number = _number_in(raw)
        return number is not None and float(number) == float(wire)
    raw = str(raw)
    if kind == 'choice':
        return raw.split('{{{')[-1] == wire
    return raw.lower() == wire.lower() if kind == 'switch' else raw == wire


def read_log(path):
    """The entries of the log of writes, oldest first: what its last LOG_TAIL bytes hold. A line
    that is not whole is skipped, and so is anything that is not a regular file."""
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(path):
        return []
    with open(path, 'rb') as fh:
        start = max(0, os.path.getsize(path) - LOG_TAIL)
        fh.seek(start)
        lines = fh.read(LOG_TAIL).decode('utf-8', 'replace').split('\n')[1 if start else 0:]
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def _hours_since(at, now):
    """Hours from a time in the log to now; None when the log's time cannot be read."""
    try:
        then = datetime.datetime.fromisoformat(at)
        if (then.tzinfo is None) != (now.tzinfo is None):
            then = then.replace(tzinfo=now.tzinfo)
        return (now - then).total_seconds() / 3600
    except (TypeError, ValueError, OverflowError):
        return None


def _still_open(entries, event, names, states, now):
    """Per thing in the log (the values of `names`), the last change that was not refused, if its
    state is one of `states` and it is younger than PENDING_HOURS."""
    sent = {}
    for e in entries:
        try:
            if e.get('event') != event or not isinstance(e.get('id'), str):
                continue
            mine = sent.setdefault(tuple(e.get(n) for n in names), [])
        except TypeError:                   # a damaged line: something that is no name where a name belongs
            continue
        if e.get('state') == 'sending':
            mine.append(dict(e))
        else:
            for w in mine:
                if w['id'] == e['id']:
                    w['state'] = e.get('state')
    out = []
    for mine in sent.values():
        live = [w for w in mine if w.get('state') != 'refused']
        hours = _hours_since(live[-1].get('at'), now) if live else None
        if live and live[-1].get('state') in states and hours is not None and hours < PENDING_HOURS:
            out.append(live[-1])
    return out


def open_writes(entries, now):
    """The set-value writes in the log that the plant has not been seen to show: sent or perhaps
    sent, not refused, not yet read back, younger than PENDING_HOURS. The last write of a variable counts."""
    names = ('system', 'component', 'shape', 'block', 'variable')
    return [{'id': w['id'], **{n: w.get(n) for n in names}, 'value': w.get('to'), 'sends': w['sends'], 'sent_at': w.get('at'),
             'state': 'unknown' if w['state'] == 'sending' else 'accepted' if w['state'] == 'not_seen' else w['state']}
            for w in _still_open(entries, 'set_value', names, OPEN_STATES, now) if isinstance(w.get('sends'), str)]


def open_acks(entries, now):
    """The alarm acknowledgements in the log whose outcome is not known."""
    return [w for w in recent_acks(entries, now) if w['state'] in ('sending', 'unknown')]


def recent_acks(entries, now):
    """The last acknowledgement of each alarm in the log that was accepted or whose outcome is not
    known, younger than PENDING_HOURS: a second one of the same alarm deserves a warning."""
    names = ('system', 'component', 'alarm')
    return [{**{n: w.get(n) for n in names}, 'sent_at': w.get('at'), 'state': w.get('state')}
            for w in _still_open(entries, 'acknowledge_alarm', names, ('sending', 'unknown', 'accepted'), now)]


_redeemed = set()                 # the plans this process has sent: a plan is good for one change
_redeemed_lock = threading.Lock()


def _redeem(plan):
    """Take a plan for its one use; refuse one that was used already or that prepare() did not make."""
    key = plan.get('_id') if isinstance(plan, dict) else None
    if not isinstance(key, str):
        raise KTCError('this is not a plan made by prepare() or prepare_acknowledge(): make one with them')
    with _redeemed_lock:
        if key in _redeemed:
            raise KTCError('this plan was used already: a plan is sent once. Make a new one, and look at the result of the '
                           'first before sending anything again')
        _redeemed.add(key)


def collect_dynamics(seen, set_cmds):
    """Fold one GetOPCDynamics answer into what earlier polls gave: {(element, attribute): value}.
    The portal sends all values on some polls and only the changed ones on others."""
    for cmd in set_cmds if isinstance(set_cmds, list) else []:
        if isinstance(cmd, dict) and isinstance(cmd.get('ElementId'), str) and isinstance(cmd.get('AttributeName'), str):
            seen[(cmd['ElementId'], cmd['AttributeName'])] = cmd.get('AttributeValue')
    return seen


def _is_reading(signal):
    return signal['signal'].rsplit('.', 1)[-1] not in NOT_A_READING


def assign_units(components, flow, dynamics):
    """Give signals the unit the picture shows next to their value. The status table has no
    units and the picture has no signal names, so the two are paired by value: inside a
    component that has a caption, otherwise across the whole picture, and only when exactly
    one signal fits. A signal that cannot be paired with certainty gets no unit."""
    groups = flow['groups']
    texts = []                                       # (caption or '', number, unit, decimals)
    for (element, attribute), value in dynamics.items():
        reading = parse_reading(value) if attribute.startswith('TextValue') and isinstance(value, str) else None
        number = element.split(':')[1] if element.count(':') >= 1 else ''
        if not reading or not reading[1] or not number.isdigit():
            continue
        n = int(number)
        owner = max((g for g in groups if g <= n), default=None)
        texts.append((flow['captions'].get(owner, ''),) + reading)

    def fits(signal, number, decimals):
        value = signal['value']
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and abs(value - number) <= 0.5 * 10 ** -decimals + 1e-9)

    def give(signals, unit):
        if len(signals) == 1 and signals[0].get('unit') in (None, unit):
            signals[0]['unit'] = unit

    by_name = {c['component']: [s for s in c['signals'] if _is_reading(s)] for c in components}
    loose = []
    for caption, number, unit, decimals in texts:
        signals = by_name.get(caption)
        if not signals:
            loose.append((number, unit, decimals))
        elif number is not None:
            give([s for s in signals if fits(s, number, decimals)], unit)
    for caption in {t[0] for t in texts if t[0] in by_name}:
        placeholders = [t for t in texts if t[0] == caption and t[1] is None]
        if len(placeholders) == 1:
            give([s for s in by_name[caption] if s['value'] is None], placeholders[0][2])
    everything = [s for signals in by_name.values() for s in signals]
    for number, unit, decimals in loose:
        if number is not None:
            give([s for s in everything if fits(s, number, decimals)], unit)


def local_time(clock, now):
    """The portal shows a time of day only. Turn 'HH:MM:SS' into a full local timestamp near
    `now`: today, or yesterday when that time has not come yet today."""
    m = re.fullmatch(r'(\d{1,2}):(\d{2}):(\d{2})', clock or '')
    if not m:
        return None
    stamp = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=int(m.group(3)), microsecond=0)
    if stamp - now > datetime.timedelta(minutes=5):
        stamp -= datetime.timedelta(days=1)
    return stamp.isoformat()


def parse_menu(text):
    """A menu string of the portal, ';SYSTEM_GRAPH,Name:id,Name:id' or ';SYSTEM_FILES,name:id#.ext'."""
    entries, carry = [], ''
    for part in (text if isinstance(text, str) else '').split(',')[1:]:
        m = re.fullmatch(r'(.*):(\d+)(?:#(.*))?', part, re.S)
        if not m:
            carry += part + ','                       # a comma inside a name
            continue
        entry = {'name': carry + m.group(1), 'id': int(m.group(2))}
        if m.group(3):
            entry['type'] = m.group(3)
        carry = ''
        if entry['id']:                              # id 0 is the portal's "nothing here" line
            entries.append(entry)
    return entries


def _js_string(raw):
    """A single-quoted JavaScript string literal as the portal writes names."""
    raw = raw.replace("\\'", "'")
    return html.unescape(re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m.group(1), 16)), raw))


def parse_home(page):
    """What the start page carries: the GUID the flowchart calls need, who is logged in, the
    write level of the login and the navigation tree."""
    try:
        return _parse_home(page)
    except (ValueError, RecursionError, KeyError, TypeError, AttributeError, IndexError):
        raise KTCError('the start page of the portal could not be read') from None


def _parse_home(page):
    guid = re.search(r"MANODO_OPC_DYNAMICS_GUID\s*=\s*'([^']*)'", page)
    if not guid:
        raise KTCError('the portal did not answer with its start page after the login')
    who = re.search(r"PortalController\('[^']*',\s*\{Id:(\d+),.*?Name:'((?:[^'\\]|\\.)*)',\s*Customer_Id:(\d+),\s*"
                    r"CustomerName:'((?:[^'\\]|\\.)*)'", page, re.S)
    level = re.search(r'WriteLevel:(\d+)', page)
    tree = []
    marker = page.find('"nodeData":')
    if marker >= 0:
        node_data, _ = json.JSONDecoder().raw_decode(page, marker + len('"nodeData":'))
        block = re.search(r'<div id="[^"]*ntEditTree"[^>]*>(.*?)<input id="[^"]*ntEditTree_ClientState"', page, re.S)
        names = [html.unescape(n).strip() for n in re.findall(r'<span class="rtIn">(.*?)</span>', block.group(1), re.S)] if block else []

        def walk(nodes, parent):
            for node in nodes:
                nav = int(node['value'])
                ext = (node.get('attributes') or {}).get('ExtId')
                tree.append({'name': None, 'path': None, 'nav_id': nav,
                             'system_id': int(ext) if ext and ext.lstrip('-').isdigit() else None,
                             'category': node.get('category'), 'parent': parent})
                walk(node.get('items') or [], nav)
        walk(node_data, None)
        paths = {}
        for i, node in enumerate(tree):               # names are in the page in the same order as the nodes
            node['name'] = names[i] if len(names) == len(tree) else f'node {node["nav_id"]}'
            above = paths.get(node['parent'])
            node['path'] = paths[node['nav_id']] = f'{above} / {node["name"]}' if above else node['name']
    return {'guid': guid.group(1), 'user': _js_string(who.group(2)) if who else None,
            'customer': _js_string(who.group(4)) if who else None, 'customer_id': int(who.group(3)) if who else None,
            'write_level': int(level.group(1)) if level else None, 'tree': tree}


# ---------------------------------------------------------------- the portal
class _Markup(html.parser.HTMLParser):
    """A page read with the elements that are open at each point: (tag, id, classes)."""
    VOID = frozenset(('area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'))

    def __init__(self):
        super().__init__()
        self.open = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.element(tag, attrs)
        if tag not in self.VOID:
            self.open.append((tag, attrs.get('id'), (attrs.get('class') or '').split()))

    def handle_startendtag(self, tag, attrs):
        self.element(tag, dict(attrs))

    def handle_endtag(self, tag):
        for n in range(len(self.open) - 1, -1, -1):
            if self.open[n][0] == tag:
                for gone, _, _ in reversed(self.open[n:]):
                    self.closed(gone)
                del self.open[n:]
                break

    def element(self, tag, attrs):
        pass

    def closed(self, tag):
        pass


class _Form(_Markup):
    """The fields a browser would send from a page: {name: (value, ids of the elements around it)}.
    When the portal sends a part of the page anew, the fields of that part are replaced by these ids.
    Buttons are never among them: a button in the form is pressed by sending its name."""
    NEVER = frozenset(('submit', 'button', 'image', 'reset', 'file', 'password'))

    def __init__(self):
        super().__init__()
        self.fields = {}
        self._area = None

    def element(self, tag, attrs):
        name, kind = attrs.get('name'), (attrs.get('type') or 'text').lower()
        if not name or tag not in ('input', 'textarea'):
            return
        around = frozenset(i for _, i, _ in self.open if i)
        if tag == 'textarea':
            self._area = name
            self.fields[name] = ('', around)
        elif kind in ('checkbox', 'radio'):
            if 'checked' in attrs:
                self.fields[name] = (attrs.get('value') or 'on', around)
        elif kind not in self.NEVER:
            self.fields[name] = (attrs.get('value') or '', around)

    def handle_data(self, data):
        if self._area and self.open and self.open[-1][0] == 'textarea':
            value, around = self.fields[self._area]
            self.fields[self._area] = (value + data, around)


class _Grid(_Markup):
    """The rows of the alarm grid in a page or a part of one, and where its pager stands."""
    IMAGES = (('imgStatus', 'status'), ('imgPriority', 'priority'), ('imgSendStatus', 'forwarding'))

    def __init__(self, within=None):
        super().__init__()
        self.within = within
        self.rows, self.numbers, self.page, self.next = [], [], 1, None
        self.dots_after, self.info = False, ''           # '...' after the current page: the pager hides later numbers
        self._row = self._cell = self._number = None
        self._current_seen = False

    def element(self, tag, attrs):
        if self.within is not None and not any(i == self.within for _, i, _ in self.open):
            return
        ident, classes = attrs.get('id') or '', (attrs.get('class') or '').split()
        if tag == 'tr' and ('rgRow' in classes or 'rgAltRow' in classes):
            self._row = []
        elif tag == 'td' and self._row is not None and self._cell is None:
            self._cell = {'hidden': 'display:none' in (attrs.get('style') or '').replace(' ', ''), 'kind': None, 'text': []}
        elif self._cell is not None:
            if tag == 'img':
                for end, kind in self.IMAGES:
                    if ident.endswith(end):
                        self._cell.update(kind=kind, text=[attrs.get('title') or ''])
                if not ident and self._cell['kind'] == 'system':
                    self._cell['text'].append(' / ')            # the arrow between the levels of the tree
            elif tag == 'div' and ident.endswith('pnlSys'):
                self._cell['kind'] = 'system'
            elif tag == 'div' and ident.endswith('pnlText'):
                self._cell['kind'] = 'text'
        elif tag == 'input' and 'rgPageNext' in classes:
            self.next = attrs.get('name')
        elif tag == 'a' and any('rgNumPart' in c for _, _, c in self.open):
            self._number = ['rgCurrentPage' in classes, '']

    def handle_data(self, data):
        if self._cell is not None and self._cell['kind'] not in ('status', 'priority', 'forwarding'):
            self._cell['text'].append(data)
        elif self._number is not None:
            self._number[1] += data
        elif any('rgInfoPart' in c for _, _, c in self.open):
            self.info += data

    def closed(self, tag):
        if tag == 'td' and self._cell is not None:
            self._row.append(dict(self._cell, text=' '.join(''.join(self._cell['text']).split())))
            self._cell = None
        elif tag == 'tr' and self._row is not None:
            self.rows.append(self._alarm(self._row))
            self._row = self._cell = None
        elif tag == 'a' and self._number is not None:
            current, text = self._number
            self._number = None
            if text.strip().isdigit():
                self.numbers.append(int(text))
                if current:
                    self.page = int(text)
                    self._current_seen = True
            elif text.strip() in ('...', '\u2026') and self._current_seen:
                self.dots_after = True

    @staticmethod
    def _alarm(cells):
        by = {c['kind']: c['text'] for c in cells if c['kind']}
        plain = [c['text'] for c in cells if not c['hidden'] and not c['kind']] + [None, None]
        flags = [c['text'] for c in cells if c['hidden'] and c['text'] in ('True', 'False')]
        row = {}
        if 'status' in by:
            row['status'] = by['status']
            if flags:
                row['acknowledged'] = flags[0] == 'True'
        row.update(priority=by.get('priority'), system=by.get('system'), tag=plain[0], text=by.get('text'), raised=plain[1])
        if plain[2]:
            row['returned'] = plain[2]
        if 'forwarding' in by:
            row['forwarding'] = re.sub(r'\s*\([^()]*\)\s*$', '', by['forwarding'])
        return row


def parse_alarm_grid(page, within=None):
    """The alarm list or the alarm history as the portal's grid shows it: the rows of this page,
    the number of the page, whether the pager knows a later one (a later number, or '...' after the
    current one), and the number of rows when the pager states it. `within` names the element of a
    whole page that holds the grid."""
    grid = _Grid(within)
    grid.feed(page)
    grid.close()
    counts = re.findall(r'\d+', grid.info)
    return {'rows': grid.rows, 'page': grid.page, 'more': grid.dots_after or any(n > grid.page for n in grid.numbers),
            'next': grid.next, 'total': int(counts[-1]) if counts else None}


def _alarm_key(row):
    """What tells one alarm from another in the grid, whatever its state does meanwhile."""
    return tuple(row.get(k) for k in ('system', 'tag', 'text', 'raised'))


def parse_delta(text):
    """The parts of the portal's answer to a partial postback of its main page, each sent as
    'length|kind|id|content|': [(kind, id, content)]."""
    parts, at = [], 0
    try:
        while at < len(text):
            bar = text.index('|', at)
            if not (text[at:bar].isascii() and text[at:bar].isdigit()):
                raise ValueError
            kind_end = text.index('|', bar + 1)
            id_end = text.index('|', kind_end + 1)
            # The length counts UTF-16 units; this counts characters, the same thing below U+10000.
            end = id_end + 1 + int(text[at:bar])
            if text[end:end + 1] != '|':
                raise ValueError
            parts.append((text[bar + 1:kind_end], text[kind_end + 1:id_end], text[id_end + 1:end]))
            at = end + 1
        if not parts:
            raise ValueError
    except ValueError:
        raise KTCError(f'the portal did not answer with a part of its page: {text[:120]!r}') from None
    return parts


class _SessionGone(KTCError):
    """The portal no longer knows this login: log in again and repeat the read."""


class _Inputs(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and attrs.get('type') == 'hidden' and attrs.get('name'):
            self.hidden[attrs['name']] = attrs.get('value') or ''


def _fold(text):
    """Lower case without diacritics, so that 'varmecentral' finds 'Värmecentral'."""
    return ''.join(c for c in unicodedata.normalize('NFKD', str(text).casefold()) if not unicodedata.combining(c))


class KTC:
    def __init__(self, config=None, clock=None, sleep=time.sleep):
        self.config = config or load_config()
        self._clock = clock or (lambda: datetime.datetime.now(self.config.tz))
        self._sleep = sleep
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._jar))
        self.home = None               # what the start page said, while logged in

    def __enter__(self):
        return self.login()

    def __exit__(self, *exc):
        self.logout()

    # -- transport -----------------------------------------------------------------
    def _request(self, path, data=None, content_type=None, extra=None, timeout=None):
        headers = {'User-Agent': f'Mozilla/5.0 (compatible; ktc-scada-mcp/{__version__})', **(extra or {})}
        if content_type:
            headers['Content-Type'] = content_type
        req = urllib.request.Request(urllib.parse.urljoin(self.config.base, path), data=data, headers=headers)
        broken = (OSError, http.client.HTTPException, ValueError, AttributeError)
        try:
            with self._opener.open(req, timeout=timeout or self.config.timeout) as res:
                answer = res.status, res.geturl(), res.headers.get('Content-Type', ''), res.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            try:                              # an error answer can break off too: its body is read here, not later
                with e:
                    answer = e.code, e.geturl(), (e.headers or {}).get('Content-Type', ''), e.read().decode('utf-8', 'replace')
            except broken as inner:
                raise KTCError(f'the portal did not answer: HTTP {e.code}, {inner or type(inner).__name__}') from None
        except (urllib.error.URLError,) + broken as e:
            raise KTCError(f'the portal did not answer: {getattr(e, "reason", None) or e or type(e).__name__}') from None
        for cookie in self._jar:
            remember_secret(cookie.value)
        return answer

    def _post(self, service, method, args, timeout=None):
        status, _, ctype, body = self._request(f'{SERVICES[service]}/{method}', json.dumps(args).encode('utf-8'),
                                               'application/json; charset=utf-8', timeout=timeout)
        if status == 401 or (status == 200 and 'json' not in ctype):
            raise _SessionGone(f'{method}: the portal asked for a login')         # it answered with its login page
        try:
            answer = json.loads(body)
        except (ValueError, RecursionError):
            raise KTCError(f'{method}: HTTP {status}, not a JSON answer: {body[:200]!r}') from None
        if not isinstance(answer, dict):
            raise KTCError(f'{method}: HTTP {status}, not the JSON object that was expected: {body[:200]!r}')
        if status != 200:
            raise KTCError(f'{method}: HTTP {status} {answer.get("Message") or body[:200]}')
        return answer.get('d')

    def call(self, service, method, **args):
        """One script-service call. Only what is in ALLOWED goes out."""
        if method in NEVER:
            raise KTCError(f'{method} changes the plant or what the portal stores: this client never calls it')
        if method in WRITES:
            raise KTCError(f'{method} is sent only by the set-value and acknowledge procedures of this client, never as a bare call')
        if service not in ALLOWED:
            raise KTCError(f'unknown service {service!r} (known: {", ".join(ALLOWED)})')
        if method not in ALLOWED[service]:
            raise KTCError(f'{method} is not on the list of read calls this client makes to the {service} service')
        return self._post(service, method, args)

    # -- session -------------------------------------------------------------------
    def login(self):
        self._jar.clear()
        self.home = None
        _, _, _, page = self._request(self.config.login_path)
        cfg = self.config
        res = self.call('login', 'Login', customerName=cfg.customer, login=cfg.user, password=cfg.password) or {}
        if res.get('ChangePassword'):
            raise KTCError('the portal demands a new password for this login: change it in the browser, then update the secrets file')
        if not res.get('Success'):
            raise KTCError(f'login failed: {res.get("Message") or "the portal gave no reason"}')
        inputs = _Inputs()
        inputs.feed(page)
        form = dict(inputs.hidden, __EVENTTARGET='btnLogin', __EVENTARGUMENT='', txtCustomer=cfg.customer,
                    txtLogin=cfg.user, txtPassword=cfg.password)
        _, _, _, body = self._request(cfg.login_path, urllib.parse.urlencode(form).encode('utf-8'),
                                      'application/x-www-form-urlencoded')
        self.home = parse_home(body)
        remember_secret(self.home['guid'])
        return self

    def logout(self):
        """End the session on the portal. The portal also ends it by itself after its timeout."""
        if self.home is None:
            return
        try:
            self.call('portal', 'AbandonSession')
        except Exception:                   # noqa: BLE001  ending a session must not hide what came before
            pass
        finally:
            self.home = None
            self._jar.clear()

    def _read(self, fn):
        """Run a read with a session: log in first if needed, and once more if the portal
        has dropped the session in the meantime."""
        if self.home is None:
            self.login()
            return fn()
        try:
            return fn()
        except _SessionGone:
            self.login()
            try:
                return fn()
            except _SessionGone as e:
                raise KTCError(str(e)) from None

    # -- reads ---------------------------------------------------------------------
    def whoami(self):
        def read():
            version, session = (r if isinstance(r, dict) else {} for r in (
                self.call('portal', 'GetCoreVersion'), self.call('portal', 'RefreshSession')))
            home = self.home
            return {'user': home['user'], 'customer': home['customer'], 'customer_id': home['customer_id'],
                    'write_level': home['write_level'],
                    'portal': {'version': version.get('Version'), 'build': version.get('Build'), 'compiled': version.get('CompileTimeStr')},
                    'session_timeout_minutes': session.get('SessionTimeout'),
                    'client': f'ktc-scada-mcp {__version__}, writes {"on" if self.config.writes_now() else "off"}'}
        return self._read(read)

    def systems(self):
        return self._read(lambda: [dict(n) for n in self.home['tree']])

    def resolve(self, system):
        """The tree node meant by a name (case and diacritics do not matter, a unique part of
        the name is enough), a nav-tree id or a system id."""
        tree = self.systems()
        below_root = [n for n in tree if n['parent'] is not None]
        roots = {n['nav_id']: n['name'] for n in tree if n['parent'] is None}

        def short(n):                                # the path below the customer node
            top = next((name for name in roots.values() if n['path'].startswith(name + ' / ')), None)
            return n['path'][len(top) + 3:] if top else n['path']
        names = ', '.join(short(n) for n in below_root or tree)
        if system in (None, ''):
            if len(below_root) == 1:
                return below_root[0]
            raise KTCError(f'which system? One of: {names}')
        if str(system).isdigit():
            hits = [n for n in tree if int(system) in (n['nav_id'], n['system_id'])]
        else:
            want = _fold(system)
            path = ' / '.join(part.strip() for part in want.split('/'))
            hits = ([n for n in tree if _fold(n['name']) == want]
                    or [n for n in tree if (' / ' + _fold(n['path'])).endswith(' / ' + path)]
                    or [n for n in tree if want in _fold(n['name'])])
        if len(hits) != 1:
            raise KTCError(f'no system {system!r} (there are: {names})' if not hits else
                           f'{system!r} fits several systems: {", ".join(n["path"] for n in hits)}. Give more of the path')
        return hits[0]

    def values(self, system=None, wait=None):
        """Every signal of one picture: load it, poll until the values have arrived, read the
        status table, unload it. Signals that still have no value are reported as such."""
        node = self.resolve(system)
        wait = self.config.wait if wait is None else float(wait)

        return self._run(lambda: self._cycle(node, wait))

    def _run(self, fn):
        """A read of a picture: with a session, and once more with a new login if the portal
        no longer takes this session's GUID."""
        try:
            return self._read(fn)
        except _StaleGuid:
            self.login()
            try:
                return fn()
            except _StaleGuid as e:
                raise KTCError(str(e)) from None

    def _flow(self, method, **args):
        res = self.call('flow', method, **args)
        if isinstance(res, dict):
            if res.get('InvalidGUID'):
                raise _StaleGuid(f'{method}: the portal no longer accepts the session GUID')
            if res.get('ErrorString'):
                raise KTCError(f'{method}: {res["ErrorString"]}')
        elif method in ('LoadFlowChart', 'GetOPCDynamics', 'LoadSubChart'):
            raise KTCError(f'{method}: the portal answered without a result')
        return res

    def _load(self, node):
        """Load the picture of a node: (guid, chart)."""
        guid = self.home['guid']
        if guid == '-99':
            raise KTCError("the portal's data service for live values did not answer at login (GUID -99): try again later")
        chart = self._flow('LoadFlowChart', GUID=guid, systemIdStr=f'NAV_TREE_ID:{node["nav_id"]}', itemId=-1)
        if not all(type(chart.get(k)) is int for k in ('SystemId', 'ItemId')):
            raise KTCError('LoadFlowChart: the portal answered without the ids of the picture')
        return guid, chart

    def _cycle(self, node, wait):
        guid, chart = self._load(node)
        system_id, item_id = chart['SystemId'], chart['ItemId']
        started = time.monotonic()
        static = chart.get('IsDynamic') is False        # a menu or overview picture: nothing to wait for
        try:
            dynamics, details, settled = self._await_values(guid, chart, wait)
        finally:
            try:
                self.call('flow', 'UnloadFlowChart', GUID=guid, systemId=system_id, itemId=item_id)
            except KTCError:
                pass                              # the portal drops the subscription with the session
        assign_units(details['components'], parse_flowchart(chart.get('Contents') or '', item_id), dynamics)
        reading = self._reading(node, details, settled, wait, time.monotonic() - started)
        if static:
            reading['note'] = 'The picture of this node has no live values (a menu or overview picture).'
        return reading

    def _await_values(self, guid, chart, wait):
        """Poll a loaded picture until its values have arrived: (what the picture shows, the
        status table, whether it settled). The portal also learns the alarm state this way."""
        dynamics, details = {}, {'source': None, 'components': []}

        def poll():
            nonlocal details
            collect_dynamics(dynamics, self._flow('GetOPCDynamics', GUID=guid, systemId=chart['SystemId'],
                                                  itemId=chart['ItemId']).get('setCmds'))
            details = parse_status_details(self.call('flow', 'GetStatusDetails', guid=guid))
            return [s for c in details['components'] for s in c['signals']]
        settled = chart.get('IsDynamic') is False or self._until_settled(poll, wait)
        return dynamics, details, settled

    def _until_settled(self, poll, wait):
        """Poll until every signal has a value, or until no new value has come for KTC_SETTLE
        seconds once some are in (a signal of a broken sensor stays without a value however long
        one waits), never longer than `wait`. True unless the wait ended it."""
        started = time.monotonic()
        best, last_new = 0, started
        while True:
            self._sleep(max(0.0, min(self.config.poll, started + wait - time.monotonic())))
            signals = poll()
            have = sum(1 for s in signals if s['status'] == 'fresh')
            now = time.monotonic()
            if signals and have == len(signals):
                return True
            if have > best:
                best, last_new = have, now
            elif best and now - last_new >= self.config.settle:
                return True
            if now - started >= wait:
                return False

    def _reading(self, node, details, settled, wait, took):
        now = self._clock()
        components, with_value, total, in_alarm = [], 0, 0, 0
        for comp in details['components']:
            signals, alarms = [], []
            for s in comp['signals']:
                out = {'signal': s['signal'], 'variable': s['variable'], 'value': s['value'], 'text': s['text']}
                if s.get('unit'):
                    out['unit'] = s['unit']
                out.update(time=local_time(s['time'], now), status=s['status'])
                signals.append(out)
                total += 1
                with_value += s['value'] is not None
                field = s['signal'].rsplit('.', 1)[-1]
                if field in ALARM_FIELDS and isinstance(s['value'], (int, float)) and s['value'] != 0:
                    alarms.append({'signal': s['signal'], 'field': field, 'code': s['value']})
            entry = {'component': comp['component'], 'signals': signals}
            if alarms:
                entry['alarms'] = alarms
                in_alarm += 1
            components.append(entry)
        source = details['source'] and dict(details['source'], time=local_time(details['source']['time'], now))
        reading = {'system': {k: node[k] for k in ('name', 'path', 'nav_id', 'system_id')}, 'read_at': now.replace(microsecond=0).isoformat(),
                   'waited_seconds': round(took, 1), 'settled': settled, 'source': source,
                   'counts': {'components': len(components), 'signals': total, 'with_value': with_value,
                              'without_value': total - with_value, 'in_alarm': in_alarm},
                   'components': components}
        if not settled:
            reading['note'] = (f'{total - with_value} of {total} signals had no value when the wait of {wait:g} s ended. '
                               'Some controllers answer slowly: ask again with a longer wait.')
        elif with_value < total:
            reading['note'] = (f'{total - with_value} of {total} signals have no value, and no new value came in the last '
                               f'{self.config.settle:g} s: most likely the plant does not report them (a broken sensor, a meter '
                               'that does not answer). Ask again with a longer wait if a value is expected.')
        return reading

    # -- components, blocks and their dialogs --------------------------------------------
    @contextlib.contextmanager
    def _picture(self, node):
        """The picture of a node, loaded: (guid, chart, what the picture says). Unloaded on the way out."""
        guid, chart = self._load(node)
        try:
            yield guid, chart, parse_flowchart(chart.get('Contents') or '', chart['ItemId'])
        finally:
            try:
                self.call('flow', 'UnloadFlowChart', GUID=guid, systemId=chart['SystemId'], itemId=chart['ItemId'])
            except KTCError:
                pass

    @contextlib.contextmanager
    def _dialog(self, guid, chart, shape, block):
        """The dialog of one block of a symbol ("sub-chart"), opened and closed again."""
        ids = {'GUID': guid, 'systemId': chart['SystemId'], 'flowChartId': chart['ItemId'], 'symbolShapeId': shape, 'blockName': block}
        sub = self._flow('LoadSubChart', **ids, unloadSymbolShapeId=-1, unloadBlockName='')
        if not sub.get('Contents'):
            raise KTCError(f'the portal has no dialog for block {block!r} of this component ({sub.get("FriendlyMessage") or "no reason given"})')
        try:
            yield sub
        finally:
            try:
                self.call('flow', 'UnloadSubChart', **ids)
            except KTCError:
                pass

    def _symbol(self, flow, node, component):
        """(shape id, name) of the symbol meant by a caption, a unique part of one, or a shape id."""
        names = {s: flow['captions'].get(s) for s in flow['symbols']}
        if str(component).isdigit():
            hits = [s for s in names if s == int(component)]
        else:
            want = _fold(component)
            hits = ([s for s, n in names.items() if n and _fold(n) == want]
                    or [s for s, n in names.items() if n and want in _fold(n)])
        if not hits:
            raise KTCError(f'no component {component!r} in {node["name"]} (the list of components names them; one without a '
                           'caption goes by its shape number)')
        if len(hits) > 1:
            raise KTCError(f'{component!r} fits several components: {", ".join(sorted(names[s] for s in hits))}')
        return hits[0], names[hits[0]] or f'shape {hits[0]}'

    def _menu(self, guid, chart, shape):
        res = self._flow('GetSymbolContextMenuData', GUID=guid, systemId=chart['SystemId'], itemId=chart['ItemId'], symbolShapeId=shape)
        return parse_symbol_menu((res or {}).get('MenuData'))

    def _init(self, guid, chart, sub, var_id):
        """What the portal's write dialog would show for a field: tag, current value, choices. A read."""
        res = self._flow('InitSingleWrite', GUID=guid, systemId=chart['SystemId'], blockName=sub['BlockName'],
                         symbolShapeId=sub['SymbolShapeId'], blockVarId=var_id)
        if not isinstance(res, dict):
            raise KTCError('InitSingleWrite: the portal answered without a result')
        return res

    def _current(self, guid, chart, sub, var_id, kind):
        """InitSingleWrite once the dialog knows the field's value: just after it opens it does
        not yet. Without a value within the wait nothing may be written."""
        started = time.monotonic()
        while True:
            init = self._init(guid, chart, sub, var_id)
            if current_value(kind, init)[0] is not None:
                return init
            if time.monotonic() - started >= self.config.wait:
                raise KTCError(f'the portal has no current value for {init.get("InternalTag")}: nothing is written blind')
            self._sleep(max(0.0, min(self.config.poll, started + self.config.wait - time.monotonic())))
            self._flow('GetOPCDynamics', GUID=guid, systemId=chart['SystemId'], itemId=chart['ItemId'])

    def _identity(self, guid, chart, flow, shape, entry, sub, init):
        """What the portal says the written field belongs to: the caption the picture prints at the
        shape, the name the dialog gives its component, the system, the block and its label, the
        variable and the controller tag behind it (from the status table, where it shows one)."""
        self._flow('GetOPCDynamics', GUID=guid, systemId=chart['SystemId'], itemId=chart['ItemId'])
        rows = self._dialog_rows(parse_status_details(self.call('flow', 'GetStatusDetails', guid=guid)), entry)
        variable = init.get('InternalTag')
        return {'caption': flow['captions'].get(shape), 'component_name': sub.get('ComponentName'), 'system_id': chart['SystemId'],
                'block': entry['block'], 'block_label': entry['label'], 'variable': variable,
                'tag': next((s['signal'] for s in rows if s['variable'] == variable), None)}

    @staticmethod
    def _changed(before, now):
        """What differs between the identity of a preview and the one read at the send. A tag that
        one of the two reads did not show is not taken as a change."""
        return [f'{key} was {before.get(key)!r}, is now {now.get(key)!r}' for key in before
                if before.get(key) != now.get(key) and not (key == 'tag' and None in (before.get(key), now.get(key)))]

    @staticmethod
    def _pick_block(menu, name, block):
        want = _fold(block)
        hits = [b for b in menu['blocks'] if want in (_fold(b['block']), _fold(b['label']))]
        if len(hits) != 1:
            has = ', '.join(f'{b["label"]} ({b["block"]})' for b in menu['blocks']) or 'none'
            raise KTCError(f'{name} has no block {block!r} (it has: {has})')
        return hits[0]

    def components(self, system=None, component=None):
        """The symbols of a picture with the blocks behind each (regulator, curve, alarm, output...)
        and the alarm acknowledgements the portal offers. One symbol when `component` is given."""
        node = self.resolve(system)

        def read():
            with self._picture(node) as (guid, chart, flow):
                if component in (None, ''):
                    symbols = [(s, flow['captions'].get(s)) for s in flow['symbols']]
                else:
                    symbols = [self._symbol(flow, node, component)]
                self._await_values(guid, chart, self.config.wait)      # the portal offers an acknowledgement only then
                out = []
                for shape, name in symbols:
                    menu = self._menu(guid, chart, shape)
                    out.append({'component': name, 'shape': shape, 'blocks': menu['blocks'],
                                'alarm_acknowledge': [a['label'] for a in menu['acks']]})
            return {'system': {k: node[k] for k in ('name', 'path', 'nav_id', 'system_id')}, 'components': out}
        return self._run(read)

    def block(self, system, component, block, wait=None):
        """The dialog of one block: every variable it shows with its value, and for the ones the
        portal lets a user set also kind, unit and choices."""
        node = self.resolve(system)
        wait = self.config.wait if wait is None else float(wait)
        return self._run(lambda: self._block(node, component, block, wait))

    def _block(self, node, component, block, wait):
        now = self._clock()
        with self._picture(node) as (guid, chart, flow):
            shape, name = self._symbol(flow, node, component)
            entry = self._pick_block(self._menu(guid, chart, shape), name, block)
            with self._dialog(guid, chart, shape, entry['block']) as sub:
                rows = []

                def poll():
                    nonlocal rows
                    self._flow('GetOPCDynamics', GUID=guid, systemId=chart['SystemId'], itemId=chart['ItemId'])
                    rows = self._dialog_rows(parse_status_details(self.call('flow', 'GetStatusDetails', guid=guid)), entry)
                    return rows
                settled = self._until_settled(poll, wait)
                inits = [(w, self._init(guid, chart, sub, w['var_id'])) for w in parse_dialog(sub['Contents'])]
        table = {s['variable']: s for s in rows}
        fields = []
        for w, init in inits:
            value, choices = current_value(w['kind'], init)
            waiting = self._open_write(node, name, shape, entry['block'], w['kind'], init)
            row = table.pop(init.get('InternalTag'), {})
            field = {'variable': init.get('InternalTag'), 'title': w['title'] or None, 'kind': w['kind'], 'writable': True,
                     'value': value, 'text': init.get('DisplayValue')}
            if w['kind'] == 'number':
                field.update(unit=(parse_reading(str(init.get('DisplayValue') or '')) or (None, None))[1],
                             decimals=init.get('NoOfDecimals'))
            if choices:
                field['choices'] = choices
            field.update(time=local_time(row.get('time'), now), status=row.get('status'))
            if waiting:
                field['pending_write'] = waiting
            fields.append(field)
        fields += [{'variable': s['variable'], 'writable': False, 'value': s['value'], 'text': s['text'],
                    'time': local_time(s['time'], now), 'status': s['status']} for s in table.values()]
        return {'system': {k: node[k] for k in ('name', 'path', 'nav_id', 'system_id')}, 'component': name, 'shape': shape,
                'block': {'block': entry['block'], 'label': entry['label']}, 'read_at': now.replace(microsecond=0).isoformat(),
                'settled': settled, 'fields': fields}

    @staticmethod
    def _dialog_rows(details, entry):
        """The rows the status table gains while a dialog is open: one component, named like the
        block's menu entry, whose variables all belong to the block."""
        mine = [c for c in details['components']
                if c['signals'] and all(s['variable'].startswith(entry['block'] + '.') for s in c['signals'])]
        named = [c for c in mine if _fold(c['component']) == _fold(entry['label'])]
        return (named or mine or [{'signals': []}])[-1]['signals']

    # -- changing the plant ------------------------------------------------------------
    def prepare(self, system, component, block, variable, value):
        """Look up one settable variable and work out what a write would send. Sends no write.
        The answer is the plan that write() takes, once."""
        node = self.resolve(system)

        def read():
            with self._picture(node) as (guid, chart, flow):
                shape, name = self._symbol(flow, node, component)
                entry = self._pick_block(self._menu(guid, chart, shape), name, block)
                with self._dialog(guid, chart, shape, entry['block']) as sub:
                    inits = [(w, self._init(guid, chart, sub, w['var_id'])) for w in parse_dialog(sub['Contents'])]
                    want = _fold(variable)
                    hits = [(w, i) for w, i in inits
                            if want in (_fold(i.get('InternalTag') or ''), _fold((i.get('InternalTag') or '').split('.', 1)[-1]))]
                    hits = hits or [(w, i) for w, i in inits if w['title'] and _fold(w['title']) == want]
                    if len(hits) != 1:
                        has = ', '.join(i.get('InternalTag') or '?' for _, i in inits) or 'nothing'
                        raise KTCError(f'{entry["label"]} of {name} has no settable {variable!r} (it has: {has})')
                    w, init = hits[0]
                    if w['kind'] not in ('number', 'choice', 'switch', 'text'):
                        raise KTCError(f'{init.get("InternalTag")} is a {w["kind"]} value: setting those is not built yet')
                    init = self._current(guid, chart, sub, w['var_id'], w['kind'])
                    identity = self._identity(guid, chart, flow, shape, entry, sub, init)
            current, _ = current_value(w['kind'], init)
            new, sends = wire_value(w['kind'], init, value)
            note = 'The portal states no limits for this value: check it against what the plant is built for.'
            if _same_value(w['kind'], init.get('CurrentValue'), sends):
                note = 'This is the same as the current value. ' + note
            plan = {'system': {k: node[k] for k in ('name', 'path', 'nav_id', 'system_id')}, 'component': name, 'shape': shape,
                    'block': entry['block'], 'block_label': entry['label'], 'variable': init.get('InternalTag'),
                    'title': w['title'] or None, 'kind': w['kind'], 'var_id': w['var_id'],
                    'current': {'value': current, 'text': init.get('DisplayValue')}, 'new': {'value': new, 'sends': sends},
                    'identity': identity, 'note': note, '_current': init.get('CurrentValue'), '_id': secrets.token_hex(8)}
            waiting = self._open_write(node, name, shape, entry['block'], w['kind'], init)
            if waiting:
                plan['pending_write'] = waiting
                plan['warning'] = (f'A write of {waiting["value"]} to this variable was already sent at {waiting["sent_at"]}' + (
                    ' and the plant has not shown it yet. It is most likely still on its way: sending it again changes nothing.'
                    if waiting['state'] == 'accepted' else
                    ", and its outcome is not known: the portal's answer did not arrive. Look at the value in the portal "
                    'before anything is sent again.'))
            return plan
        return self._run(read)

    def _writes_on(self):
        if not self.config.writes_now():
            raise KTCError('writes are switched off in this installation: KTC_WRITES=1 in the settings file turns them on '
                           '(the environment does not count)')

    # -- the log of writes -----------------------------------------------------------------
    def _log(self, entry, sync=False):
        """Append one line to the log of writes. With sync the line is on the disk before this
        returns, and so is the folder entry of a file that is new."""
        path = os.path.abspath(os.path.expanduser(self.config.audit))
        if any(p == root or p.startswith(root + '/') for p in (path, os.path.realpath(path)) for root in NO_LOG_ROOTS):
            raise OSError(errno.EINVAL, 'it is under /proc, /sys or /dev, where a file keeps nothing')
        home = self.home or {}
        line = json.dumps({'at': self._clock().replace(microsecond=0).isoformat(), 'user': home.get('user'),
                           'customer': home.get('customer'), **entry}, ensure_ascii=False) + '\n'
        data = line.encode('utf-8', 'backslashreplace')
        if os.path.lexists(path) and not os.path.isfile(path):
            raise OSError(errno.EINVAL, 'it is not a plain file')         # a device or a pipe keeps nothing
        folder = os.path.dirname(path)
        new = not os.path.lexists(path)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK, 0o600)
        try:
            if os.write(fd, data) != len(data):
                raise OSError(errno.ENOSPC, 'the line did not go in whole')
            if sync:
                os.fsync(fd)
        finally:
            os.close(fd)
        if sync and new:
            fd = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def _log_or_stop(self, entry):
        """The line that says a change is about to be sent, on the disk. Without it nothing is sent."""
        try:
            self._log(entry, sync=True)
        except OSError as e:
            raise KTCError(f'the log of writes {os.path.expanduser(self.config.audit)} cannot be written ({e.strerror}): '
                           'nothing is sent without it') from None

    def _log_after(self, entry):
        """A line about something already sent. A log that fails now must not hide what happened:
        the problem comes back as text."""
        try:
            self._log(entry)
        except OSError as e:
            return f'The log of writes could not be written afterwards ({e.strerror}).'

    def pending_writes(self):
        """The writes of the log that the plant has not been seen to show yet."""
        return open_writes(read_log(self.config.audit), self._clock())

    def _open_write(self, node, component, shape, block, kind, init):
        """The write to this variable that the plant had not shown. Seeing it now is logged, once."""
        key = (node['path'], component, shape, block, init.get('InternalTag'))
        for w in self.pending_writes():
            if (w['system'], w['component'], w['shape'], w['block'], w['variable']) == key:
                if _same_value(kind, init.get('CurrentValue'), w['sends']):
                    self._log_after({'event': 'set_value', 'id': w['id'], 'system': key[0], 'component': component, 'shape': shape,
                                     'block': block, 'variable': key[4], 'to': w['value'], 'state': 'seen', 'late': True})
                    return None
                return {k: w[k] for k in ('value', 'state', 'sent_at')}
        return None

    # -- sending ---------------------------------------------------------------------------
    def _send(self, method, about, what, args):
        """One call that changes the plant, sent once. Whatever goes wrong after it has left is
        logged and is never a reason for a second try. Accepted means an ErrorString that is empty."""
        try:
            res = self._post('flow', method, args, max(self.config.timeout, SEND_TIMEOUT))
            if not isinstance(res, dict) or not (isinstance(res.get('ErrorString'), str) or res.get('InvalidGUID') is True):
                raise KTCError(f'{method}: the portal answered without a result')
        except Exception as e:  # noqa: BLE001
            problem = self._log_after({**about, 'state': 'unknown', 'error': scrub(str(e))})
            raise KTCUnconfirmed(f'{what} was sent, but the portal\'s answer did not arrive ({e}): the change may or may not '
                                 'have been made. Do not send it again: look in the portal, or read it again later.'
                                 + (f' {problem}' if problem else '')) from None
        error = ('the portal no longer accepts this session, make a new preview' if res.get('InvalidGUID') is True
                 else res.get('ErrorString') or None)
        if error:
            problem = self._log_after({**about, 'state': 'refused', 'error': scrub(error)})
            raise KTCError(f'the portal refused {what}: {error}' + (f' {problem}' if problem else ''))
        return res

    def write(self, plan, verify=None):
        """Send the write a plan from prepare() describes, then watch for the new value for up to
        `verify` seconds. A plant can take minutes to show a new value: not seeing it within the
        wait is not a failure. A plan is good for one write, and the write call goes out once,
        whatever happens after it."""
        self._writes_on()
        _redeem(plan)
        verify = self.config.verify if verify is None else float(verify)
        node, variable = plan['system'], plan['variable']
        sent = {}

        def attempt():                      # everything up to the send may be tried again with a new login
            if sent:
                raise KTCError('the write was already on its way: it is not tried again')
            with self._picture(node) as (guid, chart, flow):
                entry = next((b for b in self._menu(guid, chart, plan['shape'])['blocks'] if b['block'] == plan['block']), None)
                if entry is None:
                    raise KTCError(f'the picture changed since the preview: {plan["component"]} has no block {plan["block"]} '
                                   'any more. Make a new preview')
                with self._dialog(guid, chart, plan['shape'], plan['block']) as sub:
                    now = self._current(guid, chart, sub, plan['var_id'], plan['kind'])
                    if now.get('InternalTag') != variable:
                        raise KTCError(f'the portal now has {now.get("InternalTag")} where {variable} was: make a new preview')
                    checked = self._identity(guid, chart, flow, plan['shape'], entry, sub, now)
                    changed = self._changed(plan['identity'], checked)
                    if changed:
                        raise KTCError(f'the picture changed since the preview: {"; ".join(changed)}. Nothing was sent: '
                                       'make a new preview')
                    if now.get('CurrentValue') != plan['_current']:
                        raise KTCError(f'{variable} changed since the preview: it is now {now.get("DisplayValue")}, '
                                       f'not {plan["current"]["text"]}. Make a new preview')
                    return self._send_value(plan, guid, chart, sub, verify, checked, sent)
        return self._after_send(attempt, sent)

    def _after_send(self, attempt, sent):
        """Run a write or an acknowledgement. Once the portal has accepted it, its outcome is the
        answer, and whatever fails after that (closing the dialog or the picture) becomes a note."""
        try:
            return self._run(attempt)
        except Exception as e:  # noqa: BLE001
            if 'result' not in sent:
                raise
            result = sent['result']
            later = str(e) if isinstance(e, KTCError) else scrub(f'{type(e).__name__}: {e}')
            result['note'] = (result.get('note', '') + f' After the change, something else failed: {later}').strip()
            return result

    def _send_value(self, plan, guid, chart, sub, verify, checked, sent):
        """The send and what follows it. Nothing in here may lead back into a retry."""
        variable, sends, kind = plan['variable'], plan['new']['sends'], plan['kind']
        where = {'system': plan['system']['path'], 'component': plan['component'], 'shape': plan['shape'], 'block': plan['block'],
                 'variable': variable}
        about = {'event': 'set_value', 'id': secrets.token_hex(4), **where, 'to': plan['new']['value']}
        self._log_or_stop({**about, 'state': 'sending', 'from': plan['current']['value'], 'sends': sends, 'checked': checked})
        sent['sending'] = True
        res = self._send('WriteSingleValue', about, f'the write of {variable}', {
            'GUID': guid, 'systemId': chart['SystemId'], 'blockName': sub['BlockName'],
            'symbolShapeId': sub['SymbolShapeId'], 'blockVarId': plan['var_id'], 'newValue': sends})
        shows = res.get('DisplayValue')
        problems = [self._log_after({**about, 'state': 'accepted', 'portal_shows': shows})]
        result = {'accepted': True, **where, 'from': plan['current'], 'to': plan['new'], 'portal_shows': shows, 'verified': False,
                  'checked': checked}
        sent['result'] = result
        warnings = []
        number = (parse_reading(shows) or [None])[0] if kind == 'number' and isinstance(shows, str) else None
        if isinstance(number, (int, float)) and number not in (plan['new']['value'], plan['current']['value']):
            warnings.append(f'After the write the portal shows {shows}, which is neither the value before ({plan["current"]["text"]}) '
                            f'nor the value asked for ({plan["new"]["value"]}): look at it in the portal now.')
        started, last, other = time.monotonic(), None, None
        try:
            while verify > 0 and not result['verified']:
                self._sleep(max(0.0, min(self.config.poll, started + verify - time.monotonic())))
                seen = self._init(guid, chart, sub, plan['var_id'])
                if seen.get('InternalTag') != variable:
                    other = seen.get('InternalTag')           # an answer about something else proves nothing
                elif current_value(kind, seen)[0] is not None:
                    last = seen
                    if _same_value(kind, seen.get('CurrentValue'), sends):
                        result.update(verified=True, seen_after_seconds=round(time.monotonic() - started, 1))
                if not result['verified'] and time.monotonic() - started >= verify:
                    break
        except Exception:  # noqa: BLE001
            pass                              # the write is sent: a read-back that fails says nothing about it
        if last is not None and not result['verified'] and not self._is_old(plan, last.get('CurrentValue')):
            result['plant_shows'] = last.get('DisplayValue') or last.get('CurrentValue')
            warnings.append(f'After the write the plant shows {result["plant_shows"]}, which is neither the value before '
                            f'({plan["current"]["text"]}) nor the value asked for ({plan["new"]["value"]}): possibly a mis-scaled '
                            'write. Look at it in the portal now.')
        if other is not None and not result['verified']:
            result['read_back'] = f'the portal answered the read-back about {other}, not {variable}; that answer was not used'
        if warnings:
            result['warning'] = ' '.join(warnings)
        if verify > 0:
            problems.append(self._log_after({**about, 'state': 'seen' if result['verified'] else 'not_seen',
                                             'waited_seconds': round(time.monotonic() - started, 1),
                                             **({'plant_shows': result['plant_shows']} if 'plant_shows' in result else {})}))
        if not result['verified']:
            result['note'] = ('The portal accepted the write. ' + (
                f'The plant has not shown the new value within {verify:g} s, which is normal: a controller can take '
                'minutes to report it. ' if verify > 0 else 'No read-back was asked for. ')
                + 'Do not send it again; read the block again later to see it.')
        if any(problems):
            result['log_warning'] = next(filter(None, problems))
        return result

    @staticmethod
    def _is_old(plan, raw):
        """Whether a value read back is still the value the preview showed."""
        if raw == plan['_current']:
            return True
        return plan['kind'] == 'number' and _number_in(raw) is not None and _number_in(raw) == _number_in(plan['_current'])

    def prepare_acknowledge(self, system, component, alarm=None):
        """The alarm acknowledgements the portal offers for one component. Sends nothing. With
        several on offer `alarm` names one (its label or a unique part of it), or is "all"."""
        node = self.resolve(system)

        def read():
            with self._picture(node) as (guid, chart, flow):
                shape, name = self._symbol(flow, node, component)
                self._await_values(guid, chart, self.config.wait)
                acks = self._menu(guid, chart, shape)['acks']
            has = ', '.join(a['label'] for a in acks)
            if not acks:
                raise KTCError(f'nothing to acknowledge on {name}: the portal offers no alarm acknowledgement for it right now')
            if alarm in (None, ''):
                if len(acks) > 1:
                    raise KTCError(f'{name} has {len(acks)} alarms to acknowledge: {has}. Say which with alarm, or alarm "all"')
            elif _fold(alarm) != 'all':
                want = _fold(alarm)
                hits = [a for a in acks if _fold(a['label']) == want] or [a for a in acks if want in _fold(a['label'])]
                if len(hits) != 1:
                    raise KTCError(f'{name} has no alarm "{alarm}" to acknowledge (it has: {has})')
                acks = hits
            plan = {'system': {k: node[k] for k in ('name', 'path', 'nav_id', 'system_id')}, 'component': name, 'shape': shape,
                    'acknowledges': [a['label'] for a in acks], 'identity': {'caption': flow['captions'].get(shape), 'alarms': acks},
                    '_acks': acks, '_id': secrets.token_hex(8)}
            earlier = [w for w in recent_acks(read_log(self.config.audit), self._clock())
                       if (w['system'], w['component']) == (node['path'], name) and w['alarm'] in plan['acknowledges']]
            warnings = []
            unsure = [w for w in earlier if w['state'] in ('sending', 'unknown')]
            done = [w for w in earlier if w['state'] == 'accepted']
            if unsure:
                warnings.append('An acknowledgement of ' + ', '.join(f'"{w["alarm"]}" (sent {w["sent_at"]})' for w in unsure)
                                + " was sent before and its outcome is not known: the portal's answer did not arrive. "
                                'Look at the alarm in the portal before anything is sent again.')
            if done:
                warnings.append(', '.join(f'"{w["alarm"]}"' for w in done) + ' was acknowledged by this program at '
                                + ', '.join(w['sent_at'] for w in done) + ' and the portal accepted it. The portal offers an '
                                'acknowledgement whether or not the alarm is acknowledged: look at the alarm list (ktc_alarm_list) '
                                'before sending it again.')
            if warnings:
                plan['warning'] = ' '.join(warnings)
            return plan
        return self._run(read)

    def acknowledge(self, plan):
        """Acknowledge the alarms a plan from prepare_acknowledge() names. A plan is good once, and
        each acknowledgement goes out once."""
        self._writes_on()
        _redeem(plan)
        node = plan['system']
        sent = {}

        def attempt():                      # everything up to the first send may be tried again with a new login
            if sent:
                raise KTCError('the acknowledgement was already on its way: it is not tried again')
            with self._picture(node) as (guid, chart, flow):
                self._await_values(guid, chart, self.config.wait)
                offered = {(a['component_id'], a['var_id']): a for a in self._menu(guid, chart, plan['shape'])['acks']}
                checked = {'caption': flow['captions'].get(plan['shape']), 'alarms': []}
                for a in plan['_acks']:
                    now = offered.get((a['component_id'], a['var_id']))
                    if now is None:
                        raise KTCError(f'the portal no longer offers "{a["label"]}" for {plan["component"]}: it was acknowledged '
                                       'or the alarm is gone. Make a new preview')
                    checked['alarms'].append(now)
                changed = self._changed(plan['identity'], checked)
                if changed:
                    raise KTCError(f'the picture changed since the preview: {"; ".join(changed)}. Nothing was sent: '
                                   'make a new preview')
                return self._send_acks(plan, guid, checked, sent)
        return self._after_send(attempt, sent)

    def _send_acks(self, plan, guid, checked, sent):
        """The sends of an acknowledgement. Nothing in here may lead back into a retry."""
        done, problems = [], []
        for a in plan['_acks']:
            about = {'event': 'acknowledge_alarm', 'id': secrets.token_hex(4), 'system': plan['system']['path'],
                     'component': plan['component'], 'alarm': a['label']}
            try:
                self._log_or_stop({**about, 'state': 'sending', 'checked': checked})
                sent['sending'] = True
                self._send('WriteAlarmAck', about, f'the acknowledgement of "{a["label"]}" on {plan["component"]}',
                           {'GUID': guid, 'componentId': a['component_id'], 'intVarId': a['var_id']})
            except KTCError as e:
                if done:
                    raise type(e)(f'{e} Already acknowledged: {", ".join(done)}.') from None
                raise
            problems.append(self._log_after({**about, 'state': 'accepted'}))
            done.append(a['label'])
        result = {'accepted': True, 'system': plan['system']['path'], 'component': plan['component'], 'acknowledged': done,
                  'checked': checked,
                  'note': 'The alarm counters and the alarm status of the point follow after a while. Do not send it again.'}
        sent['result'] = result
        if any(problems):
            result['log_warning'] = next(filter(None, problems))
        return result

    def alarm_counts(self):
        def read():
            res = self.call('portal', 'CheckForUpdates')
            first = res[0] if isinstance(res, list) and res else None
            if not first or not first.get('AlarmStatus'):
                raise _SessionGone('CheckForUpdates: the portal gave no alarm status')     # what an ended session answers
            a = first['AlarmStatus'][0]
            keys = (('active_unacknowledged', 'Active_UnAcked'), ('active_acknowledged', 'Active_Acked'),
                    ('inactive_unacknowledged', 'InActive_UnAcked'))
            counts = {name: a.get(key) for name, key in keys}
            counts['total'] = {name: a.get('Root' + key) for name, key in keys}
            counts['summary'] = first.get('ToolTip')
            return counts
        return self._read(read)

    # -- the alarm list: a module of the main page, which is one form ------------------
    def _main_page(self):
        _, _, _, page = self._request('Default.aspx')
        form = _Form()
        form.feed(page)
        if '__HFD_PORTALPOSTBACKARGS' not in form.fields:
            raise _SessionGone('the portal did not answer with its main page')      # it answered with its login page
        return page, form.fields

    def _postback(self, page, fields, panel, source, args='', press=None):
        """Post the main page's form as the browser does for a partial update, and bring `fields`
        in step with the answer. Returns the parts of the page that came back: {element id: markup}."""
        manager = re.search(r"PageRequestManager\._initialize\('([^']+)'", page)
        body = {name: value for name, (value, _) in fields.items()}
        body.update({manager.group(1) if manager else '__SCRIPTMGR': f'{panel}|{source}', '__EVENTTARGET': '' if press else source,
                     '__EVENTARGUMENT': '', '__HFD_PORTALPOSTBACKARGS': args, '__ASYNCPOST': 'true'})
        if press:
            body[press] = ' '
        _, _, _, text = self._request('Default.aspx', urllib.parse.urlencode(body).encode('utf-8'),
                                      'application/x-www-form-urlencoded; charset=UTF-8',
                                      {'X-MicrosoftAjax': 'Delta=true', 'X-Requested-With': 'XMLHttpRequest'})
        shown = {}
        for kind, ident, content in parse_delta(text):
            if kind == 'error':
                raise KTCError('the portal answered with an error: ' + (content.strip().splitlines() or [''])[0].strip()[:300])
            if kind == 'pageRedirect':
                raise _SessionGone('the portal asked for a login')
            if kind == 'updatePanel':
                for name in [n for n, (_, around) in fields.items() if ident in around]:
                    del fields[name]
                form = _Form()
                form.feed(content)
                fields.update({n: (v, around | {ident}) for n, (v, around) in form.fields.items()})
                shown[ident] = content
            elif kind == 'hiddenField':
                fields[ident] = (content, frozenset())
        return shown

    def alarms(self, history=False, limit=50):
        """The alarm list as the portal's alarm module shows it: status, priority, system, tag, text
        and when the alarm was raised. With history: the alarm history, with when each returned.
        The portal has no service for these: they are grids of its main page, ten rows at a time.
        Rows can move while the pages are read (an alarm comes or goes), so the first page is read
        again at the end; a list that changed is read once more, and `complete` is true only for a
        list that was read to its end without changing."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise KTCError('limit is a whole number of at least 1')
        limit = min(limit, MAX_ALARMS)
        name, what = ALARM_MODULES[bool(history)]

        def grid_of(shown, panel_id):
            if panel_id not in shown:
                raise KTCError(f'the portal did not send the {what} back')
            return parse_alarm_grid(shown[panel_id])

        def read():
            page, fields = self._main_page()
            names = next((v for n, (v, _) in fields.items() if n.endswith('hdfModuleNamePortalModuleIdMap')), '')
            module = dict(re.findall(r"'([^']+)'\s*:\s*(\d+)", names)).get(name)
            group = re.search(r'\b%s:\{Id:%s,[^{}]*?PortalModuleGroup_Id:(\d+)' % (module, module), page) if module else None
            panel = re.search(r"'t([\w$]*__UDP_GRP_%s)'" % group.group(1), page) if group else None
            active = next((n for n in fields if n.endswith('__HDF_ACTIVEMODULEID_GRP_' + group.group(1))), None) if group else None
            if not panel or not active:
                raise KTCError(f'the portal offers no {what} to this login')
            panel = panel.group(1)
            panel_id = panel.replace('$', '_')
            if fields[active][0] == module:
                grid = parse_alarm_grid(page, within=panel_id)
            else:
                grid = grid_of(self._postback(page, fields, panel, panel_id,
                                              f'PortalModuleGroup_Id={group.group(1)},PortalModule_Id={module}'), panel_id)
            first, keys, rows, moved, why = grid, set(), [], False, None

            def take(more):
                nonlocal moved
                new = [r for r in more if _alarm_key(r) not in keys]
                moved = moved or len(new) < len(more)              # a row seen on an earlier page: the list moved
                keys.update(_alarm_key(r) for r in new)
                rows.extend(new)
                return new
            take(grid['rows'])
            pages, bound = 1, MAX_ALARMS // max(1, len(grid['rows'])) + 2
            while len(rows) < limit and grid['more'] and grid['next']:
                if pages >= bound:
                    why = 'the pager did not come to an end'
                    break
                later = grid_of(self._postback(page, fields, panel, grid['next'], press=grid['next']), panel_id)
                if later['page'] <= grid['page'] or not later['rows']:
                    why = 'the pager names a later page that it does not go to'
                    break
                pages += 1
                if not take(later['rows']):
                    break
                grid = later
            if pages > 1 and not moved:
                again = parse_alarm_grid(self._main_page()[0], within=panel_id)
                moved = ([_alarm_key(r) for r in again['rows']] != [_alarm_key(r) for r in first['rows']]
                         or again['total'] != first['total'])
            if not why and (len(rows) > limit or (grid['more'] and len(rows) >= limit)):
                why = f'there are more rows than limit ({limit})'
            elif not why and moved:
                why = 'the list changed while it was read (an alarm came or went between two of its pages), so rows may be missing'
            return rows, why

        rows, why = self._read(read)
        if why and why.startswith('the list changed'):
            rows, why = self._read(read)
        out = {'read_at': self._clock().strftime('%Y-%m-%d %H:%M:%S'), 'history': bool(history), 'alarms': rows[:limit],
               'complete': why is None}
        if why:
            out['reason'] = why
        return out

    def graphs(self, system=None):
        """The saved trend graphs of a system: name and id."""
        node = self.resolve(system)
        return self._read(lambda: parse_menu(self.call('flow', 'GetSystemGraphMenuData', systemId=node['system_id'])))

    def documents(self, system=None):
        """The documents attached to a system: name, id and file type."""
        node = self.resolve(system)
        return self._read(lambda: parse_menu(self.call('flow', 'GetSystemFilesMenuData', systemId=node['system_id'])))


class _StaleGuid(KTCError):
    """The flowchart service refused the GUID of this session's start page."""


# ---------------------------------------------------------------- presentation
def _is_setpoint(signal):
    variable = signal['variable'].lower()
    return variable == 'rc.value' or 'setpoint' in variable or 'börvärde' in variable


def _shown(signal):
    if signal['value'] is None:
        return 'no value'
    return f'{signal["value"]} {signal["unit"]}' if signal.get('unit') else str(signal['value'])


def format_summary(reading):
    """A reading as text for a person: what is wrong first, then one line per reading."""
    c = reading['counts']
    lines = [f'{reading["system"]["name"]}, read {reading["read_at"][:19].replace("T", " ")}',
             f'{c["signals"]} signals in {c["components"]} components: {c["with_value"]} with a value, {c["without_value"]} without']
    alarm, sensor, missing, quiet, rows = [], [], [], [], []
    for comp in reading['components']:
        name = comp['component']
        for a in comp.get('alarms', []):
            (sensor if a['field'] == 'AlarmSensorStatus' else alarm).append(f'{name} ({a["field"]} {a["code"]})')
        readings = [s for s in comp['signals'] if s['signal'].rsplit('.', 1)[-1] not in NOT_A_READING]
        if any(s['value'] is None for s in readings) and name not in missing:
            missing.append(name)
        setpoints = [s for s in readings if _is_setpoint(s)]
        measured = [s for s in readings if not _is_setpoint(s)] or setpoints
        if not readings:
            if 'alarms' not in comp:
                quiet.append(name)
            continue
        manual = any('manoverride' in s['variable'].lower() and s['value'] not in (0, None) for s in comp['signals'])
        for s in measured:
            label = name if len(measured) == 1 else f'{name} · {s["variable"].split(".", 1)[-1]}'
            extra = ''.join(f'   setpoint {_shown(p)}' for p in setpoints if p is not s and len(measured) == 1)
            rows.append((label, _shown(s) + extra + ('   manual override' if manual else '')))
    flags = [f'{title}: {", ".join(items)}' for title, items in
             (('In alarm', alarm), ('Sensor fault', sensor), ('No value', missing)) if items]
    if reading.get('note'):
        flags.append(reading['note'])
    lines += ['', *(flags or ['Nothing in alarm, every signal has a value.']), '']
    width = max((len(label) for label, _ in rows), default=0)
    lines += [f'{label:<{width}}  {value}' for label, value in rows]
    if quiet:
        lines += ['', 'Alarm points without alarm: ' + ', '.join(quiet)]
    return '\n'.join(lines)


def filter_components(reading, part):
    """A reading narrowed to the components whose name holds `part` (case does not matter)."""
    want = _fold(part)
    return dict(reading, components=[c for c in reading['components'] if want in _fold(c['component'])])


# ---------------------------------------------------------------- command line
def _terminal():
    return sys.stdin.isatty()


def main(argv=None):
    ap = argparse.ArgumentParser(prog='ktc', description='Read the KTC Online portal, and change it where KTC_WRITES=1 allows.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('whoami', help='who is logged in, write level, portal version')
    sub.add_parser('systems', help='the navigation tree')
    sub.add_parser('alarms', help='the alarm counters')
    p = sub.add_parser('alarm-list', help='the alarm list with text and time; --history for the alarm history')
    p.add_argument('--history', action='store_true')
    p.add_argument('--limit', type=int, default=50, help='rows at most (default 50)')
    for name, text in (('summary', 'the main readings of a system as text'), ('values', 'every signal of a system as JSON'),
                       ('graphs', 'saved trend graphs of a system'), ('documents', 'documents of a system')):
        p = sub.add_parser(name, help=text)
        p.add_argument('system', nargs='?')
        if name in ('summary', 'values'):
            p.add_argument('--wait', type=float, help='seconds to wait for values (default KTC_WAIT)')
            p.add_argument('--component', help='only components whose name holds this')
    p = sub.add_parser('components', help='the symbols of a system with their blocks and alarm acknowledgements')
    p.add_argument('system', nargs='?')
    p.add_argument('component', nargs='?')
    p = sub.add_parser('block', help='the dialog of one block: its variables, values and what can be set')
    p.add_argument('system')
    p.add_argument('component')
    p.add_argument('block')
    p = sub.add_parser('set', help='set one variable of a block; only shows what would be sent unless --send is given')
    for name in ('system', 'component', 'block', 'variable', 'value'):
        p.add_argument(name)
    p.add_argument('--send', action='store_true', help='show it, ask on the terminal, then send it')
    p.add_argument('--verify', type=float, help='seconds to wait for the new value to show (default KTC_VERIFY)')
    p = sub.add_parser('ack', help='acknowledge an alarm of a component; only shows what would be sent unless --send is given')
    p.add_argument('system')
    p.add_argument('component')
    p.add_argument('alarm', nargs='?', help='which alarm, when the component has several ("all" for every one)')
    p.add_argument('--send', action='store_true', help='show it, ask on the terminal, then send it')
    sub.add_parser('pending', help='writes the plant has not been seen to show yet')
    p = sub.add_parser('call', help='one call from the read list, e.g. call portal GetCoreVersion')
    p.add_argument('service', choices=sorted(ALLOWED))
    p.add_argument('method')
    p.add_argument('args', nargs='?', default='{}', help='JSON object of arguments')
    a = ap.parse_args(argv)
    try:
        with KTC() as k:
            if a.cmd in ('summary', 'values'):
                out = k.values(a.system, a.wait)
                if a.component:
                    out = filter_components(out, a.component)
                if a.cmd == 'summary':
                    out = format_summary(out)
            elif a.cmd == 'components':
                out = k.components(a.system, a.component)
            elif a.cmd == 'block':
                out = k.block(a.system, a.component, a.block)
            elif a.cmd in ('set', 'ack'):
                if a.send and not _terminal():
                    raise KTCError('sending from the command line needs a terminal: the question whether to send cannot be asked here')
                plan = (k.prepare(a.system, a.component, a.block, a.variable, a.value) if a.cmd == 'set'
                        else k.prepare_acknowledge(a.system, a.component, a.alarm))
                out = dict({key: v for key, v in plan.items() if not key.startswith('_')}, sent=False)
                if a.send:
                    print(json.dumps(out, ensure_ascii=False, indent=1), file=sys.stderr)
                    if input('Send this? Type yes: ').strip().lower() == 'yes':
                        out = k.write(plan, a.verify) if a.cmd == 'set' else k.acknowledge(plan)
            elif a.cmd == 'alarm-list':
                out = k.alarms(a.history, a.limit)
            elif a.cmd == 'pending':
                out = k.pending_writes()
            elif a.cmd == 'call':
                out = k.call(a.service, a.method, **json.loads(a.args))
            else:
                out = {'whoami': k.whoami, 'systems': k.systems, 'alarms': k.alarm_counts}[a.cmd]() if a.cmd in (
                    'whoami', 'systems', 'alarms') else getattr(k, a.cmd)(a.system)
    except KTCError as e:
        sys.exit(f'ktc: {e}')
    print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1))
