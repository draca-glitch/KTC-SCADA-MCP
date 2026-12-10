# KTC-SCADA-MCP

An MCP server and a small Python client for KTC Online (`online.ktc.se`), the web portal of KTC's building
automation (Manodo Server). An AI agent, or a shell script, reads what the portal shows for a heating or ventilation
plant: temperatures, pumps, valves, alarms. Where the owner of the installation switches it on, it can also change a
setting and acknowledge an alarm, the way a logged-in user does.

Unofficial. Not affiliated with KTC or Manodo. The portal has no documented API; this was built from what its own pages
send (`docs/protocol.md`). Standard library only, no browser, Python 3.9 or newer.

## Tools

| Tool | What it answers |
|---|---|
| `ktc_whoami` | Who the server is logged in as, the write level of the login, portal version, whether writes are on |
| `ktc_systems` | The navigation tree of this login: customer, buildings, systems, with path and ids |
| `ktc_summary` | One system as text: what is in alarm or without a value first, then one line per reading |
| `ktc_values` | Every signal of one system: component, signal, value, unit where known, time, alarm codes |
| `ktc_alarm_counts` | The alarm counters of the portal's footer |
| `ktc_alarms` | The counters plus the points in alarm right now, per system and component |
| `ktc_alarm_list` | The portal's alarm list: status, priority, system, tag, text, when raised. `history=true`: alarms that are over, with when each returned |
| `ktc_graphs` | The saved trend graphs of a system (names and ids) |
| `ktc_documents` | The documents attached to a system (names and ids) |
| `ktc_component` | The blocks behind each symbol (regulator, curve, alarm limits, outputs, pump control) and the alarm acknowledgements on offer |
| `ktc_block` | One block dialog: every variable with its value, and what can be set |
| `ktc_set_value` | Change one variable of a block. Preview first, then a confirm token |
| `ktc_acknowledge_alarm` | Acknowledge an alarm of a component. Preview first, then a confirm token |
| `ktc_write_log` | The log of changes, and the writes the plant has not shown yet |

Every customer has its own tree. A system is named by its name (`värmecentral`, case and å/ä/ö do not matter, a unique
part is enough), by the end of its path when several buildings have a system of the same name (`Hus B / Värmecentral`),
or by its id.

## Install

```sh
git clone https://github.com/draca-glitch/KTC-SCADA-MCP.git
cd KTC-SCADA-MCP
pip install .            # gives the commands ktc and ktc-mcp
```

Without installing, `python3 -m ktc_scada` is the command line and `python3 -m ktc_scada.server` the MCP server.

## Settings

Two files in `~/.config/ktc-scada/`, see `settings.env.example` and `secrets.env.example`:

```sh
mkdir -p ~/.config/ktc-scada
cp settings.env.example ~/.config/ktc-scada/settings.env
cp secrets.env.example ~/.config/ktc-scada/secrets.env
chmod 600 ~/.config/ktc-scada/secrets.env
```

`secrets.env` holds the three fields of the portal's login page and is refused unless it is mode 600. A password in
`settings.env` is refused. `KTC_SETTINGS` and `KTC_SECRETS` name other files; one private file with everything in it
works too. `KTC_*` variables in the environment win over both files, except `KTC_WRITES`.

| Key | Default | Meaning |
|---|---|---|
| `KTC_URL` | | The login page, e.g. `https://online.ktc.se/Portal/Login/Login.aspx?kund=ktc` |
| `KTC_CUSTOMER`, `KTC_USER`, `KTC_PASSWORD` | | The login |
| `KTC_TZ` | `Europe/Stockholm` | Time zone of the plant (the portal shows clock times only) |
| `KTC_WAIT` | `60` | Seconds to wait at most for the values of a picture or of a dialog; a reading returns as soon as they are in |
| `KTC_SETTLE` | `15` | A picture whose values stop coming is taken as complete once no new value has come for this many seconds (never beyond `KTC_WAIT`); a dialog's value is waited for the whole `KTC_WAIT` |
| `KTC_POLL` | `3` | Seconds between two polls while waiting |
| `KTC_CACHE` | `45` | Seconds a reading is reused by the MCP server |
| `KTC_SESSION_IDLE` | `300` | Seconds the MCP server keeps its login when idle; `0` logs in and out per call |
| `KTC_TIMEOUT` | `40` | Seconds before a read is given up. A write waits at least 120, since the portal asks the plant first |
| `KTC_WRITES` | off | `1` allows setting values and acknowledging alarms. Read from the settings or secrets file, never from the environment |
| `KTC_VERIFY` | `30` | Seconds a write waits to see the new value come back |
| `KTC_AUDIT` | `~/.local/state/ktc-scada/writes.jsonl` | The log of writes |
| `KTC_ALLOW_HTTP` | off | `1` accepts a portal address in plain http on another host |

## Register with an MCP client

```sh
claude mcp add ktc-scada -- ktc-mcp
```

or in a client's JSON configuration:

```json
{"mcpServers": {"ktc-scada": {"command": "ktc-mcp"}}}
```

## Changing the plant

Off by default. With `KTC_WRITES=1` in the settings file the two write tools work like this:

1. The first call sends nothing. It answers with a preview (component, variable, current value, what would be sent)
   and a `confirm_token`.
2. The agent shows the preview to the person and waits for a yes.
3. The second call repeats the same arguments with the token. The token is good for that one change, once, for five
   minutes, and a newer preview of the same variable replaces it.

