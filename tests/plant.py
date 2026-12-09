"""The plant behind the stub portal: a made-up district-heating substation ("Värmecentral").

Nothing in this file comes from a real installation. Component names, shape and element ids,
signal tags, readings, alarm codes, setpoints and clock times are invented. What is kept is the
vocabulary of the portal software, because the client's parsers depend on it: the block
variables (AV Ingång.Value, RC.Value, ...), the labels of the blocks, the attribute names of a
poll, the status icons and the Swedish phrases of the status table and the menus.

PLANT is the data. flowchart_contents(), opc_dynamics() and status_details() write it out as
the three answers of the portal's flowchart service (LoadFlowChart Contents, GetOPCDynamics,
GetStatusDetails) in the format the portal uses. dialogs() and symbol_menus() are what the
stub answers when a symbol's menu or the dialog of one of its blocks is opened.
"""
import html

ITEM = 5001                               # item id of the picture
TAG = 'EX1.'                              # every signal tag starts with this
SOURCE = 'OPC-EXEMPEL (UA)'               # the data source named above the status table
SOURCE_TIME, SIGNAL_TIME, DIALOG_TIME = '14:25:10', '14:25:08', '14:25:16'

# What a ColorBool element of the picture is told to show.
NORMAL, ALARM, QUIET, ON, RUNNING = '#f4f4f4:#b8b8b8', '#ff7070:#e00000', '#b8b8b8', '#50e050:#0a7a0a', '#0a7a0a'

# The id the portal has for a variable of a block type: the BlockVarIds of a poll.
BLOCK_VARS = {
    'AV Givarfel.AlarmSensorStatus': 301, 'AV Ingång.Value': 302, 'AV Utgång.ManOverride': 311, 'AV Utgång.Value': 312,
    'DV Digitalt Larm.AlarmStatus': 321, 'DV Utgång.ManOverride': 331, 'DV Utgång.Value': 332,
    'RC.AlarmStatus': 341, 'RC.Value': 342,
    'MB Värmemätare.Energi': 351, 'MB Värmemätare.Volym': 352, 'MB Värmemätare.Effekt': 353, 'MB Värmemätare.Flöde': 354,
    'MB Elmätare.Energi': 361, 'MB Elmätare.Ström': 362,
}


def reading(element, shows):
    """A text box of the picture: a reading with its unit, '--- unit' while there is no value."""
    return element, 'TextValue:TextBox', shows


def colour(element, shows):
    return element, 'ColorBool', shows


def flag(element, shows=''):
    """A text that is shown only in one state (manual override): empty otherwise."""
    return element, 'TextBool:TextBox', shows


def component(name, shape, signals=(), caption=True, blocks=(), acks=()):
    """One symbol of the picture and its block in the status table.
    signals: (tag, block variable, value as the status table prints it or None for a value that
              never arrives, the element of the picture that shows it)
    caption: whether the picture prints the name next to the symbol
    blocks:  (label, block name) of the symbol's menu
    acks:    (label, component id, variable id) of the alarm acknowledgements on offer"""
    return {'name': name, 'shape': shape, 'caption': caption, 'signals': list(signals), 'blocks': list(blocks), 'acks': list(acks)}


