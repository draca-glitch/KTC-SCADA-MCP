"""MCP server (stdio, JSON-RPC, stdlib only) for the KTC Online portal: live values, alarm
status, block dialogs, saved graphs and documents of a building automation system, and, where
the installation switches it on, setting a value and acknowledging an alarm.

Run:  ktc-mcp      (or python3 -m ktc_scada.server)
Config: see client.py and settings.env.example.

The login is kept between tool calls and ended after KTC_SESSION_IDLE seconds without work.
A reading of a picture is reused for KTC_CACHE seconds, so that several questions about the
same system load it once: the portal is a server shared with other customers.

A change of the plant takes two calls: the first answers with a preview and a confirm_token and
sends nothing, the second repeats the arguments with the token. The token is for the person at
the other end to say yes in between; it is good for one change, once, for five minutes.
"""
import atexit
import contextlib
import datetime
import json
import math
import os
import secrets
import sys
import threading
import time
import traceback

from . import __version__
from .client import (DEFAULT_VERIFY, DEFAULT_WAIT, KTC, KTCError, _fold, filter_components, format_summary, load_config,
                     open_writes, read_log, scrub)

SERVER_INFO = {'name': 'ktc-scada', 'version': __version__}
INSTRUCTIONS = (
    'KTC Online: the building automation (heating, hot water, ventilation) of a property, as its portal shows it. '
    'Start with ktc_systems: every customer has its own set of systems. ktc_summary gives the state of one system, '
    'ktc_values every signal. Values are live readings: a reading is reused for under a minute, pass refresh=true '
    'for a new one. Some systems answer slowly: when a result says signals had no value yet, ask again with a '
    'longer wait. Component and signal names are the plant\'s own (Swedish), keep them as they are. '
    'Settings (setpoints, curves, limits, manual override) sit in the block dialogs of a component: ktc_component '
    'lists the blocks, ktc_block reads one. '
    'Changing the plant: ktc_set_value and ktc_acknowledge_alarm first answer with a preview and a confirm_token '
    'and send nothing. Show the preview to the user and wait for their yes in the conversation; only then repeat '
    'the call with the token. Never confirm on your own judgment and never change a value to try something out: '
    'this is the heating of a building people live in. A plant can take minutes to show a new value, so a write '
    'the portal accepted but that is not visible yet is normal and must not be sent again. The same holds when an '
    'error says a change may or may not have been made: say so to the user, and read the value later.')
MAX_WAIT = 180.0
ALARM_NOTE = ("These are the points whose live alarm status is not zero. The portal's own alarm list, with alarm text "
              'and time, is what ktc_alarm_list reads (who acknowledged is not read); the meaning of the status codes is not '
              'documented.')

_config = None
_shared = None                 # the logged-in client kept between tool calls
_shared_lock = threading.RLock()
_idle_timer = None
_last_used = 0.0
_cache = {}                    # nav-tree id -> (monotonic time of the reading, wait it was read with, reading)
TOKEN_TTL = 300.0
_tokens = {}                   # confirm_token -> (monotonic deadline, tool, the arguments it was made for, plan, what it changes)


# ---------------------------------------------------------------- session
def cfg():
    global _config
    if _config is None:
        _config = load_config()
    return _config


@contextlib.contextmanager
def session():
    """A client with a login. The login is kept for the tool calls that follow and ended once
    it has been idle for KTC_SESSION_IDLE seconds; with 0 every call logs in and out."""
    global _shared, _last_used
    idle = cfg().session_idle
    if idle <= 0:
        with KTC(config=cfg()) as k:
            yield k
        return
    with _shared_lock:
        if _shared is None:
            _shared = KTC(config=cfg())
        try:
            yield _shared                  # the client logs in by itself, and again if the portal dropped it
        finally:
            _last_used = time.monotonic()
            _arm_idle_timer(idle)


