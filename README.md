# dibs

**DIBS: Dibs Is a Booking System.** It lets the people on one shared GPU machine
split card memory fairly, without taking turns on the whole card.

    dibs                                                  # who uses what, and how much of yours is claimed
    dibs claim 10 --for 3h -- python train.py             # memory now, for a few hours
    dibs claim 10 --cpus 8 --mem 20 --for 3h              # with CPU cores and RAM
    dibs book 16 --for 1d --from "tomorrow 09:00" --note "thesis runs"
    dibs bookings

- **Claims** start within minutes and share the pool max-min fairly.
- **Bookings** are made ahead, an admin approves them, and they are guaranteed.
- **Everything else** on the card is unreserved use. Nobody has to ask. It
  gives way first when memory runs out.
- **A watchdog** enforces this by memory, over all of a person's processes. Under
  pressure it warns, then stops the largest processes of whoever is over their
  share.
- **A web dashboard** shows the cards, a calendar, the history, the load of the
  box and its uptime.

It runs on one Linux machine with NVIDIA cards, Slurm and MariaDB. Slurm is the
ledger: every claim and booking is a Slurm job. A shard is 1 GB. Two local
groups name who may use it and who approves.

## Parts

| Part | Runs as | Does |
|---|---|---|
| `bin/dibs` | you | the command line, talks to the dashboard's unix socket |
| `sbin/dibs-dashboard` | `dibs` | API, web page, approvals, placement on cards |
| `sbin/dibs-watchdog` | root | reads GPU processes every second, grants and enforces |
| `slurm/job_submit.lua` | slurmctld | holds bookings until approved, checks claims |
| `sbin/dibs-outbox` | root | hands queued notices to your notify command |
| `sbin/dibs-metrics` | root | optional: RAM, CPU and disk history per user |
| `sbin/dibs-ram` | root | optional: finds claimed cores that are unused, logs which work RAM claims would stop, stops nothing itself |
| `sbin/dibs-beat`, `dibs-beat-recv` | root | optional: uptime checks, heartbeat to a second machine |
| `sbin/dibs-maint` | root | optional: maintenance windows, closes logins while one runs |
| `contrib/google-chat` | root | optional: approve by replying in a Google Chat space |

## Start here

- [Install](docs/install.md), upgrade and first steps
- [How sharing works](docs/policy.md): grants, warnings, kills, idle bookings
- [Configuration](docs/configuration.md): every setting and option
- [Hooks](docs/hooks.md): notices, approvals from chat or mail, status push
- [Operations](docs/operations.md): maintenance windows, heartbeat, backup, troubleshooting
- [Changelog](CHANGELOG.md)

`dibs --help` and `dibs VERB --help` explain every command.

## Tests

    pip install pytest pymysql
    make test
    make lint                 # needs ruff 0.15.10

The submit plugin tests load `liblua5.4`.

## License

Apache-2.0