# In the order of the status table, which is by name. The picture goes by shape id.
PLANT = [
    component('Belysning gård', 212, blocks=[('Termostat', 'TM')], signals=[        # yard lighting, on
        ('DUC1.DV05.Value', 'DV Utgång.Value', 'True', colour(213, ON))]),
    component('EM1', 220, signals=[                                                 # electricity meter that does not answer
        ('DUC2.MB02.Value1', 'MB Elmätare.Energi', None, reading(221, '--- MWh')),
        ('DUC2.MB02.Value2', 'MB Elmätare.Ström', None, reading(222, '--- A'))]),
    component('FV1-GT1', 124, blocks=[('Givarfelslarm', 'AV Givarfel')],            # district heating supply: sensor dead
              acks=[('Givarfelslarm Kvittera', 4381, 3002), ('Högtemperatur Kvittera', 4382, 3003)], signals=[
        ('DUC1.AV01.AlarmSensorStatus', 'AV Givarfel.AlarmSensorStatus', '33', colour(125, ALARM)),
        ('DUC1.AV01.Value', 'AV Ingång.Value', None, reading(126, '--- °C'))]),
    component('FV1-GT2', 132, signals=[                                             # district heating return: sensor dead
        ('DUC1.AV02.AlarmSensorStatus', 'AV Givarfel.AlarmSensorStatus', '35', colour(133, ALARM)),
        ('DUC1.AV02.Value', 'AV Ingång.Value', None, reading(134, '--- °C'))]),
    component('GT-UTE', 196, caption=False, signals=[                               # outdoor temperature
        ('DUC1.AV03.AlarmSensorStatus', 'AV Givarfel.AlarmSensorStatus', '0', colour(197, NORMAL)),
        ('DUC1.AV03.Value', 'AV Ingång.Value', '-4,37', reading(198, '-4,4 °C'))]),
    component('GX-UTE', 204, caption=False, signals=[                               # outdoor light: dark
        ('DUC1.AV04.Value', 'AV Ingång.Value', '0', reading(205, '0 lux'))]),
    component('Läckagelarm', 236, signals=[                                         # leak alarm, quiet
        ('DUC1.DV01.AlarmStatus', 'DV Digitalt Larm.AlarmStatus', '0', colour(237, NORMAL))]),
    component('Summalarm', 228, signals=[                                           # collective alarm, quiet
        ('DUC1.DV02.AlarmStatus', 'DV Digitalt Larm.AlarmStatus', '0', colour(229, NORMAL))]),
    component('VM1', 140, signals=[                                                 # heat meter
        ('DUC2.MB01.Value1', 'MB Värmemätare.Energi', '1284,6', reading(141, '1\xa0284,6 MWh')),
        ('DUC2.MB01.Value2', 'MB Värmemätare.Volym', '30517,42', reading(142, '30\xa0517 m³')),
        ('DUC2.MB01.Value3', 'MB Värmemätare.Effekt', '61,4', reading(143, '61,4 kW')),
        ('DUC2.MB01.Value4', 'MB Värmemätare.Flöde', '0,42', reading(144, '0,42 l/s'))]),
    component('VS1-GP1', 172, caption=False, signals=[                              # pressure of the radiator circuit
        ('DUC1.AV05.Value', 'AV Ingång.Value', '1,62', reading(173, '1,62 bar'))]),
    component('VS1-GT1', 156, signals=[                                             # radiator supply, with its regulator
        ('DUC1.AV06.AlarmSensorStatus', 'AV Givarfel.AlarmSensorStatus', '0', colour(157, NORMAL)),
        ('DUC1.AV06.Value', 'AV Ingång.Value', '41,37', reading(158, '41,4 °C')),
        ('DUC1.RC01.AlarmStatus', 'RC.AlarmStatus', '0', colour(159, QUIET)),
        ('DUC1.RC01.Value', 'RC.Value', '42,5', reading(159, '42,5 °C'))]),
    component('VS1-P1', 164, signals=[                                              # radiator pump, running
        ('DUC1.DV03.AlarmStatus', 'DV Digitalt Larm.AlarmStatus', '0', colour(165, NORMAL)),
        ('DUC1.DV04.Mode', 'DV Utgång.ManOverride', '0', flag(167)),
        ('DUC1.DV04.Value', 'DV Utgång.Value', 'True', colour(166, RUNNING))]),
    component('VV1-GT1', 180, blocks=[('Givarfelslarm', 'AV Givarfel'), ('Regulator', 'RC')],   # hot water: too cold, in alarm
              acks=[('Regleravvikelse  Kvittera', 4380, 3001)], signals=[
        ('DUC1.AV07.AlarmSensorStatus', 'AV Givarfel.AlarmSensorStatus', '0', colour(181, NORMAL)),
        ('DUC1.AV07.Value', 'AV Ingång.Value', '47,82', reading(182, '47,8 °C')),
        ('DUC1.RC02.AlarmStatus', 'RC.AlarmStatus', '12', colour(183, ALARM)),
        ('DUC1.RC02.Value', 'RC.Value', '52', reading(183, '52,0 °C'))]),
    component('VV1-SV1', 188, signals=[                                             # hot water valve
        ('DUC1.AV08.Mode', 'AV Utgång.ManOverride', '0', flag(190)),
        ('DUC1.AV08.Value', 'AV Utgång.Value', '37,6', reading(189, '38 %'))]),
    component('VVX1', 148),                                                         # heat exchanger: a symbol without signals
]
# Shapes of the picture that are no component (frames, pipes, headings): (shape id, caption or '').
DECORATION = [(101, ''), (104, 'Fjärrvärme'), (107, 'Radiatorkrets'), (110, 'Tappvarmvatten'), (113, '')]
SHAPE = {c['name']: c['shape'] for c in PLANT}


