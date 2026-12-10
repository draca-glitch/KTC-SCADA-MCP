# Changelog

## 0.3.0 (2026-12-10)

- **A change is bound to what was previewed**: the preview records the caption of the symbol, the name the portal gives
  the dialog's component, the system, the block and its label, the variable and the controller tag. The send reads all
  of it again and refuses with "the picture changed since the preview" when any of it differs, so a picture that was
  rebuilt between preview and yes cannot redirect a write to another component. Acknowledgements are bound the same
  way to the caption and to the label and ids of each alarm. Result and log name what was read again (`checked`).
- **A current value has to be a value**: a number has to read as one, a choice has to be one of the field's options,
  a switch one of its states, a text not a placeholder. Blank, `?`, `NaN`, `---` and the like now mean "no current
  value", and nothing is written blind.
- **One plan, one change**: in the library a plan from `prepare()` or `prepare_acknowledge()` is good for one
  `write()` or `acknowledge()`, in any thread.
- **After an accepted change the outcome is the answer**: a broken answer later on (a cut body, a nesting that is too
  deep, a closed connection) is a `KTCError`, and when it comes after the portal accepted the change it is added to the
  result as a note instead of hiding the outcome. An answer without an error field leaves the outcome open (`unknown`)
  instead of counting as accepted.
- **Read-back**: an answer about another variable is not taken as proof, and a value that is neither the old nor the new
  one is reported (`plant_shows`, with a warning about a possibly mis-scaled write).
- **Alarm list**: the first page is read again at the end; a list that moved while it was read is read once more, rows
  are never listed twice, and a pager that hides later page numbers behind `...` is followed (with a bound).
  `complete: true` only for a list read to its end without changing, otherwise `complete: false` with a `reason`.
- **Second acknowledgement**: a preview warns when this program acknowledged the same alarm in the last 24 hours,
  accepted or with an unknown outcome.
- **MCP server**: a `tools/call` without an id runs nothing; unknown argument names and values of the wrong kind are
  errors (schemas say `additionalProperties: false`); `confirm_token` has to be a text; the `KTC_WRITES` switch is
  read from the file at every preview and send.
- **Secrets**: the password, the session cookie and the session id are taken out of every error text, also when
  quoted, escaped, hex or base64; the configuration's repr hides the password.
- **Log of writes**: the line before a send is flushed to the disk (and the folder entry of a new file); a log under
  `/proc`, `/sys` or `/dev` is refused; a log that fails after a send is said in the result, also for an unknown outcome.
- **Numbers**: text with a possible thousands separator (`"1,000"`) is refused; a JSON number such as `1e3` or `55.0`
  is taken as the number it is. A switch whose words could mean both states is refused instead of guessed.
- **Waiting**: `KTC_SETTLE` (default 15 s): a picture whose remaining signals stay without a value returns once no new
  value has come for that long, never beyond `KTC_WAIT`. A dialog still waits up to `KTC_WAIT` for its current value.
- **Correction to 0.2.1**: it said an ordinary reading is not slowed down by the longer wait. That held only for a
  picture where every signal reports. A picture where more than a fifth of the signals never get a value waited the
  whole `KTC_WAIT` (now 60 s), and a picture whose values trickle in could stop early, with values missing, when two
  polls in a row brought nothing new. Now: a picture where every signal reports returns as soon as they are in; one
  with a few dead sensors returns `KTC_SETTLE` seconds after its last new value, which is slower than before for a
  picture that has only a few (about 15 s more) and much faster for one that has many.
- Texts brought in line with the code: the default wait in the tool descriptions (60), the note of `ktc_alarms` (the
  alarm list is `ktc_alarm_list`), and what `complete` means.

## 0.2.1 (2026-12-10)

- **`KTC_WAIT` is 60 seconds by default** (was 20). On a real plant 20 seconds was too short for the dialogs of some
  signals, which ask the controller before they show a value, so a setting or an acknowledgement stopped with "no current
  value". An ordinary reading is not slowed down: it returns as soon as the values are in.

## 0.2.0 (2026-12-09)

- **Alarm list**: `ktc_alarm_list` (command line `ktc alarm-list`) reads the portal's alarm list with status, priority,
  system, tag, text and time, and with `history` the alarm history with when each alarm returned. The portal has no
  service for these, so they are read from the grids of its main page, ten rows a page, by the partial postbacks a
  browser makes. Reading sends none of the page's buttons.
- **Acknowledging is proven**: two alarms were acknowledged on a real plant through `ktc_acknowledge_alarm`. The portal
  answered after 14 and 21 seconds, because it asks the controller first. A write therefore waits up to 120 seconds for
  its answer, whatever `KTC_TIMEOUT` says; reads keep `KTC_TIMEOUT`.
- **The test plant is invented**: the tests of 0.1.0 ran on one real picture with the site name replaced. They now run
  on a made-up plant, built in `tests/plant.py`, and no capture of a real installation is left in the tests.
- **Not proven yet**: setting a value. No `WriteSingleValue` has been sent to a real plant.

## 0.1.0 (2026-12-09)

First version.

- **Reading**: `ktc_whoami`, `ktc_systems`, `ktc_summary`, `ktc_values`, `ktc_alarm_counts`, `ktc_alarms`, `ktc_graphs`,
  `ktc_documents`. One load, poll, unload cycle per question; a reading is reused for 45 s.
- **Any customer's tree**: the navigation tree is read from the start page at login, with every level. A system is named by
  its name, by the end of its path when several share a name, or by id. A node whose picture has no live values answers at once.
- **Settings**: `ktc_component` lists the blocks behind each symbol of a picture (regulator, heating curve, alarm limits,
  outputs with manual override, pump control), `ktc_block` reads one block dialog with what can be set.
- **Changing the plant**: `ktc_set_value` (number, choice, switch, text) and `ktc_acknowledge_alarm`. Off unless
  `KTC_WRITES=1` stands in the settings or secrets file (the environment does not count). Both answer with a preview and a one-time
  `confirm_token` first; the token is bound to the exact value, and a newer preview replaces it. A write is refused when
  the value changed since the preview or when the portal has no current value. Numbers must be plain (`55`, `55,5`).
- **The log of writes** (`~/.local/state/ktc-scada/writes.jsonl`, `ktc_write_log`): a line before every send, without
  which nothing is sent, then the outcome: accepted, refused, or unknown when the portal's answer did not arrive. A
  change goes out once; a lost answer is reported as "may or may not have been made" and is not retried.
- **Slow plants**: after a write the new value is watched for `KTC_VERIFY` seconds. A plant can take minutes, so "not
  seen yet" is reported as such. The variable stays marked (`pending_write`, `ktc pending`) until a later read sees the
  value, and that is logged.
- **Tool annotations**: the two tools that change the plant are marked as such in the tool list, the others as read-only.
- **Differs from the first plan**, which was a read-only version: writes were added at the owner's request, and
  `InitSingleWrite` (a read, despite its name) is on the list of calls. The command line asks on a terminal before it
  sends and has no flag that skips the question.
- **Not built**: the alarm list with texts and times, alarm history, trend history, document download, schedules,
  date/time and weekday values, several values in one write, notes.
- **Not proven yet**: no write and no acknowledgement has been sent to a real plant. The two calls were taken from the
  portal's own scripts and are tested against a stub of the portal.
