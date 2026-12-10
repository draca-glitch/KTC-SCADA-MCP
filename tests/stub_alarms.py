"""The alarm list and the alarm history of the imitation portal.

The real portal has no JSON service for them. They are modules of its main page, one WebForms
form: a partial postback swaps the module shown in the group panel, and each of the two is a
grid of ten rows a page with a pager. What the form must carry is what the real one checks:
the view state and the hidden field naming the module have to agree, or the page fails.

Everything here is invented: names, ids, times. The markup has the shape of the real one.
"""
import html
import re

FLOW, ALARMS, HISTORY = 18, 38, 44
GROUP = 2
ROOT = '__CTRL_TMPL_7$__CTRL_TMPL_8$'
PANEL = ROOT + '__UDP_GRP_2'
PANEL_ID = PANEL.replace('$', '_')
ACTIVE = ROOT + '__HDF_ACTIVEMODULEID_GRP_2'
MODULE_MAP = 'x$hdfModuleNamePortalModuleIdMap'
NAMES = {'Manodo.SCADA.FlowChartWebModule': FLOW, 'Manodo.Scada.TrendChart': 40, 'Manodo.SCADA.AlarmHandler': ALARMS,
         'Manodo.Scada.AlarmHistory': HISTORY}
STATUS = {'active': ('statAkt.png', 'Larmet är aktivt i anläggningen och ej kvitterat på DHC-nivå', '1', 'False'),
          'acked': ('statKvitt.png', 'Larmet är aktivt i anläggningen och kvitterat på DHC-nivå', '3', 'True')}
PRIORITY = {'A': ('aLarmIcn.png', 'A-Larm', '1'), 'B': ('bLarmIcn.png', 'B-Larm', '2')}
SYSTEM = ('Brf Exempel', 'Värmecentral')


def delta(parts):
    return ''.join(f'{len(content)}|{kind}|{ident}|{content}|' for kind, ident, content in parts)