# ---------------------------------------------------------------- the three answers
def flowchart_contents(plant=PLANT):
    """LoadFlowChart Contents: the picture once for old Internet Explorer (VML) and once as SVG,
    each with the script that gives every symbol its context menu. The client reads the groups
    and captions of the SVG copy; a caption has '@' where the name has a space."""
    shapes = sorted([(shape, caption, False) for shape, caption in DECORATION]
                    + [(c['shape'], c['name'] if c['caption'] else '', True) for c in plant])
    svg, script = '', []
    for n, (shape, caption, symbol) in enumerate(shapes):
        x, y = 35 + 150 * (n % 5), 55 + 120 * (n // 5)         # five symbols to a row
        name = html.escape(caption, quote=False).replace(' ', '@')
        label = f'<text id="{ITEM}:{shape}:caption" x="{x}" y="{y + 48}">{name}</text>' if caption else ''
        svg += f'<g id="{ITEM}:{shape}" x="{x}" y="{y}" height="36" width="36">{label}</g>'
        if symbol:
            fn = f'initContextMenuComp{ITEM}{shape}'
            script.append(f'g_FlowChartContainer.registerMouseEvent("{ITEM}:{shape}", "rightclick", {fn}); '
                          f'function {fn}(e) {{ g_FlowChartContainer.initContextMenu("{shape}"); }}')
    script = ' '.join(script)
    return ('<webobject type="FlowChart">'
            f'<code browser="IE6"><presentation format="Vml"><v:group id="manodoflowchart:{ITEM}" /></presentation>'
            f'<logic format="JavaScript_IE"><script>{script}</script></logic></code>'
            f'<code browser="Ie8Ie9MozWebKit"><presentation format="Svg"><svg id="manodoflowchart:{ITEM}">{svg}</svg></presentation>'
            f'<logic format="Ie8Ie9MozWebKit"><script>{script}</script></logic></code></webobject>')


def opc_dynamics(plant=PLANT):
    """A GetOPCDynamics answer that carries every element of the picture."""
    cmds = [{'ElementId': f'{ITEM}:{element}', 'AttributeName': attribute, 'AttributeValue': shows, 'BlockVarIds': [BLOCK_VARS[variable]]}
            for c in plant for _, variable, _, (element, attribute, shows) in c['signals']]
    cmds.sort(key=lambda cmd: int(cmd['ElementId'].split(':')[1]))
    return {'__type': 'Manodo.SCADA.FlowChartWebModule.OPCDynWebService.GetOPCDynamicsRes', 'setCmds': cmds,
            'createCmds': [], 'removeCmds': [], 'ErrorString': '', 'FriendlyMessage': None, 'StatusCode': 1}


FRESH = '<img src="getImage.aspx?itemId=WEB_OPC_INFO_MINI_2" title="Värde nyligen mottaget.">'
WAITING = '<img src="getImage.aspx?itemId=WEB_OPC_INFO_MINI_3" title="Väntar på värde.">'


def cell(cls, content):
    return f'<td class="FlowChart_Status_{cls}">{content}</td>'


def status_details(plant=PLANT, waiting=False, more=''):
    """GetStatusDetails: the table of the data source, then the table of the signals with a
    heading per component. waiting=True is the table right after a picture is loaded, when no
    signal has its value yet. `more` is put in as further rows (an open dialog)."""
    rows = ''
    for c in plant:
        if not c['signals']:
            continue
        rows += f'<tr><td colspan="5" class="FlowChart_Status_Caption">{html.escape(c["name"], quote=False)}</b></td></tr>'
        for tag, variable, value, _ in c['signals']:
            has = value is not None and not waiting
            rows += ('<tr>' + cell('Center', FRESH if has else WAITING) + cell('Left', TAG + tag) + cell('Left', value if has else '---')
                     + cell('Center', SIGNAL_TIME if has else '00:00:00') + cell('Left', variable) + '</tr>')
        rows += '<tr><td colspan="5" align="left" style="WORD-BREAK:BREAK-ALL;"></td></tr>'
    return ('<table border="0" cellpadding="3" cellspacing="1">'
            f'<tr><td colspan="2" class="FlowChart_Status_Caption">{SOURCE}</td></tr>'
            '<tr>' + cell('HeaderCenter', 'Status') + cell('HeaderCenter', 'Tidsstämpel') + '</tr>'
            '<tr>' + cell('Center', FRESH) + cell('Center', SOURCE_TIME) + '</tr></table><br /><br />'
            '<table border="0" cellpadding="3" cellspacing="1" width="665"><tr>' + cell('HeaderCenter', 'Status')
            + cell('HeaderLeft', 'Signal') + cell('HeaderLeft', 'Värde') + cell('HeaderCenter', 'Tidsstämpel')
            + cell('HeaderLeft', 'Blockvariabel') + '</tr>' + rows + more + '</table>')


# ---------------------------------------------------------------- menus and dialogs
def symbol_menus(plant=PLANT):
    """shape id -> (blocks [(label, block name)], alarm acknowledgements [(label, component id, variable id)])"""
    return {c['shape']: (list(c['blocks']), list(c['acks'])) for c in plant if c['blocks'] or c['acks']}


def field(var_id, variable, kind, value, text, title='', **extra):
    """One row of a block dialog. var_id None = shown but not writable; value None = never arrives."""
    return dict(id=var_id, variable=variable, kind=kind, value=value, text=text, title=title, pending=None, **extra)


def dialogs():
    """(shape id, block name) -> the dialog of that block."""
    return {
        (SHAPE['VV1-GT1'], 'RC'): {'label': 'Regulator', 'fields': [
            field(506, 'RC.AlarmPriority', '0', '2', 'B-Larm', 'Prioritet', enum=['0:Ingen', '1:C-Larm', '2:B-Larm', '3:A-Larm'], decimals=0),
            field(504, 'RC.AlarmHighLimit', '3', '68', '68,0 °C', 'Höglarm', decimals=1),
            field(502, 'RC.AlarmDelay', '1', '180', '180 sec', 'Fördröjning', decimals=0),
            field(503, 'RC.Enable', '4', 'True', 'Aktiverad', 'Larmfunktion', texts=['Blockerad', 'Aktiverad']),
            field(501, 'RC.Setting', '3', '52', '52,0 °C', decimals=1),
            field(None, 'RC.Value', None, '52', '52,0 °C'),
            field(None, 'RC.Offset1', None, None, '--- °C')]},
        (SHAPE['VV1-GT1'], 'AV Givarfel'): {'label': 'Givarfelslarm', 'fields': [
            field(511, 'AV Givarfel.Enable', '4', 'True', 'Aktiverad', 'Larmfunktion', texts=['Blockerad', 'Aktiverad'])]},
        (SHAPE['Belysning gård'], 'TM'): {'label': 'Termostat', 'fields': [
            field(528, 'TM.LimitOff', '3', '15', '15,0', 'Stoppvärde', decimals=1),
            field(530, 'TM.Label', '2', 'Innergård', 'Innergård', 'Text'),
            field(531, 'TM.Start', '5', '2026-01-01 06:00', '2026-01-01 06:00', 'Starttid'),
            field(532, 'TM.Dead', '3', None, '---', decimals=1)]},
    }