def _arm_idle_timer(idle):
    global _idle_timer
    if _idle_timer is not None:
        _idle_timer.cancel()
    _idle_timer = threading.Timer(idle, _logout_if_idle, args=(idle,))
    _idle_timer.daemon = True
    _idle_timer.start()


def _logout_if_idle(idle):
    with _shared_lock:
        if time.monotonic() - _last_used >= idle * 0.9:
            close_session()


def close_session():
    """End the kept session on the portal, if there is one."""
    global _shared, _idle_timer
    with _shared_lock:
        if _idle_timer is not None:
            _idle_timer.cancel()
            _idle_timer = None
        if _shared is not None:
            try:
                _shared.logout()
            finally:
                _shared = None


def reset():
    """Forget session, cache and configuration (tests; a changed environment)."""
    global _config
    close_session()
    _cache.clear()
    _tokens.clear()
    _config = None


atexit.register(close_session)


# ---------------------------------------------------------------- readings
def reading(k, system, wait=None, refresh=False):
    """The values of a system, from the cache when a recent enough reading is there. A reading
    that ended before its values had arrived is not reused for a call that allows more time."""
    if wait is not None:
        wait = float(wait)
        if not 0 <= wait <= MAX_WAIT:
            raise KTCError(f'wait is the number of seconds to wait for values, at most {MAX_WAIT:g}')
    node = k.resolve(system)
    asked = cfg().wait if wait is None else wait
    hit = _cache.get(node['nav_id'])
    if hit and not refresh:
        at, waited, cached = hit
        age = time.monotonic() - at
        if age < cfg().cache and (cached['settled'] or asked <= waited):
            return dict(cached, cache_age_seconds=round(age, 1))
    fresh = k.values(node['nav_id'], wait)
    _cache[node['nav_id']] = (time.monotonic(), asked, fresh)
    return fresh


# ---------------------------------------------------------------- tools
def t_whoami(a):
    with session() as k:
        return k.whoami()


def t_systems(a):
    with session() as k:
        return k.systems()


def t_values(a):
    with session() as k:
        out = reading(k, a.get('system'), a.get('wait'), a.get('refresh'))
    return filter_components(out, a['component']) if a.get('component') else out


def t_summary(a):
    with session() as k:
        return format_summary(reading(k, a.get('system'), a.get('wait'), a.get('refresh')))


def t_alarm_counts(a):
    with session() as k:
        return k.alarm_counts()


def t_alarms(a):
    with session() as k:
        counts = k.alarm_counts()
        one = a.get('system')
        nodes = [k.resolve(one)] if one else [n for n in k.systems() if n['parent'] is not None]
        points, read = [], []
        for node in nodes:
            try:
                r = reading(k, node['nav_id'], a.get('wait'), a.get('refresh'))
            except KTCError as e:
                if one:
                    raise
                read.append({'system': node['path'], 'error': str(e)})      # a folder, a node without a picture
                continue
            read.append({'system': node['path'], 'settled': r['settled'], 'without_value': r['counts']['without_value']})
            points += [dict(system=node['path'], component=c['component'], **alarm)
                       for c in r['components'] for alarm in c.get('alarms', [])]
    return {'counts': counts, 'points_in_alarm': points, 'systems_read': read, 'note': ALARM_NOTE}


def _need(a, *names):
    for name in names:
        if a.get(name) in (None, ''):
            raise KTCError(f'{name} is needed')


def _seconds(a, name):
    value = a.get(name)
    if value is not None and not 0 <= float(value) <= MAX_WAIT:
        raise KTCError(f'{name} is a number of seconds, at most {MAX_WAIT:g}')
    return value


def _made_for(a, names, exact=()):
    """What a token is bound to: names as a person may spell them, values exactly as given."""
    return (tuple(_fold(a.get(n, '')) for n in names)
            + tuple(json.dumps(a.get(n), sort_keys=True, ensure_ascii=False) for n in exact))


