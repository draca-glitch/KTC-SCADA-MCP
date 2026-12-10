# How the portal talks

Notes from reading the pages and scripts of KTC Online (Manodo Server v3.05, build of June 2015) in December 2026.
Nothing here is documented by the vendor; it is what the browser does.

## Transport

ASP.NET WebForms with ASMX script services. A service method is `POST <service>.asmx/<Method>` with a JSON object of
named arguments and `Content-Type: application/json; charset=utf-8`; the answer is `{"d": ...}`. `GET <service>.asmx/js`
returns the JavaScript proxy with every method and its argument names. An error is HTTP 500 with `{"Message": ...}`.
A call without a session answers with a redirect to the login page (HTML, not JSON).

All paths are relative to `.../Portal/`.

| Key | Service |
|---|---|
| login | `Login/ScriptService/LoginService.asmx` |
| flow | `ScriptServices/Manodo.SCADA.FlowChartWebModule/FlowchartWebService.asmx` |
| portal | `ScriptServices/Manodo.Server.Portal.ScriptService/PortalScriptService.asmx` |

## Login

1. `GET Login/Login.aspx?kund=...`: session cookie and the hidden form fields (`__VIEWSTATE` and friends).
2. `Login {customerName, login, password}` on the login service: `{Success, ChangePassword, Message}`.
3. `POST` the form with the hidden fields, `__EVENTTARGET=btnLogin`, `txtCustomer`, `txtLogin`, `txtPassword`. The
   redirect ends on `Default.aspx`, the start page. Cookies: `ASP.NET_SessionId`, `ManodoPortal`, `.ASPXAUTH`.

Two logins of the same user live side by side.

The start page carries what the rest needs:

- `MANODO_OPC_DYNAMICS_GUID = '...'`: the id of this session with the live-data service. `-99` means that service did
  not answer.
- The navigation tree: `"nodeData":[...]` inside the `$create(Telerik.Web.UI.RadTreeView, ...)` call (value = nav-tree
  id, `attributes.ExtId` = system id, `category`, nested `items`). Names are not in that JSON; they are the
  `<span class="rtIn">` elements of the tree's markup, in the same depth-first order.
- Identity and `WriteLevel` in the `new Manodo.Server.Portal.Core.PortalController(...)` call (JavaScript literals).

`AbandonSession` (portal service) ends the session's state; the real logout is a postback and is not used here.
`RefreshSession` answers `SessionTimeout` in minutes (60).

## Reading a picture

1. `LoadFlowChart {GUID, systemIdStr: "NAV_TREE_ID:<nav id>", itemId: -1}` gives
   `{Contents, SystemId, ItemId, IsDynamic, ErrorString, InvalidGUID}`. `Contents` is the picture, once as VML and once
   as SVG, each with its script. `IsDynamic: false` is a picture without live values.
2. `GetOPCDynamics {GUID, systemId, itemId}` gives `setCmds: [{ElementId, AttributeName, AttributeValue, BlockVarIds}]`:
   what the picture should show now, as text with unit (`44,8 °C`). Some polls carry everything, some only what changed.
3. `GetStatusDetails {guid}` gives an HTML fragment: a table of the data source, then per component its signals with
   value, time and block variable (`AV Ingång.Value`). The icon tells fresh (`WEB_OPC_INFO_MINI_2`) from waiting
   (`WEB_OPC_INFO_MINI_3`).
4. `UnloadFlowChart {GUID, systemId, itemId}`.

Values arrive some seconds after the load, controller by controller. A signal of a dead sensor never gets one.

Other reads: `CheckForUpdates` (alarm counters), `GetCoreVersion`, `GetUserCustomers`, `GetSystemGraphMenuData
{systemId}` and `GetSystemFilesMenuData {systemId}` (`;KIND,name:id,name:id`), `GetNote {systemId}`.

## Components, blocks, dialogs

Every symbol of a picture registers `g_FlowChartContainer.initContextMenu("<shape id>")`. Its menu:

`GetSymbolContextMenuData {GUID, systemId, itemId, symbolShapeId}` gives `MenuData`, sections separated by `;`:

```
---;SUB_CHART,Givarfelslarm:BLOCK$AV Givarfel,Regulator:BLOCK$RC,;SCRIPT,...;ASSIGNED_SCRIPT,,---;ALARM_ACK,Regleravvikelse  Kvittera:ALARMACK$<component id>$<variable id>
```

`SUB_CHART` lists the blocks of the component as `label:BLOCK$<block name>`. `ALARM_ACK` is present only while there is
something to acknowledge, and only once the picture has received its values: a menu read right after `LoadFlowChart`
never has it.

A block has a dialog ("sub-chart"):

`LoadSubChart {GUID, systemId, flowChartId: <item id>, symbolShapeId, blockName, unloadSymbolShapeId: -1, unloadBlockName: ""}`
gives `{Contents, SymbolShapeId, BlockName, ComponentName, IsDynamic}`; `Contents` empty with `FriendlyMessage: "No sub
chart"` when the block has none. While the dialog is open, `GetOPCDynamics` also carries the dialog's elements and
`GetStatusDetails` gains one component named like the menu label, with the block's variables (`RC.Setting`,
`RC.PBand1`). `UnloadSubChart {GUID, systemId, flowChartId, symbolShapeId, blockName}` closes it.

A field the user may write has this in the dialog's script (the title is often missing):