class AlarmDesk:
    def __init__(self):
        self.alarms = [
            {'id': 7003, 'state': 'acked', 'priority': 'B', 'system': SYSTEM, 'tag': 'Brf Exempel-VC-FV1-GT1',
             'text': 'Givarfelslarm', 'raised': '2026-12-09 11:20:05'},
            {'id': 7004, 'state': 'active', 'priority': 'B', 'system': SYSTEM, 'tag': 'Brf Exempel-VC-FV1-GT2',
             'text': 'Givarfelslarm', 'raised': '2026-12-09 11:20:05'},
            {'id': 7001, 'state': 'active', 'priority': 'A', 'system': SYSTEM, 'tag': 'Brf Exempel-VC-VV1-GT1-',
             'text': 'Låg temp & "larm" <1>', 'raised': '2026-12-09 10:51:12'},
        ]
        self.history = [
            {'id': 6900 - n, 'priority': 'A' if n % 4 == 0 else 'B', 'system': ('Brf Exempel', 'Ventilation') if n % 3 else SYSTEM,
             'tag': f'Brf Exempel-V-TF{n + 1} Driftlarm', 'text': 'Larm', 'raised': f'2026-{11 - n % 9:02d}-{20 - n:02d} 08:{n:02d}:00',
             'returned': f'2026-{11 - n % 9:02d}-{21 - n:02d} 09:{n:02d}:30'}
            for n in range(12)]
        self.page_size = 10
        self.names = dict(NAMES)
        self.endless = False          # a pager that always has another page
        self.stuck = False            # a pager that names a page after the last one and never gets there
        self.window = 0               # a pager that shows this many page numbers at a time, with '...' around them
        self.info = False             # a pager that states how many rows there are
        self.spoil = []               # how the next posts of the form are answered wrongly: 'error', 'login', 'garbage', 'no_panel'
        self.posts = []               # every form that was posted
        self.pressed = []             # buttons of the page that a post pressed, other than the pager's next
        self.switches = 0
        self.turns = 0

    # -- what a session shows -------------------------------------------------------
    @staticmethod
    def state(session):
        return session.setdefault('module', FLOW), session.setdefault('page', 1)

    def viewstate(self, module, page):
        return f'/wEPstub:{module}:{page}=='

    def _rows(self, module):
        return self.alarms if module == ALARMS else self.history

    def _pages(self, module):
        return max(1, -(-len(self._rows(module)) // self.page_size))

    def _grid(self, module, page):
        m = f'{ROOT}__CTRL_MDL_{module}_9$grdAlarms'
        mid = m.replace('$', '_')
        live = module == ALARMS
        heads = (['Status'] if live else []) + ['Prioritet', 'System', 'Beteck.', 'Text', 'Inkom'] + (['Förmedl.'] if live else ['Återgått'])
        hidden = 6 if live else 8
        head = ''.join(f'<th scope="col" class="rgHeader"><a href="javascript:__doPostBack(&#39;{m}$ctl00$ctl02$ctl01$ctl{n:02d}&#39;,'
                       f'&#39;&#39;)">{h}</a></th>' for n, h in enumerate(heads))
        head += ''.join('<th scope="col" class="rgHeader" style="display:none;"><a href="#"></a></th>' for _ in range(hidden))
        pages = self._pages(module)
        last = page + 1 if self.endless else pages + self.stuck
        first = 1
        if self.window:
            first = (page - 1) // self.window * self.window + 1
            last = min(first + self.window - 1, last)
        numbers = ''.join(('<a onclick="return false;" class="rgCurrentPage" href="#">' if n == page else '<a href="#">')
                          + f'<span>{n}</span></a>' for n in range(first, last + 1))
        if self.window:
            dots = '<a href="#"><span>...</span></a>'
            numbers = (dots if first > 1 else '') + numbers + (dots if last < pages else '')
        info = (f'<div class="rgWrap rgInfoPart">&nbsp;Sida <strong>{page}</strong> av <strong>{pages}</strong>, '
                f'poster <strong>{len(self._rows(module))}</strong>.</div>') if self.info else ''
        pager = (
            f'<tfoot><tr class="rgPager"><td colspan="{len(heads)}"><table summary="Data pager" style="width:100%;">'
            '<caption><span style=\'display: none\'>Data pager</span></caption><thead><tr><th scope="col">Data pager</th></tr></thead>'
            '<tbody><tr><td class="rgPagerCell NextPrevAndNumeric"><div class="rgWrap rgArrPart1">'
            f'<input type="submit" name="{m}$ctl00$ctl03$ctl01$ctl02" value=" " onclick="return false;" title="Första Sida" class="rgPageFirst" />'
            f'<input type="submit" name="{m}$ctl00$ctl03$ctl01$ctl03" value=" " onclick="return false;" title="Föregående Sida" class="rgPagePrev" />'
            f'</div><div class="rgWrap rgNumPart">{numbers}</div><div class="rgWrap rgArrPart2">'
            f'<input type="submit" name="{self.next_button(module)}" value=" " title="Nästa Sida" class="rgPageNext" />'
            f'<input type="submit" name="{m}$ctl00$ctl03$ctl01$ctl11" value=" " title="Sista Sida" class="rgPageLast" />'
            '</div><div class="rgWrap rgAdvPart"><span class="rgPagerLabel">Rader per sida</span>'
            f'<div id="{mid}_ctl00_ctl03_ctl01_PageSizeComboBox" class="RadComboBox"><table summary=""><caption>PageSizeComboBox</caption>'
            f'<tr class="rcbReadOnly"><td class="rcbInputCell"><input name="{m}$ctl00$ctl03$ctl01$PageSizeComboBox" type="text" '
            f'class="rcbInput" value="{self.page_size}" readonly="readonly" /></td><td class="rcbArrowCell"><a href="#">select</a></td></tr>'
            f'</table><input name="{mid}_ctl00_ctl03_ctl01_PageSizeComboBox_ClientState" type="hidden" /></div></div>{info}</td></tr></tbody>'
            '</table></td></tr></tfoot>')
        shown = self._rows(module)[(page - 1) * self.page_size:page * self.page_size]
        if self.endless:
            shown = [dict(a, tag=f'{a["tag"]} p{page}') for a in self._rows(module)[:self.page_size]]
        body = ''.join(self._row(module, mid, n, a) for n, a in enumerate(shown))
        if not shown:
            body = f'<tr class="rgNoRecords"><td colspan="{len(heads)}" style="text-align:left;"><div>Inga poster att visa.</div></td></tr>'
        return (f'<div id="{mid}" class="RadGrid RadGrid_Default" ClientDataKeyNames="Alarm_Id, External_Id, System_Id">'
                f'<table class="rgMasterTable rgClipCells" id="{mid}_ctl00"><colgroup><col /></colgroup><thead><tr>{head}</tr></thead>'
                f'{pager}<tbody>{body}</tbody></table><input id="{mid}_ClientState" name="{mid}_ClientState" type="hidden" /></div>')

    @staticmethod
    def _row(module, mid, n, a):
        e = html.escape
        img = f'/Portal/Modules/Manodo.SCADA.AlarmHandler/images'
        ctl = f'{mid}_ctl00_ctl{2 * n + 4:02d}'
        prio = PRIORITY[a['priority']]
        cells = []
        if module == ALARMS:
            icon, title, code, acked = STATUS[a['state']]
            cells.append(f'<td style="width:50px;"> <img id="{ctl}_imgStatus" title="{e(title)}" src="{img}/status/{icon}" /> </td>')
        cells.append(f'<td style="width:50px;"> <img id="{ctl}_imgPriority" title="{prio[1]}" src="{img}/priority/{prio[0]}" /> </td>')
        arrow = f' <img src="{img}/mini_arrow.gif" border="0" alt="" /> '
        cells.append(f'<td> <div id="{ctl}_pnlSys"> {arrow.join(e(s) for s in a["system"])} </div> </td>')
        cells.append(f'<td>{e(a["tag"])}</td><td> <div id="{ctl}_pnlText"> {e(a["text"])} </div> </td><td>{a["raised"]}</td>')
        path = e(' >> '.join(a['system']))
        if module == ALARMS:
            cells.append(f'<td style="width:50px;"> <img id="{ctl}_imgSendStatus" title="Förmedling lyckad (Klicka för mer information)" '
                         f'onclick="_Manodo.Scada.AlarmHandler.ShowSendStatusDialog({a["id"]});" src="{img}/sendstatus/formdlL.png" /> </td>')
            extra = [a['id'], code, acked, 'True', prio[2], path]
        else:
            cells.append(f'<td>{a["returned"]}</td>')
            extra = ['0', a['id'], prio[2], path, '&nbsp;', '5100', '7002', '0']
        cells += [f'<td style="display:none;">{x}</td>' for x in extra]
        return f'<tr class="{"rgAltRow" if n % 2 else "rgRow"}" id="{mid}_ctl00__{n}">{"".join(cells)}</tr>'

    def next_button(self, module):
        return f'{ROOT}__CTRL_MDL_{module}_9$grdAlarms$ctl00$ctl03$ctl01$ctl10'

    def buttons(self, module):
        m = f'{ROOT}__CTRL_MDL_{module}_9$'
        return [m + n for n in ('tb_btnAlarmInformation', 'tb_btnAckn', 'tb_btnResendAckn', 'tb_btnDeleteAlarm', 'tb_btnReload', 'tb_btnFilter')]

    def panel(self, module, page):
        active = f'<input type="hidden" name="{ACTIVE}" id="{ACTIVE.replace("$", "_")}" value="{module}" />'
        if module not in (ALARMS, HISTORY):
            return (f'{active}<span id="{PANEL_ID.replace("GRP_2", "MODULE_18")}"><div class="flowchart"><p>ett flödesschema'
                    f'<input name="{ROOT}__CTRL_MDL_18_9$chkMonday" type="checkbox" /><input type="radio" name="grpDigital" value="on" />'
                    f'<input id="fc_ClientState" name="{ROOT}__CTRL_MDL_18_9_menu_ClientState" type="hidden" />'
                    f'<textarea name="{ROOT}__CTRL_MDL_18_9$txtNote" rows="2"></textarea></div></span>')
        tools = ''.join(f'<input type="submit" name="{b}" value="" class="tb" />' for b in self.buttons(module))
        return f'{active}<span id="{PANEL_ID.replace("GRP_2", f"MODULE_{module}")}"><div class="toolbar">{tools}</div>{self._grid(module, page)}</span>'

    def in_page(self, session):
        """What the main page carries besides the tree: the form's state, the modules, the group panel."""
        module, page = self.state(session)
        names = html.escape('{' + ','.join(f"'{n}':{i}" for n, i in self.names.items()) + '}', quote=True).replace('&#x27;', '&#39;')
        modules = ','.join(f"{i}:{{Id:{i},Module_Module_Id:{i - 1},App_Application_Id:1,PortalModuleGroup_Id:{GROUP},Module_Role_Id:700,"
                           f"Module_Guid:'00000000-0000-0000-0000-0000000000{i}',CssClassName:''}}" for i in self.names.values())
        return (
            '<input type="hidden" name="__EVENTTARGET" id="__EVENTTARGET" value="" />'
            '<input type="hidden" name="__EVENTARGUMENT" id="__EVENTARGUMENT" value="" />'
            f'<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="{self.viewstate(module, page)}" />'
            '<input type="hidden" name="__SCRIPTMGR" id="__SCRIPTMGR" /><input type="hidden" name="__HFD_PORTALPOSTBACKARGS" id="__HFD_PORTALPOSTBACKARGS" />'
            '<script type="text/javascript">Sys.WebForms.PageRequestManager._initialize(\'__SCRIPTMGR\', \'form1\', '
            f"['t__UDP_PORTAL','','t__UDP_PORTALSTATE','','t{PANEL}',''], [], [], 120, '');</script>"
            f"<script type=\"text/javascript\">var apps = {{1:{{Id:1,PortalModuleGroups:{{{GROUP}:{{Id:{GROUP},ActivePortalModule_Id:{module},"
            f"App_Application_Id:1,CssClassName:'PortalModuleGroup',PortalModules:{{{modules}}}}}}}}}}};</script>"
            f'<div id="x_nav"><input type="hidden" name="{MODULE_MAP}" id="x_hdfModuleNamePortalModuleIdMap" value="{names}" />'
            '<input type="text" name="x$tbNodeSearch" /><input type="submit" name="x$BtnSearchFirst" value="&lt;&lt;" />'
            '<input type="submit" name="x$btnLogout" value="Logga ut" /></div>'
            f'<div id="__UDP_PORTALSTATE"><input type="hidden" name="__HFD_PORTALSTATE" value="{module}" /></div>'
            f'<span class="PortalModuleGroup" id="{PANEL_ID}">{self.panel(module, page)}</span>')

    # -- a partial postback ---------------------------------------------------------
    def postback(self, session, form, headers, base):
        """The answer to a post of the main page's form, as the body of the answer."""
        self.posts.append(form)
        module, page = self.state(session)
        mode = self.spoil.pop(0) if self.spoil else None
        if mode == 'login':
            return self.to_login(base)
        if mode == 'garbage':
            return '<html><body>Underhåll pågår</body></html>'
        if mode == 'error':
            return delta([('error', '500', 'System.Web.HttpException (0x80004005): Det gick inte.\r\n   at System.Web.UI.Page.Something()')])
        if form.get('__ASYNCPOST') != 'true' or 'Delta=true' not in (headers.get('X-MicrosoftAjax') or ''):
            return '<html><body>hela sidan</body></html>'
        pressed = [n for n in form if n.startswith('x$Btn') or n == 'x$btnLogout' or n in self.buttons(module)
                   or re.search(r'\$ctl01\$ctl(02|03|11)$', n) or 'chkMonday' in n or n == 'grpDigital']
        self.pressed += pressed
        seen = re.fullmatch(r'/wEPstub:(\d+):(\d+)==', form.get('__VIEWSTATE') or '')
        if not seen or form.get(ACTIVE) != seen.group(1) or MODULE_MAP not in form or '__HFD_PORTALSTATE' not in form:
            return delta([('error', '500', 'System.Web.HttpException (0x80004005): Failed to load viewstate.  The control tree into which '
                                           'viewstate is being loaded must match the control tree that was used to save viewstate.')])
        module, page = int(seen.group(1)), int(seen.group(2))
        panel, _, source = (form.get('__SCRIPTMGR') or '').partition('|')
        args = dict(p.split('=', 1) for p in (form.get('__HFD_PORTALPOSTBACKARGS') or '').split(',') if '=' in p)
        if args and source == PANEL_ID and form.get('__EVENTTARGET') == PANEL_ID:
            module, page = int(args.get('PortalModule_Id', 0)), 1
            if args.get('PortalModuleGroup_Id') != str(GROUP) or module not in self.names.values():
                return delta([('error', '500', 'System.NullReferenceException: Object reference not set to an instance of an object.')])
            self.switches += 1
        elif form.get(self.next_button(module)) is not None and source == self.next_button(module):
            page = page + 1 if self.endless else min(page + 1, self._pages(module))
            self.turns += 1
        session.update(module=module, page=1)
        parts = [('#', '', ''), ('updatePanel', '__UDP_PORTALSTATE', f'<input type="hidden" name="__HFD_PORTALSTATE" value="{module}" />')]
        if panel == PANEL and mode != 'no_panel':
            parts.append(('updatePanel', PANEL_ID, self.panel(module, page)))
        parts += [('hiddenField', '__EVENTTARGET', ''), ('hiddenField', '__EVENTARGUMENT', ''),
                  ('hiddenField', '__VIEWSTATE', self.viewstate(module, page)),
                  ('asyncPostBackControlIDs', '', ''), ('pageTitle', '', 'Portal | Larm'),
                  ('scriptBlock', 'ScriptContentNoTags', 'var a = b || c; var t = "12|x|y|";'),
                  ('scriptStartupBlock', 'ScriptContentNoTags', 'Sys.Application.add_init(function() { $create(Telerik.Web.UI.RadGrid, {}); });')]
        return delta(parts)

    @staticmethod
    def to_login(base):
        return delta([('pageRedirect', '', base + 'Login/Login.aspx?ReturnUrl=%2fPortal%2fDefault.aspx')])
