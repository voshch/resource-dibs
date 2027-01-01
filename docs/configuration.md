# Configuration

Every setting of every program, by file. A program that finds no file, or a file
without a key, uses the default in the table. A file key a program does not know is
ignored.

| Where | Read by | Format |
|---|---|---|
| `/etc/dibs/dashboard.json` | `dibs-dashboard --config` | JSON object |
| `/etc/dibs/submit.conf` | `slurm/job_submit.lua` inside slurmctld | `key = value` lines |
| `/etc/dibs/maint.conf` | `dibs-maint` | `DIBS_MAINT_KEY=value` lines |
| `/etc/dibs/metrics.json` | `dibs-beat --config` | JSON object |
| `/etc/dibs/client.json` | `bin/dibs` | JSON object |
| `/etc/dibs/google-chat.conf` | `dibs-google-chat --conf` | `NOTIFY_KEY=value` lines |
| `/etc/dibs/watchdog.env` | systemd, for `dibs-watchdog` | `DIBS_WATCHDOG_ARGS="..."` |
| `/etc/dibs/outbox.env` | systemd, for `dibs-outbox` | `DIBS_OUTBOX_ARGS="..."` |

## What a normal install sets

- **`dashboard.json`:** `cards` (with the real pool size), `groups` if your groups
  are not named `dibs-users` and `dibs-admins`, `admin_users` when a person is admin
  without being in the group, `dashboard_url`, and `disks`. Over Tailscale also
  `tailscale`, `logins` and `admin_tags`.
- **`submit.conf`:** every key but `cli_name`, `placeholder_node`, `claims_open_max`, `claims_cpus_max`,
  `claims_mem_max_gb` and `active_users`.
  The others have no default.
- **`watchdog.env`:** `--card` once per card. `--notify-command` when people should
  get mail.
- **`outbox.env`:** the dashboard user, the user groups and the admin group, and
  `--notify-command`.
- **`maint.conf`:** `DIBS_MAINT_EXEMPT` and `DIBS_MAINT_NOTIFY`, when you use
  maintenance windows.
- **`metrics.json`:** `host` and `targets`, when you run `dibs-beat`.

Everything else keeps its default on a normal box. The keys most often tuned later
are `claim_max_s`, `booking_max_s`, `--claim-wait-s`, `--room-mib` and
`--active-window-min`.

## dashboard.json

The file replaces keys one by one. A key that is present replaces the default as a
whole, so an object such as `groups` has to contain all its keys. Seconds are in `_s`
keys, minutes in `_min`, hours in `_h` and MiB in `_mib`.

### Listening and callers

| Key | Default | Meaning |
|---|---|---|
| `port` | `8470` | TCP port of the page and API. `null` turns TCP off. Ignored when systemd passes the socket in, as `dibs-dashboard.socket` does. Then its `ListenStream` decides. Keep `client.json` in step with it |
| `listen` | `"127.0.0.1"` | Address the TCP port binds to. Ignored together with `port` under socket activation |
| `socket` | `"/run/dibs/api.sock"` | Unix socket of the API, mode 0666. The caller is named by peer credentials. `""` turns it off. `bin/dibs` must find it, see `client.json` |
| `tailscale` | `false` | `true` also answers Tailscale peers and asks `tailscale whois` who they are |
| `logins` | `""` | JSON file that maps a peer's sign-in address to a local login, lowercased, reread at most once a minute. `""` names nobody, so no untagged peer is accepted |
| `groups` | `{"users": ["dibs-users"], "mesh": ["dibs-users"], "admins": ["dibs-admins"]}` | Local groups. `users` may claim and book and get notices, `mesh` is the same for Tailscale callers, `admins` approve. Membership is the member list or the primary group |
| `admin_users` | `[]` | Logins that are admins besides the members of `groups.admins` |
| `admin_tags` | `[]` | Tailscale tags whose nodes are admins. A tagged node with none of them is unknown |
| `proxy_users` | `[]` | Local users that run a reverse proxy. A loopback connection owned by one of them is named by its `X-Forwarded-For`. Together they may use half of `max_requests` instead of `max_per_peer`. A name without an account is logged and skipped |
| `allowed_hosts` | `["localhost", "127.0.0.1", "[::1]"]` | `Host` and `Origin` values accepted over TCP, others get 403. With `tailscale` the box's own mesh addresses are added. The unix socket is not checked |
| `dashboard_url` | `""` | Address of the page, put in notices and mails and shown by the CLI. `""` leaves it out, and the CLI then builds `http://HOST:PORT/` from `client.json` |
| `page` | `"/usr/local/share/dibs/index.html"` | HTML file served at `/`. A missing file answers 404 and names the API |
| `cli_name` | `"dibs"` | Command name in messages, mails and the commands shown to admins. Match `cli_name` in `submit.conf` and `DIBS_MAINT_CLI` |
| `request_timeout_s` | `15` | Seconds a connection may take before it is cut |
| `max_requests` | `64` | Requests in flight at once. More get 503 |
| `max_per_peer` | `8` | Requests in flight per local uid or remote address. More get 503 |

