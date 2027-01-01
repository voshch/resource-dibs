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

## Use of claimed cores

`dibs-ram` adds `cores` to the file `ram_state` of `dashboard.json`: one entry per running claim of cores with its
Slurm `job` and `idle_since`, null while the cores are used or nobody can tell. The
dashboard takes back what stays idle, see [policy.md](policy.md#cores-and-ram).

## RAM and CPU state

The Now tab shows RAM and CPU beside the cards when a daemon writes the file
`ram_state` of `dashboard.json`. Write it under another name in the same directory
and rename it into place, at least every 30 s. `GET /api/v1/state` carries its `ram`
and `cpu` blocks. A block with mode `off` is left out, and so are both once the file
is older than 30 s or a required field is missing. `cpu` is optional and shows only
beside `ram`.

    {"ts": 1791200000.0, "ram": {...}, "cpu": {...}}

Times are Unix seconds, `_mib` is MiB, `_milli` is thousandths of a CPU. CPUs are
threads, as Slurm counts them. Every field
is required unless marked optional.

`ram`:

| Field | Meaning |
|---|---|
| `mode` | `off`, `log` or `enforce`. The page calls `log` a trial |
| `total_mib` | RAM of the box |
| `cap_mib` | Most that all users together can hold now |
| `margin_mib` | Part of the cap kept free. The pool is `cap_mib - margin_mib` |
| `share_mib` | RAM each user keeps without a claim. A claim protects RAM and does not add to the share: a user may hold the larger of `share_mib` and their claims |
| `held_mib` | Sum of what users hold |
| `unused_mib` | Sum of what active claims have set aside and not filled |
| `free_mib` | Pool minus held and unused, at least 0 |
| `loans_mib` | Sum of the excess use of all users, `loan_mib` |
| `claimable_mib` | Pool minus held and unused, plus the excess use that can be stopped, at least 0 |
| `users` | Object of login to `held_mib`, `used_mib` (filled part of the claims, the smaller of held and claims), `claims_mib` (sum of claims that are not waiting), `loan_mib` (excess use: held minus files minus the larger of share and claims, at least 0) and optional `files_mib` (held by files in RAM) |
| `claims` | List of claims, see below |
| `stops` | Optional list of the work stopped in the last 24 h, newest first |

`cpu`:

| Field | Meaning |
|---|---|
| `mode` | As for `ram` |
| `total_milli`, `system_milli`, `used_milli` | CPUs of the box, busy outside of users, busy in total with the system |
| `pool_milli` | Optional. CPUs users can run on, the rest of `total_milli` is kept for the system. Without it, all of `total_milli` |
| `share_milli` | Optional. CPUs a user may use without a claim. With one it is the larger of the two, as for RAM |
| `users` | Object of login to `used_milli`, `claims_milli` for who claims CPUs, and with `share_milli` also `loan_milli` (excess use: used minus the larger of share and claims, at least 0) |
| `unused_milli` | Optional, with `claims`. What owners do not use of their claimed CPUs, summed |
| `claims` | Optional list of claims, see below |

Without `share_milli` the page shows how much CPU is used and by whom, with no limit and
no excess. Without `claims` the page takes the claimed CPUs in the table of claims from the queue.

An entry of `claims`. One job that claims several resources has the same `id` in each
block and in the watchdog's state, and the page shows it as one row:

| Field | Meaning |
|---|---|
| `id`, `user` | Slurm job id and login |
| `state` | `waiting`, `active`, `short` (active, but its RAM is not all there) or `trial` (mode `log`, without cores and RAM in Slurm) |
| `size_mib` or `size_milli` | Size, by block |
| `used_mib` | `ram` only: how much of it is filled |
| `gpu_mib` | GPU memory of the same claim, null without |
| `short_mib` | `ram` only: what is missing while `waiting` or `short`, else 0 |
| `start`, `end` | Start, or submission while waiting, and end |
| `wait_until` | `ram` only: when a waiting claim gives up, else null |

An entry of `stops`:

| Field | Meaning |
|---|---|
| `ts` | When |
| `user`, `program`, `size_mib` | Owner, name and size of what was stopped |
| `claim`, `claimant`, `claim_mib` | Id, owner and size of the claim that needed the RAM |
| `held_mib`, `loan_mib` | What the owner held before, and the excess part of it |
| `result` | `stopped`, `failed` (did not exit) or `planned` (mode `log`) |

On the page, claims and bookings are *reserved*, the rest of what people hold is
*unreserved*, and `free_mib` is *free*: what users can still take, without the margin.
For CPU, free is what users leave of `pool_milli`, less when `system_milli` is larger
than the part kept for the system. The page counts files as use, so its excess is
`held_mib` minus the larger of share and claims.

*Headroom* can be used but not claimed or booked: `margin_mib` of RAM, on a card what lies above the pool.
*System* is out of reach for users: `total_mib` minus `cap_mib` of RAM, `total_milli` minus `pool_milli` of CPU.

Admins get the blocks as written. Everyone else gets all totals and all claims, but
of `users` and `stops` only their own entries, and `used_mib` only on their own
claims.