def _token(tool, made_for, plan):
    """A new token for a change. It retires an older token for the same thing: one preview, one send."""
    now = time.monotonic()
    target = (tool, plan['system']['nav_id'], plan['shape'], plan.get('block'), plan.get('variable'))
    for old in [t for t, entry in _tokens.items() if entry[0] < now or entry[4] == target]:
        del _tokens[old]
    token = secrets.token_hex(4)
    _tokens[token] = (now + TOKEN_TTL, tool, made_for, plan, target)
    return token


def _redeem(token, tool, made_for):
    entry = _tokens.get(token)
    if entry is None or entry[0] < time.monotonic() or entry[1] != tool:
        raise KTCError('this confirm_token is unknown, used, older than 5 minutes or replaced by a newer preview: '
                       'make a new preview and show it to the user')
    if entry[2] != made_for:
        raise KTCError('this confirm_token belongs to another change than the one asked for now: repeat the arguments of the '
                       'preview exactly, or make a new preview')
    del _tokens[token]
    return entry[3]


def _shown(plan):
    return {k: v for k, v in plan.items() if not k.startswith('_') and k != 'var_id'}


def _given_token(a):
    """The confirm_token of a call, or None for a preview. Anything but a text is refused."""
    token = a.get('confirm_token')
    if token is None:
        return None
    if not isinstance(token, str) or not token:
        raise KTCError('confirm_token is the text a preview gave: leave it out to get a preview')
    return token


def t_component(a):
    with session() as k:
        return k.components(a.get('system'), a.get('component'))


def t_block(a):
    _need(a, 'component', 'block')
    with session() as k:
        return k.block(a.get('system'), a['component'], a['block'], _seconds(a, 'wait'))


def t_set_value(a):
    _need(a, 'component', 'block', 'variable', 'value')
    made_for = _made_for(a, ('system', 'component', 'block', 'variable'), ('value',))
    verify = _seconds(a, 'verify_wait')
    token = _given_token(a)
    with session() as k:
        if token:
            plan = _redeem(token, 'ktc_set_value', made_for)
            try:
                return k.write(plan, verify)
            finally:
                _cache.pop(plan['system']['nav_id'], None)
        plan = k.prepare(a.get('system'), a['component'], a['block'], a['variable'], a['value'])
    return _offer(dict(_shown(plan), preview=True), 'ktc_set_value', made_for, plan, 'this change (component, variable, from, to)')


def _offer(out, tool, made_for, plan, what):
    if cfg().writes_now():
        out['confirm_token'] = _token(tool, made_for, plan)
        out['next'] = (f'Nothing has been sent. Show the user {what}' + (' and the warning' if out.get('warning') else '')
                       + f'. Only when the user says yes in the conversation, call {tool} '
                       'again with the same arguments plus this confirm_token (good for 5 minutes, once).')
    else:
        out['next'] = ('Nothing has been sent, and nothing can be: writes are switched off in this installation '
                       '(KTC_WRITES=1 in its settings file turns them on).')
    return out


def t_acknowledge_alarm(a):
    _need(a, 'component')
    made_for = _made_for(a, ('system', 'component', 'alarm'))
    token = _given_token(a)
    with session() as k:
        if token:
            plan = _redeem(token, 'ktc_acknowledge_alarm', made_for)
            try:
                return k.acknowledge(plan)
            finally:
                _cache.pop(plan['system']['nav_id'], None)
        plan = k.prepare_acknowledge(a.get('system'), a['component'], a.get('alarm'))
    return _offer(dict(_shown(plan), preview=True), 'ktc_acknowledge_alarm', made_for, plan, 'which alarm on which component')


def t_write_log(a):
    limit = max(1, min(int(a.get('limit') or 20), 200))
    entries = read_log(cfg().audit)
    return {'file': os.path.abspath(os.path.expanduser(cfg().audit)), 'entries': entries[-limit:],
            'not_seen_yet': open_writes(entries, datetime.datetime.now(cfg().tz))}