### Cards, limits and Slurm

| Key | Default | Meaning |
|---|---|---|
| `cards` | `[{"device": "/dev/nvidia0", "pool_mib": 90112}]` | One entry per card, in card order. `pool_mib` is what claims and bookings share on that card, divided by 1024 to GB. Only `pool_mib` is read, `device` is not. Count and order must match the `--card` options of the watchdog |
| `claim_max_s` | `10800` | Longest claim for a user with no usage record, and the length at half busy, see [policy.md](policy.md). Must equal `claim_max` in `submit.conf` |
| `booking_max_s` | `604800` | Longest booking. Must equal `booking_max` in `submit.conf` and `MaxTime` of `reserved` |
| `slurm` | `true` | `false` reads an empty queue and answers 409 to every submit, release and cancel |
| `db` | `"dibs"` | MariaDB database. `""` turns the database off: no notes, history or decisions, no guarantee or claim cap files, and every claim gets `claim_max_s` |
| `db_socket` | `"/run/mysqld/mysqld.sock"` | MariaDB socket. The dashboard connects as the user it runs as. The other programs use this path fixed and connect as root |
| `disks` | `["/"]` | Paths whose filesystems are summed into the disk figure of the page and of `push`. A filesystem counts once |
| `rollup_min` | `5` | Minutes of one usage sample, for GB-hours and claim waste. Must equal `--rollup-min` of the watchdog |
| `lead_hint_h` | `24` | Hours ahead named in the mail about a booking nobody approved in time. Only a hint |
| `loop_s` | `30` | Seconds between rounds of the background loop: inbox, unapproved bookings, announcements, claim placement, cores of claims, push |
| `cores_wait_s` | `300` | Seconds until a claim with cores is cancelled when its cores or its card part have not started |
| `cores_idle_min` | `30` | Minutes after which unused cores go back, see [policy.md](policy.md#cores-and-ram). `0` never takes them back. Needs `dibs-ram` and its `ram_state` |
| `cores_warn_min` | `5` | Minutes ahead that the owner gets mail |

### Files and spool directories

| Key | Default | Meaning |
|---|---|---|
| `state` | `"/run/dibs-watchdog/state.json"` | Live state the watchdog writes. Must equal `--state` of the watchdog. The API answers 503 until it exists |
| `ram_state` | `"/run/gpu-ram/state.json"` | Live RAM and CPU state, see [RAM and CPU state](hooks.md#ram-and-cpu-state). Without it, or once it is 30 s old, the page and the API show the cards only |
| `active_users` | `"/var/lib/dibs/active-users"` | File with the time and the uids of everyone who uses the CPUs, for the share limit of the submit plugin. Must equal `active_users` in `submit.conf`. `""` stops writing it |
| `cgroup_root` | `"/sys/fs/cgroup"` | Where the cgroups are |
| `guarantees` | `"/var/lib/dibs/guarantees.json"` | File of protected booking ids and booking limits for the watchdog. Must equal `--guarantees`. `""` stops writing it |
| `claim_caps` | `"/var/lib/dibs/claim-caps"` | File of `uid minutes` lines for the submit plugin. Must equal `claim_caps` in `submit.conf`. `""` stops writing it |
| `maintenance` | `"/var/lib/dibs/maintenance"` | File of `id start end reason` lines for the submit plugin and `dibs-maint`. Must equal `maintenance` in `submit.conf`, `DIBS_MAINT_WINDOWS` and the path of `dibs-maint-tick.path`. `""` stops writing it |
| `maintenance_store` | `"/var/lib/dibs/maintenance.json"` | The windows themselves. `""` turns maintenance windows off, scheduling answers 409 |
| `announced` | `"/var/lib/dibs/announced.json"` | Memo of the pending bookings already announced to admins |
| `outbox` | `"/var/spool/dibs/outbox"` | Where notices are queued. Must equal `--outbox` of `dibs-outbox` |
| `outbox_tmp` | `"/var/spool/dibs/tmp"` | Staging directory, renamed into `outbox`, so on the same filesystem |
| `inbox` | `"/var/spool/dibs/inbox"` | Directory of approval and maintenance commands, see [hooks.md](hooks.md). Must equal `--inbox` of `dibs-google-chat` |
| `inbox_uid` | `0` | Owner a command file must have, others are refused and removed |

### Approvals and status

| Key | Default | Meaning |
|---|---|---|
| `chat_commands` | `false` | `true` makes notices to admins say to reply `approve N` or `deny N reason` instead of naming the CLI. For `dibs-google-chat` |
| `push` | `[]` | Status targets, each `{"url": "...", "token_file": "..."}` with both keys. The state of the cards is POSTed with the token as bearer |
| `push_s` | `60` | Seconds between pushes |

## submit.conf

Read once when slurmctld loads the plugin, so restart slurmctld after a change. A
missing file, a missing key or a malformed value stops the plugin with a message
that names the key. `DIBS_SUBMIT_CONF` names another path.

| Key | Default | Meaning |
|---|---|---|
| `pool_gb` | none, required | GB of the largest card that claims and bookings share. A claim or booking outside 1 to `pool_gb` is refused. Must equal the largest pool of `dashboard.json`, the shard count in `slurm.conf` and the `Count` in `gres.conf` |
| `booking_max` | none, required | Longest `--time` of a booking, `D-HH:MM:SS` or `HH:MM:SS`. Must equal `booking_max_s` and `MaxTime` of `reserved` |
| `claim_max` | none, required | Longest claim for a user without a line in the claim caps file. Must equal `claim_max_s` |
| `slurm_uid` | none, required | Numeric uid of `SlurmUser`. Counts as privileged like root: it may change jobs and place a claim on a card |
| `dashboard_uid` | none, required | Numeric uid of the dashboard user, `id -u dibs`. Privileged like `slurm_uid` |
| `claim_caps` | none, required | Claim caps file the dashboard writes. Must equal `claim_caps` in `dashboard.json` |
| `maintenance` | none, required | Windows file the dashboard writes. Must equal `maintenance` in `dashboard.json` |
| `host` | none, required | Short name of the box, used in maintenance messages |
| `cli_name` | `dibs` | Command name in the plugin's messages. Optional, an empty value means `dibs` |
| `placeholder_node` | none | Slurm node that holds claims and bookings without a command, so they take no CPUs from batch jobs, see [Claims node](operations.md#claims-node). Every other job is kept off it. Without the key all jobs share the real node |
| `claims_open_max` | `0` | Most claims one person may have open, running and pending together. `0` sets no limit. With a limit, claims take no job arrays |
| `claims_cpus_max` | `0` | Most CPUs (threads) that the claims of one person hold together while others use the box, see [policy.md](policy.md#cores-and-ram). `0` sets no limit |
| `claims_mem_max_gb` | `0` | The same for GB of RAM |
| `active_users` | none | File the dashboard writes with who uses the CPUs. Must equal `active_users` in `dashboard.json`. Without it the two limits above always apply |

## maint.conf

`dibs-maint` reads each key from the environment first, then from `maint.conf`. It
ignores the file, and says so, unless root owns it and only root can write it.
`DIBS_MAINT_CONF` names another path. A value may be quoted.

| Key | Default | Meaning |
|---|---|---|
| `DIBS_MAINT_WINDOWS` | `/var/lib/dibs/maintenance` | Windows file the dashboard writes. Must equal `maintenance` in `dashboard.json` |
| `DIBS_MAINT_WARN` | `1440 60 15 5 1` | Minutes before a window starts at which terminals are warned |
| `DIBS_MAINT_EXEMPT` | `sudo dibs-admins` | Groups, space separated, whose members are never logged out |
| `DIBS_MAINT_CLI` | `dibs` | Command name in messages. Match `cli_name` |
| `DIBS_MAINT_NOTIFY` | empty | Notify command for processes that survive the logout. Empty only logs them |
| `DIBS_MAINT_SLURM` | `1` | `1` keeps a `maint-ID` Slurm reservation per window, anything else does not |
| `DIBS_MAINT_LOGOUT` | `1` | `1` logs everyone not exempt out and cancels running jobs at the start, anything else only closes logins |
| `DIBS_MAINT_GRACE` | `15` | Seconds between the logout and the check for survivors |
| `DIBS_MAINT_PAUSE` | `5` | Seconds the start message shows before the logout |
| `DIBS_MAINT_LINGER` | `/var/lib/systemd/linger` | Directory of lingering users, whose user manager is started again after a window |
| `DIBS_MAINT_NOLOGIN` | `/run/nologin` | File whose presence closes logins |
| `DIBS_MAINT_MARK` | `/run/dibs-maint.active` | Marks that `dibs-maint` made the nologin file, so another one is left alone |
| `DIBS_MAINT_STATE` | `/run/dibs-maint` | Directory of warning and skip marks |

`DIBS_MAINT_TTYS` is only read from the environment. It lists the glob patterns of
terminals to write to, `/dev/pts/[0-9]* /dev/tty[0-9]*` by default. Terminals owned
by a uid below 1000 are skipped.

## metrics.json

Read by `dibs-beat`. A missing file stops it.

| Key | Default | Meaning |
|---|---|---|
| `host` | short hostname | Name the checks and heartbeats are stored under |
| `targets` | `[]` | List of checks, see below |
| `beat` | absent | Heartbeat to a second machine, see below. Absent means none |

Each entry of `targets` has `host` (name of the target, required) and either or both
of these:

| Key | Default | Meaning |
|---|---|---|
| `ssh.host` | none, required | Address to connect to. The check is ok when the server sends a line that starts with `SSH-` |
| `ssh.port` | `22` | Port of that check |
| `web.url` | none, required | Address to fetch. Redirects are not followed |
| `web.max_status` | `null` | Highest HTTP status that is ok. `null` takes any answer |

`beat` has `user`, `gateway`, `key` and `known_hosts`, all required. It is the ssh
login to the second machine, with the private key at `key` and the host key checked
against `known_hosts`.

## client.json

Read by `bin/dibs`. A missing file is fine. `DIBS_CLIENT_CONF` names another path.

| Key | Default | Meaning |
|---|---|---|
| `socket` | `"/run/dibs/api.sock"` | Unix socket of the dashboard. Must equal `socket` in `dashboard.json` |
| `port` | `8470` | Port of the page, used to print its address when the dashboard has no `dashboard_url`. A whole number of at least 1 |

## google-chat.conf

Read by `dibs-google-chat`, one `KEY=value` per line, values may be quoted.

| Key | Default | Meaning |
|---|---|---|
| `NOTIFY_WEBHOOK_URL` | none, required | Webhook of the space, `https://chat.googleapis.com/v1/spaces/SPACE_ID/messages?...`. Only the space is used. Any other address ends the run with nothing to read |
| `NOTIFY_GOOGLE_SUBJECT` | none, required | Admin account the service account acts as, a member of the space |
| `NOTIFY_SA_KEY` | `/etc/dibs/google-chat-sa.json` | Key file of the service account |

## Programs

### bin/dibs

| Option | Default | Meaning |
|---|---|---|
| `--api-socket` | `$DIBS_SOCKET`, else `socket` of `client.json`, else `/run/dibs/api.sock` | API socket to use |
| `--version` | off | Print the version |

| Variable | Default | Meaning |
|---|---|---|
| `DIBS_SOCKET` | unset | API socket, after `--api-socket` and before `client.json` |
| `DIBS_CLIENT_CONF` | `/etc/dibs/client.json` | Path of the client settings |
| `DIBS_SBATCH` | `/usr/bin/sbatch` | The sbatch the CLI runs to submit a claim or booking |

### dibs-dashboard

| Option | Default | Meaning |
|---|---|---|
| `--config` | `/etc/dibs/dashboard.json` | Settings file |

### dibs-watchdog

Its options sit in `DIBS_WATCHDOG_ARGS` of `watchdog.env`. [policy.md](policy.md)
says what each one changes.

| Option | Default | Meaning |
|---|---|---|
| `--card DEVICE:SHARDS` | none, required | A card and the shards claims and bookings share on it, once per card in card order, for example `--card /dev/nvidia0:22`. The pool is `SHARDS` times `--shard-gb` GB. Must match `cards` in `dashboard.json`. The watchdog holds enforcement while the card shows less memory than its pool |
| `--interval` | `1.0` | Seconds between polls |
| `--shard-gb` | `1` | GB per Slurm shard. The dashboard, CLI and submit plugin count one shard as 1 GB, so leave it at 1 |
| `--active-window-min` | `10` | Minutes a user counts as active after their last unreserved GPU use |
| `--claim-wait-s` | `300` | Seconds users over their share get to free memory for a new claim |
| `--booking-warn-min` | `15` | Minutes before a booking starts or ends that users are warned |
| `--kill-grace-s` | `15` | Seconds from SIGTERM to SIGKILL, and the wait before a starting booking takes memory |
| `--room-mib` | `2048` | MiB of unreserved memory kept free under pressure for a newcomer's CUDA context |
| `--rollup-min` | `5` | Minutes per usage sample written to the database. Must equal `rollup_min` |
| `--notify-command` | `""` | Executable that gets each mailed notice as JSON on stdin. Empty sends none |
| `--db` | `"dibs"` | MariaDB database for samples and bookings. Must equal `db` |
| `--state` | `/run/dibs-watchdog/state.json` | Live state file. Must equal `state` |
| `--persist` | `/var/lib/dibs-watchdog/persist.json` | Timers, presence and sample accumulators kept across restarts |
| `--guarantees` | `/var/lib/dibs/guarantees.json` | Protected bookings and booking limits from the dashboard. Must equal `guarantees` |
| `--once` | off | Poll once and exit |
| `-v` | off | Debug logging |

### dibs-outbox

`outbox.env` contains `dibs dibs-users dibs-admins`: the first argument is the user
the dashboard runs as, the rest are groups whose members may get notices. Notices
to `admins` are always allowed.

| Option | Default | Meaning |
|---|---|---|
| `owner` | none, required | User the dashboard runs as, the only accepted owner of queue files |
| `groups` | none, one or more | Groups whose members may get notices |
| `--notify-command` | `""` | Executable run once per notice. Empty only prints them |
| `--outbox` | `/var/spool/dibs/outbox` | Queue directory. Must equal `outbox` |
| `--sent` | `/var/lib/dibs-outbox/sent.json` | File that remembers the hourly count per recipient |

### dibs-metrics

| Option | Default | Meaning |
|---|---|---|
| `--interval` | `10` | Seconds between cgroup reads |
| `--rollup-min` | `5` | Minutes per `user_usage` bucket, aligned to the clock |
| `--retention-days` | `90` | Rows older than this are deleted from the metrics, uptime and heartbeat tables |
| `--db-name` | `"dibs"` | Database that holds the tables. Must equal `db` |
| `--state` | `/var/lib/dibs-metrics/state.json` | File that holds the last journal position |
| `--cgroup-root` | `/sys/fs/cgroup` | cgroup v2 mount |
| `--proc-root` | `/proc` | procfs mount |
| `--disk-fs` | none | Filesystem with user quotas to read, once per filesystem. None reads no disk usage |
| `--subuid` | `/etc/subuid` | File that maps container uid ranges to their owners |
| `-v` | off | Debug logging |

### dibs-beat

| Option | Default | Meaning |
|---|---|---|
| `--config` | `/etc/dibs/metrics.json` | Checks and heartbeat settings |
| `--state-dir` | `/var/lib/dibs-metrics` | Directory that holds the heartbeat cursor |
| `--timeout-s` | `10` | Seconds each check may take |
| `--db-name` | `"dibs"` | Database that holds the tables. Must equal `db` |
| `-v` | off | Debug logging |

`dibs-beat-recv` on the second machine reads `DIBS_BEAT_DIR`, default
`/var/lib/dibs-beat`, where it keeps one log per host.

### dibs-google-chat

| Option | Default | Meaning |
|---|---|---|
| `--conf` | `/etc/dibs/google-chat.conf` | Settings file |
| `--sender-command` | `""` | Executable that prints a JSON object of Google user id to local login. Every command needs it |
| `--notify-command` | `""` | Executable that gets one JSON notice on stdin when reading the space fails for 15 minutes, and when it works again. Empty sends none |
| `--inbox` | `/var/spool/dibs/inbox` | Where command files are written. Must equal `inbox` |
| `--state` | `/var/lib/dibs-google-chat/state.json` | Time of the last message read, and the failure state |

## Values that must match

| Value | Where it appears |
|---|---|
| Pool size of a card | `cards[].pool_mib` in `dashboard.json` (MiB), `--card` shards times `--shard-gb` in `watchdog.env`, `pool_gb` in `submit.conf` for the largest card, shard count in `slurm.conf`, `Count` in `gres.conf` (GB) |
| Number and order of cards | `cards` in `dashboard.json`, the `--card` options, `Gres` in `slurm.conf` |
| Shard size | 1 GB in the dashboard, CLI and plugin, so `--shard-gb` stays 1 |
| Claim limit | `claim_max_s` and `claim_max` |
| Booking limit | `booking_max_s`, `booking_max` and `MaxTime` of `reserved` |
| Partition names | `commons` and `reserved`, fixed in every program, and job names `gpu-claim`, `gpu-claim-part`, `cpu-claim` and `gpu-booking` |
| Database name | `db`, `--db`, `--db-name` of metrics and beat, and the grants in `examples/database.sql` |
| Usage sample length | `rollup_min` and the watchdog `--rollup-min` |
| Watchdog state | `state` and `--state` |
| Guarantees file | `guarantees` and `--guarantees` |
| Claim caps file | `claim_caps` in `dashboard.json` and `submit.conf` |
| Active users file | `active_users` in `dashboard.json` and `submit.conf` |
| Windows file | `maintenance` in `dashboard.json` and `submit.conf`, `DIBS_MAINT_WINDOWS`, and the path in `dibs-maint-tick.path` |
| Outbox | `outbox` and `--outbox`, and `owner` of `dibs-outbox` is the dashboard user |
| Inbox | `inbox` and `--inbox` of `dibs-google-chat`, and `inbox_uid` is the user that writes the files |
| Dashboard uid | `dashboard_uid` in `submit.conf` is the uid of the user that runs `dibs-dashboard` |
| Groups | `groups` in `dashboard.json`, `AllowGroups` in `slurm.conf`, `groups` of `dibs-outbox`, `DIBS_MAINT_EXEMPT` |
| Command name | `cli_name` in `dashboard.json` and `submit.conf`, `DIBS_MAINT_CLI` |
| Socket and port | `socket` and `port` in `dashboard.json` and `client.json`, and `ListenStream` of `dibs-dashboard.socket` |
