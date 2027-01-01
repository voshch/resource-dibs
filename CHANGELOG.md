# Changelog

Versions follow [semantic versioning](https://semver.org). Settings, hook formats,
the API under `/api/v1` and the database schema change incompatibly only in a new
major version. Its entry here says how to move.

## 1.4.1

- A command of a claim with cores no longer runs on any CPU, and without `DIBS_CPUS`, when
  it starts within seconds of the claim. `dibs-dashboard` served a list from before the claim.
- When the CPUs of a claim stay unknown for 10 s, `dibs claim ... -- CMD` ends with an error
  and cancels the claim, and `dibs wait` and `dibs env` exit 1. Before, the command ran on
  any CPU and `dibs env` left `DIBS_CPUS` out. They stay unknown without
  `ConstrainCores=yes`, see [Claims of cores](docs/operations.md#claims-of-cores).

## 1.4.0

- The limit in the tiles of the Now tab is what you claimed or booked. Use up to it is
  green, use above it up to your fair share is yellow, excess is red. The fair share has a
  mark of its own without a number. See [What you see](docs/policy.md#three-kinds-of-use).
- `dibs` shows the same: your limit, and how much of your use is claimed, not claimed and
  excess, in color on a terminal. Its second line no longer names the fair share.
- `/api/v1/state` also carries `cli_name`. Update `dibs-dashboard` together with the page.

## 1.3.0

- A claim can hold CPU cores and RAM beside the card memory, or alone with 0 GB, without
  a command: `dibs claim 16 --cpus 8 --mem 20 --for 3h`. Slurm gives them to nobody else.
  `dibs env ID` prints the CPUs as `DIBS_CPUS`. See [Cores and RAM](docs/policy.md#cores-and-ram).
- Card memory and cores of a claim start together or not at all, and end together.
- Cores that their owner leaves unused for `cores_idle_min` go back with their RAM, after a
  mail. Needs `dibs-ram`, which now has a unit, `dibs-ram.service`.
- `claims_cpus_max` and `claims_mem_max_gb` in `submit.conf` limit what the claims of one
  person hold while others use the box. Off by default. To use them, also set `active_users`.
- The Slurm comment `cpu:N [mem:N] [of:ID]` is reserved for claims of cores. Restart
  slurmctld with the new `job_submit.lua` before people use the new CLI.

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
