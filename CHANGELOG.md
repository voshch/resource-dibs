# Changelog

Versions follow [semantic versioning](https://semver.org). Settings, hook formats,
the API under `/api/v1` and the database schema change incompatibly only in a new
major version. Its entry here says how to move.

## Unreleased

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