Before anything is sent the client checks that the value fits the kind of the variable: a plain number such as `55`
or `55,5` with no more decimals than the portal allows, one of the choices, a switch, a text. A number given as text
is refused when it has an exponent or a space (`"1e3"`, `"5 5"`) or when it could be a thousands separator (`"1,000"`,
`"1.500"`: give `1000` or `1,5`). A JSON number is taken as the number it is: `1e3` in JSON arrives as 1000 and is
sent as `1000`. A switch takes `true` or `false`, or the words the field itself shows; a word that the field uses for
both states is refused. It cannot check whether the value is sensible for the plant: the portal states no limits, so
a setpoint of 90 °C passes.

The portal has to show a current value first: a number, one of the field's choices, a switch state or a text that is
not a placeholder such as `---`. Without one nothing is written blind. The preview records what the variable belongs
to: the caption the picture shows at the symbol, the name the portal gives the dialog's component, the system, the
block and its label, the variable and the controller tag behind it. At the send all of it is read again, and the write
is refused with "the picture changed since the preview" when any of it differs, or when the value is no longer the one
the preview showed. An acknowledgement is bound the same way to the caption and to the label and ids of each alarm.
The result and the log line of the send name what was read again (`checked`). In the library a plan from `prepare()` or
`prepare_acknowledge()` is good for one `write()` or `acknowledge()`.

A change is written to the log of writes before it is sent, and nothing is sent when that line cannot be written
whole to a plain file and flushed to the disk. A log under `/proc`, `/sys` or `/dev` is refused.
The portal's answer is logged after it: `accepted`, `refused`, or `unknown` when the answer did not arrive. The call
that changes the plant goes out once. When its answer is lost the tool says that the change may or may not have been
made and does not try again. Once the portal has accepted a change, the answer is that outcome: a failure after it
(closing the dialog, a later read) is added as a note, and a log that could not be written afterwards is said too.

After a write the client watches for the new value for `KTC_VERIFY` seconds. A controller can take minutes to report
it, so `verified: false` means "not seen yet". The variable is then marked with `pending_write` in `ktc_block` until a
later read sees the value (which is logged too), a newer write to the same variable takes its place, or 24 hours have
passed. A new preview for that variable carries a warning
while a write is still on its way. A read-back that shows neither the old value nor the new one is reported as
`plant_shows` with a warning, since that can be a mis-scaled write. A preview of an acknowledgement warns when this
program acknowledged the same alarm in the last 24 hours, since the portal offers the acknowledgement whether or not
the alarm is already acknowledged.

What these guards are: protection against mistakes, such as a slip of the agent, a stale preview or a write sent
twice. What they are not: a barrier against someone who can run code as this user. The token goes back to the same
program that asked for it, so the person's yes is enforced by the MCP client's own permission prompt. Both tools are
marked as changing in the tool list (MCP annotations) so that a client asks before each call. Leave `ktc_set_value` and
`ktc_acknowledge_alarm` out of any allow-list. The write level the login has in the portal is the
limit that holds whatever runs here.

Acknowledging has been used on a real plant: the portal answered after 14 and 21 seconds, and the alarm list showed the
result at once. Setting a value has not: that call was taken from the portal's own scripts and is tested against a stub
of the portal. Make the first real change a harmless one and watch it in the portal.

## Command line

```sh
ktc systems
ktc summary värmecentral
ktc values värmecentral --component GT1
ktc alarms                                          # the alarm counters
ktc alarm-list                                      # the alarm list: status, tag, text, time
ktc alarm-list --history --limit 20                 # alarms that are over
ktc components värmecentral VV1-GT1
ktc block värmecentral VV1-GT1 RC
ktc set värmecentral VV1-GT1 RC Setting 55          # shows what would be sent
ktc set värmecentral VV1-GT1 RC Setting 55 --send   # shows it, asks on the terminal, sends on "yes"
ktc ack värmecentral VV1-GT1 --send
ktc pending                                         # writes the plant has not shown yet
```

`--send` asks on the terminal and refuses when standard input is not one.

## Good to know

- The portal is a server shared by many customers. One question is one load, poll, unload of a picture; nothing polls
  in the background.
- A login takes several seconds, a picture 5 to 15 more. Controllers behind a slow link take longer: when a result says
  signals had no value yet, ask again with a longer `wait`.
- The portal's status table has signal names but no units, its picture has units but no signal names. Units are paired
  by value and left out when the pairing is not certain.
- Alarm status codes are passed on as numbers. Their meaning is not documented.
- The alarm list is read ten rows a page. Rows can move while the pages are read, so the first page is read again at
  the end and a list that changed is read once more. `complete: true` means the whole list was read and did not change
  meanwhile; otherwise `complete: false` and `reason` says why. A row that leaves beyond the first page is noticed only
  where the pager states the number of rows.
- The MCP server refuses argument names a tool does not take and values of the wrong kind, and runs nothing for a
  `tools/call` without an id. Passwords, cookies and the session id are taken out of every error text.
- The portal offers an acknowledgement for a component only once the picture has received its values, so listing
  components waits for that.
- Logging in from here does not log out a browser session of the same user.
- `InitSingleWrite`, despite its name, only fills the portal's write dialog. This client uses it to read the current
  value, the unit and the choices of a variable.

## Not built

Trend history (only the list of saved graphs), document download, schedules (tidkanaler), date/time and weekday values,
several values in one write, notes on a picture, alarm messaging. Of the alarm list: its filter, who acknowledged an
alarm, and acknowledging from the list (an alarm is acknowledged on its component).

## Tests

```sh
python3 -m unittest discover -s tests
```

They run against `tests/stub_portal.py`, an in-process imitation of the portal. No network, no login.

## License

MIT, see `LICENSE`.