def t_alarm_list(a):
    with session() as k:
        return k.alarms(history=a.get('history') is True, limit=a.get('limit', 50))


def t_graphs(a):
    with session() as k:
        return k.graphs(a.get('system'))


def t_documents(a):
    with session() as k:
        return k.documents(a.get('system'))


SYSTEM = {'type': 'string', 'description': 'System name as ktc_systems lists it (case and å/ä/ö do not matter, a unique part is '
                                           'enough), the end of its path when several share a name ("Hus B / Värmecentral"), or '
                                           'its nav_id or system_id. May be left out when there is only one system.'}
WAIT = {'type': 'number', 'description': f'Seconds to wait at most for the values to arrive, at most {MAX_WAIT:g}. Default from '
                                         f'the settings ({DEFAULT_WAIT:g}). A reading ends earlier once every value is in, or once '
                                         'no new value has come for KTC_SETTLE seconds. Raise it when a result says signals had '
                                         'no value when the wait ended.'}
REFRESH = {'type': 'boolean', 'description': 'Read from the portal again even if a reading from the last minute is at hand.'}

COMPONENT = {'type': 'string', 'description': 'Component name as the picture shows it (VV1-GT1), a unique part of it, or the '
                                              'shape number ktc_component lists.'}
BLOCK = {'type': 'string', 'description': 'Block of the component, by name (RC) or label (Regulator), as ktc_component lists them.'}
TOKEN = {'type': 'string', 'description': 'The confirm_token of the preview, after the user said yes to it. Leave out to get the preview.'}

