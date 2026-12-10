# Changelog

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
