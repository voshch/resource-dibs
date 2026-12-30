# Changelog

Versions follow [semantic versioning](https://semver.org). Settings, hook formats,
the API under `/api/v1` and the database schema change incompatibly only in a new
major version. Its entry here says how to move.

## 1.2.0

- Claims and bookings without a command can sit on a Slurm node of their own, so they no
  longer take CPUs from batch jobs. Off until `placeholder_node` is set in `submit.conf`,
  see [Claims node](docs/operations.md#claims-node).
- `claims_open_max` in `submit.conf` limits how many claims one person may have open. Off
  by default.

## 1.1.0

- The RAM figures in the Usage tab include shared memory, and the graph adds the system
  and kernel so its total matches the Server tab. Load `sql/schema.sql` again before
  updating `dibs-metrics` and `dibs-dashboard`. Older rows count program memory only.

## 1.0.1

The dashboard refuses to start when `groups` in `dashboard.json` lacks one of
`users`, `mesh` and `admins`, instead of failing every request that needs it.

## 1.0.0

First release: claims and bookings of GPU memory on Slurm, the `dibs` command, the
dashboard with its API, the watchdog, usage and uptime history, maintenance windows,
and hooks for notices and approvals.