TOOLS = [
    ('ktc_whoami', 'Who the server is logged in as: user, customer, the write level the login has in the portal, portal version, '
     'and whether changing the plant is switched on in this installation.', {}, [], t_whoami),
    ('ktc_systems', "The portal's navigation tree as this login sees it: the customer and every node below it (buildings, systems "
     'such as a värmecentral or ventilation) with name, path and ids. Read it first: every customer has its own set of systems.',
     {}, [], t_systems),
    ('ktc_summary', 'The state of one system as text for a person: what is in alarm or has no value first, then one line per '
     'reading with unit and setpoint where known. The quickest way to answer "how is the heating / hot water / ventilation".',
     {'system': SYSTEM, 'wait': WAIT, 'refresh': REFRESH}, [], t_summary),
    ('ktc_values', 'Every signal of one system as data: component, signal name, block variable, value (number, true/false, or '
     'null when the portal has none), the portal\'s own text, unit where the picture shows one, time of the value, and per '
     'component the alarm status codes that are not zero. Units are paired with signals by value and left out when not certain.',
     {'system': SYSTEM, 'component': {'type': 'string', 'description': 'Only components whose name holds this text, e.g. VV1 or GT1.'},
      'wait': WAIT, 'refresh': REFRESH}, [], t_values),
    ('ktc_alarm_counts', 'The alarm counters the portal shows in its footer: active unacknowledged, active acknowledged, '
     'inactive unacknowledged.', {}, [], t_alarm_counts),
    ('ktc_alarms', 'The alarm counters plus the points that are in alarm right now, by system and component, taken from the live '
     'alarm status of each signal. Without system: every system (a slow system makes this slow).',
     {'system': SYSTEM, 'wait': WAIT, 'refresh': REFRESH}, [], t_alarms),
    ('ktc_alarm_list', 'The alarm list as the portal shows it under alarm handling: per alarm its status in the portal\'s words '
     '(active or not, acknowledged or not), acknowledged as true or false, priority, system, tag, text, when it was raised and '
     'whether it was forwarded. history=true gives the alarm history instead: alarms that are over, with when each returned. '
     'Newest first, as the portal sorts them. complete=true only when the whole list was read and did not change while its '
     'pages were read; otherwise complete=false and reason says why (more rows than limit, the list changed while it was read, '
     'a pager that does not end). To acknowledge an alarm use ktc_acknowledge_alarm on the component the tag names.',
     {'history': {'type': 'boolean', 'description': 'The alarm history instead of the alarms that are open now.'},
      'limit': {'type': 'integer', 'description': 'Rows at most, default 50, never more than 500.'}}, [], t_alarm_list),
    ('ktc_graphs', 'The saved trend graphs of a system: name and id. (Reading the history itself is not built yet.)',
     {'system': SYSTEM}, [], t_graphs),
    ('ktc_documents', 'The documents attached to a system, such as the driftkort: name, id, file type. (Download is not built yet.)',
     {'system': SYSTEM}, [], t_documents),
    ('ktc_component', 'What is behind the symbols of a system: per component its blocks (regulator, heating curve, alarm limits, '
     'output with manual override, pump control...) and the alarm acknowledgements the portal offers for it right now. One '
     'component when component is given, otherwise all of them (one request per symbol, so slower).',
     {'system': SYSTEM, 'component': COMPONENT}, [], t_component),
    ('ktc_block', 'The dialog of one block of a component: every variable with its value, and for the ones a user can set '
     '(writable) the kind (number, choice, switch, text), unit, decimals and choices. This is where setpoints, curve points, '
     'alarm limits and manual override are read. pending_write marks a variable with a write that was sent (state accepted) or '
     'perhaps sent (state unknown) and that the plant has not shown yet.',
     {'system': SYSTEM, 'component': COMPONENT, 'block': BLOCK, 'wait': WAIT}, ['component', 'block'], t_block),
    ('ktc_set_value', 'Change one settable variable of a block (a setpoint, a curve point, a limit, a manual override). Without '
     'confirm_token it only answers with a preview: the variable, its current value and what would be sent. Show that to the user; '
     'after their yes, call again with the same arguments and the confirm_token. The portal states no limits, so a value is only '
     'checked for its kind. After the write the tool waits verify_wait seconds for the new value; a plant can take minutes, so '
     'verified=false means "not seen yet", never "failed", and the write must not be repeated. An error that says the change may '
     'or may not have been made means exactly that: do not repeat it, read the block later. A preview with a warning has a write '
     'to the same variable still on its way. Every write is logged before it is sent.',
     {'system': SYSTEM, 'component': COMPONENT, 'block': BLOCK,
      'variable': {'type': 'string', 'description': 'Variable as ktc_block names it (RC.Setting; Setting is enough), or the title of its field.'},
      'value': {'type': ['number', 'string', 'boolean'], 'description': 'The new value: a number, one of the choices, true/false or '
                                                                         'one of the two texts of a switch, or a text.'},
      'confirm_token': TOKEN,
      'verify_wait': {'type': 'number', 'description': f'Seconds to wait for the new value to show, 0 to {MAX_WAIT:g}. Default from the '
                                                       f'settings ({DEFAULT_VERIFY:g}).'}},
     ['component', 'block', 'variable', 'value'], t_set_value),
    ('ktc_acknowledge_alarm', 'Acknowledge an alarm of a component (what "Kvittera" in the portal does). Without confirm_token it '
     'only answers with a preview of what the portal offers to acknowledge on that component; after the user\'s yes, call again '
     'with the same arguments and the confirm_token. A component with several alarms needs alarm to say which. Acknowledging '
     'does not remove the cause of an alarm. Every acknowledgement is logged before it is sent.',
     {'system': SYSTEM, 'component': COMPONENT,
      'alarm': {'type': 'string', 'description': 'Which alarm, by its label or a unique part of it, when the component has several; '
                                                 '"all" for every one on offer.'},
      'confirm_token': TOKEN}, ['component'], t_acknowledge_alarm),
    ('ktc_write_log', 'The last lines of the log of changes (set value, acknowledge): when, who, what, from, to, and the state of '
     'each (sending, accepted, refused, unknown, seen, not_seen). not_seen_yet lists the writes the plant has not been seen to show.',
     {'limit': {'type': 'integer', 'description': 'How many entries, default 20.'}}, [], t_write_log),
]
TOOL_MAP = {t[0]: t for t in TOOLS}
CHANGING = {'ktc_set_value', 'ktc_acknowledge_alarm'}        # a client should ask its user before each call of these


