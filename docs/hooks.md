# Hooks

## Notices

A notify command delivers messages to people: booking decisions, warnings before a
kill, requests that wait for an admin. It is one executable, run without arguments
once per notice, with one JSON object on stdin:

    {"to": "alice", "subject": "...", "text": "...", "host": "box1"}

`to` is a local login, or `admins`. Exit status 0 means delivered. Anything else is
logged with the first 200 characters of its stderr. It has 120 s.

It is set in three places, and runs as root in each:

| Program | Setting | Sends |
|---|---|---|
| `dibs-outbox` | `--notify-command` in `outbox.env` | bookings and maintenance, to people and admins |
| `dibs-watchdog` | `--notify-command` in `watchdog.env` | memory warnings, at most one per person every 30 min |
| `dibs-maint` | `DIBS_MAINT_NOTIFY` in `maint.conf` | processes that survived a logout, to admins |

`examples/notify-mail` sends everything through the local sendmail. The watchdog also
writes to the person's open terminals, with or without a notify command.

## Approvals

Anything that can write a file can approve a booking: a chat bot, a mail filter, a
script. The dashboard reads JSON files from its inbox, `/var/spool/dibs/inbox`, every
30 s. A file must belong to the user `inbox_uid`, root by default. It runs as the
person it names, who must be an admin:

    {"user": "carol", "action": "approve", "id": 123, "reason": ""}

| `action` | Fields | Does |
|---|---|---|
| `approve` | `id`, `reason` | approves booking `id` |
| `protect` | `id`, `reason` | approves it with the protection its requester asked for |
| `deny` | `id`, `reason` | denies it, the reason must not be empty |
| `maint` | `from`, `for`, `reason`, `cancel_overlapping` | schedules a maintenance window |
| `maint_cancel`, `maint_end` | `id`, `reason` | cancels a scheduled window, ends an active one |

Every field is required. Write the file under a name that starts with a dot and
rename it into place, so it is never read half written. The answer goes to the admins
as a notice. Whoever writes these files decides who approved, so check the sender
first.

`contrib/google-chat` is a complete example. With `"chat_commands": true` the
notices tell admins to reply instead of naming the CLI.

## Status push

Each entry of `push` in `dashboard.json` gets the state of the cards as an HTTP POST
every `push_s` seconds:

    "push": [{"url": "https://status.example.org/box1", "token_file": "/etc/dibs/push-token"}]

The body is JSON with the memory in use, the current and coming claims and bookings,
and disk usage. The content of `token_file` is sent as a bearer token.