```
function showSingleWriteNNN(e) { var blockvarIds = new Array(); blockvarIds.push("501");
  g_OPCDynWebClient.showSingleWrite("7100:25", blockvarIds, "3", "Höglarm"); }
```

The third argument is the kind: `0` list, `1` and `3` number, `2` text, `4` boolean, `5` date and time, `7` weekdays.

## Writing

`InitSingleWrite {GUID, systemId, blockName, symbolShapeId, blockVarId}` is what the portal's write dialog calls when it
opens. It changes nothing:

```
{InternalTag: "RC.Setting", CurrentValue: "56", DisplayValue: "56,0 °C", NoOfDecimals: 1, EnumList: null,
 TextBoolUserDefRes: null, BaseUnitIsOK: true, FormatString: "", ErrorString: ""}
```

A list has `CurrentValue: "B-Larm{{{2"` and `EnumList: ["0:Ingen", "1:C-Larm", ...]`; a boolean has `CurrentValue:
"True"` and `TextBoolUserDefRes: ["Blockerad", "Aktiverad"]` (false text first). Right after the dialog opened
`CurrentValue` is still empty.

`WriteSingleValue {GUID, systemId, blockName, symbolShapeId, blockVarId, newValue}` writes. `newValue` is a string: a
number with a decimal point (`55.5`), the key of a list entry (`3`), `True` or `False`, or the text. The answer is
`{ErrorString, DisplayValue, InternalTag}`; an empty `ErrorString` means the portal took it. This client counts a
change as accepted only on an `ErrorString` that is an empty text: an answer without one (missing or `null`) leaves the
outcome unknown.

`WriteAlarmAck {GUID, componentId, intVarId}` with the two numbers of the `ALARMACK$` menu entry acknowledges; the
answer is `{ErrorString}`.

Both write calls were taken from the portal's scripts. `WriteAlarmAck` has been sent to a real plant from this client
and did what it says. `WriteSingleValue` has not, so three things are assumptions until a first real write: that a
decimal point is the right form for a number, that `DisplayValue` in the answer is the new value, and how long a
controller takes to report a value back.

The status table shows the raw controller tag behind a variable, and the two do not always agree: a dialog's "alarm
function" switch can sit on the same tag as its priority list. The dialog's own value (`InitSingleWrite`) is the one to
trust for what a user sees and sets.

## Left alone

`WriteMultipleValues`, `UpdateNote`, `EditScheduleGroup`, `RegisterWebClient`, `SwitchCustomer`, `ChangePassword`,
`AddLog`, everything of the schedule and alarm-messaging services, and the trend service's methods that save, delete or
activate. Of the alarm list: the buttons of its toolbar (acknowledge, send again, delete, filter).

## The alarm list and the alarm history

The portal has no script service that gives the alarms. Its main page, `Default.aspx`, is one WebForms form, and the
alarm list and the alarm history are two of its modules, each a grid.

Which modules a login has stands in the hidden field whose name ends in `hdfModuleNamePortalModuleIdMap`:
`Manodo.SCADA.AlarmHandler` is the alarm list, `Manodo.Scada.AlarmHistory` the history. The page's script names the
group each module belongs to (`PortalModuleGroup_Id`), the group's panel is the entry ending in `__UDP_GRP_<group>` of
the script manager's list, and the hidden field ending in `__HDF_ACTIVEMODULEID_GRP_<group>` says which module the
group shows. A new login starts in the picture module. Opening another module does not disturb the script services:
pictures are read as before.

A module is opened by posting the whole form back as a partial update: every hidden and text field of the page, the
script manager's field as `<panel>|<panel id>`, `__EVENTTARGET` the panel's id, `__HFD_PORTALPOSTBACKARGS` as
`PortalModuleGroup_Id=<group>,PortalModule_Id=<module>`, `__ASYNCPOST=true` and the header `X-MicrosoftAjax: Delta=true`.
No button of the page may go along: a button is pressed by sending its name.

The answer is a row of parts, each `length|kind|id|content|`. An `updatePanel` part is the new markup of the element
with that id, a `hiddenField` part the new value of a hidden field (the view state among them), an `error` part what
went wrong, a `pageRedirect` part the way to the login page when the session is gone. The form has to follow: the
fields inside a replaced element are replaced by the fields of its new markup. If the view state and the field naming
the open module disagree, the next post fails with "Failed to load viewstate".

The grid: a data row is a `tr` of class `rgRow` or `rgAltRow`. The status, the priority and the forwarding are images
whose `title` carries the text, with ids ending in `imgStatus`, `imgPriority`, `imgSendStatus`; the system is the `div`
ending in `pnlSys`, the alarm text the one ending in `pnlText`; tag and times are plain cells. Cells with
`display:none` carry ids and flags, the first `True`/`False` of the alarm list being "acknowledged". The history has no
status and adds the time the alarm returned. The grid shows ten rows; the pager's next button (class `rgPageNext`) is
pressed by posting the form with the button's name, and the page numbers (`rgNumPart`, the current one of class
`rgCurrentPage`) tell whether there is a later page; a pager that shows only some numbers ends them with `...`. A
pager may also state the number of rows (class `rgInfoPart`); whether this portal's does is not known. Pressing next
on the last page stays there. A plain `GET` of the
page in the same session shows the module last opened, on its first page.

Seen on a real plant: an alarm that is acknowledged while its cause is gone leaves the list and stands in the history;
one whose cause remains stays, as active and acknowledged. `WriteAlarmAck` answered only after 14 and 21 seconds.