# ---------------------------------------------------------------- JSON-RPC over stdio
def send(msg):
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def handle(req):
    method, rid = req.get('method'), req.get('id')
    if method == 'initialize':
        ver = (req.get('params') or {}).get('protocolVersion') or '2025-06-18'
        return {'protocolVersion': ver, 'capabilities': {'tools': {}}, 'instructions': INSTRUCTIONS, 'serverInfo': SERVER_INFO}
    if method == 'ping':
        return {}
    if method == 'tools/list':
        return {'tools': [{'name': n, 'description': d,
                           'inputSchema': {'type': 'object', 'properties': p, 'required': r, 'additionalProperties': False},
                           'annotations': {'readOnlyHint': n not in CHANGING, 'destructiveHint': n in CHANGING,
                                           'idempotentHint': n not in CHANGING, 'openWorldHint': True}}
                          for n, d, p, r, _ in TOOLS]}
    if method == 'tools/call':
        if rid is None:
            return None                   # a notification gets no answer, so it may not change anything either
        p = req.get('params')
        p = p if isinstance(p, dict) else {}
        name, args = p.get('name'), p.get('arguments')
        if not isinstance(name, str) or name not in TOOL_MAP:
            return _error(f'unknown tool {name}' if isinstance(name, str) or name is None else 'the tool name must be a text')
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _error(f'the arguments of {name} must be an object')
        try:
            _check_arguments(name, args)
            out = TOOL_MAP[name][4](args)
            text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1)
            return {'content': [{'type': 'text', 'text': scrub(text)}]}
        except KTCError as e:
            return _error(f'KTC error: {e}')
        except Exception as e:  # noqa: BLE001
            print(scrub(traceback.format_exc()), file=sys.stderr)
            return _error(f'{type(e).__name__}: {e}')
    if rid is not None:
        raise LookupError(method)
    return None


def _error(text):
    return {'content': [{'type': 'text', 'text': scrub(text)}], 'isError': True}


JSON_TYPES = {'string': lambda v: isinstance(v, str), 'boolean': lambda v: isinstance(v, bool),
              'integer': lambda v: type(v) is int, 'number': lambda v: type(v) in (int, float) and math.isfinite(v)}


def _check_arguments(name, args):
    """The arguments a tool was called with, against its schema: no names it does not take, and
    each value of the kind it says. null counts as left out."""
    props = TOOL_MAP[name][2]
    unknown = sorted(set(args) - set(props))
    if unknown:
        raise KTCError(f'{name} has no argument {", ".join(unknown)} (it takes: {", ".join(props) or "none"})')
    for key, value in args.items():
        kinds = props[key].get('type')
        kinds = [kinds] if isinstance(kinds, str) else kinds or []
        if value is not None and kinds and not any(JSON_TYPES[k](value) for k in kinds):
            shown = json.dumps(value, ensure_ascii=False)[:40]
            raise KTCError(f'{key} must be {" or ".join(("an " if k[0] in "aeiou" else "a ") + k for k in kinds)}, not {shown}')


def main():
    try:
        serve()
    finally:
        close_session()


def serve():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(req, dict):
            continue
        rid = req.get('id')
        try:
            res = handle(req)
            if rid is not None:
                send({'jsonrpc': '2.0', 'id': rid, 'result': res})
        except LookupError as e:
            send({'jsonrpc': '2.0', 'id': rid, 'error': {'code': -32601, 'message': f'method not found: {e}'}})
        except Exception as e:  # noqa: BLE001
            if rid is not None:
                send({'jsonrpc': '2.0', 'id': rid, 'error': {'code': -32603, 'message': scrub(str(e))}})


if __name__ == '__main__':
    main()
