# Operations

## Maintenance windows

Copy `examples/maint.conf` to `/etc/dibs/`, owned by root and writable only by root,
then

    systemctl enable dibs-maint-boot.service
    systemctl enable --now dibs-maint-tick.timer dibs-maint-tick.path

Admins schedule a window with `dibs maint add "tomorrow 09:00" 4h driver update`.
People are warned in their terminals ahead of it. At the start logins close, running
jobs are cancelled and everyone outside the groups in `DIBS_MAINT_EXEMPT` is logged
out. Logins open again at the end.

`/run/nologin` closes the logins, so sshd lets only root in. For the exempt
groups to log in too, put one line per group above the `pam_nologin.so` line in
`/etc/pam.d/sshd`, counting down to 1:

    account    [success=2 default=ignore]    pam_succeed_if.so quiet user ingroup sudo
    account    [success=1 default=ignore]    pam_succeed_if.so quiet user ingroup dibs-admins

Keep a root shell open the first time you try this. If the dashboard is down during a
window, `dibs-maint end --force` opens logins by hand.

## Claims node

A claim or booking without a command is a job that only sleeps, but Slurm still gives
it a CPU, with two threads per core a whole core. On a box with 16 cores, 16 claims
then leave no CPU for batch jobs or further claims. A second Slurm node on the same
machine, with made-up CPUs, holds them instead:

1. In `slurm.conf`, give each node its own files and add the claims node next to the
   real one:

       SlurmdPidFile=/run/slurmd-%n.pid
       SlurmdSpoolDir=/var/spool/slurmd-%n
       SlurmdParameters=config_overrides
       NodeName=box1-claims NodeHostname=box1 Port=6821 CPUs=1024 Boards=1 SocketsPerBoard=1 CoresPerSocket=1024 ThreadsPerCore=1 RealMemory=102400 Gres=gpu:c0:1,shard:c0:22 State=UNKNOWN

   Both nodes carry the same `Gres`. Start every line of `gres.conf` but `AutoDetect`
   with `NodeName=box1,box1-claims`. The slurmd package must be built with multiple
   slurmd support, as the ones of Debian and Ubuntu are.
2. Keep the spool directory of the real node, so its running jobs survive:
   `ln -s slurmd /var/spool/slurmd-box1`, and `mkdir /var/spool/slurmd-box1-claims`.
3. Copy `slurmd.service` to `/etc/systemd/system/slurmd-claims.service` and start it
   with `slurmd --systemd -N box1-claims`.
4. Set `placeholder_node = box1-claims` in `/etc/dibs/submit.conf`.
5. In a maintenance window, restart slurmctld, slurmd and slurmd-claims. Jobs that were
   pending before the restart may still start on the claims node. Before the window ends,
   run `scontrol update JobId=ID ExcNodeList=box1-claims` for each of them.

`config_overrides` makes Slurm trust `slurm.conf` over the hardware it finds, on both
nodes. A claim submitted while a batch job waits for CPUs starts with the next backfill
round, up to 30 s later.

## Claims of cores

Claims with `--cpus` or `--mem` need `SelectType=select/cons_tres` with
`SelectTypeParameters=CR_Core_Memory` in `slurm.conf`, and `ConstrainCores=yes` in
`cgroup.conf`, which is where dibs reads the CPUs of a claim. Without it `dibs claim`
does not run a command after `--`, and `dibs wait` and `dibs env` exit 1 for such claims.

To take unused cores back, run `systemctl enable --now dibs-ram`.

Keep CPUs of the system out of Slurm with `CpuSpecList` on the line of the real node.
It takes Slurm's own numbers, which count the threads of a core one after the other. On a
box where `/sys/devices/system/cpu/cpu0/topology/thread_siblings_list` says `0,16`, CPUs 0
and 16 are `CpuSpecList=0,1`. `scontrol show node` lists them as `CPUSpecList`.

## Heartbeat to a second machine

Local uptime checks cannot tell a dead machine from one that only lost its database.
With a `beat` entry in `metrics.json`, `dibs-beat` also calls a second machine over
ssh every minute. That machine's record shows when this one was down.

1. On the second machine, install `dibs-beat-recv` and create a user `dibs-beat` that
   owns `/var/lib/dibs-beat`.
2. Make a key on this machine in `/etc/dibs/beat/`, and allow it on the second one
   for that one command:

       command="/usr/local/sbin/dibs-beat-recv box1",restrict ssh-ed25519 AAAA...

3. Add to `metrics.json` here, then restart `dibs-beat`:

       "beat": {"user": "dibs-beat", "gateway": "box2.example.org",
                "key": "/etc/dibs/beat/id_ed25519",
                "known_hosts": "/etc/dibs/beat/known_hosts"}

## Backup

Two databases hold everything: `dibs` with the history, notes and decisions, and
Slurm's accounting database with the jobs.

    mysqldump --single-transaction dibs | gzip > dibs.$(date +%F).sql.gz

Keep `/etc/dibs` and `/etc/slurm` with it. `/var/lib/dibs/maintenance.json` holds the
scheduled windows.

## When something is wrong

Logs are in the journal: `journalctl -u dibs-dashboard -u dibs-watchdog`, and
`/var/log/slurm/slurmctld.log` for the submit plugin.

| You see | Look at |
|---|---|
| `the dashboard service is not running` | `systemctl status dibs-dashboard` and `/run/dibs/api.sock` |
| `the watchdog has not published the card state yet` | `systemctl status dibs-watchdog`, it exits when `--card` names no NVIDIA device |
| `card data is ... old` | the watchdog stopped, or `nvidia-smi` hangs |
| no job can be submitted after a Slurm restart | slurmctld's log names the missing key or file of `/etc/dibs/submit.conf` |
| `Invalid account` from sbatch | the person has no Slurm association, see install step 5 |
| `not a user of this box` | the person is in none of the groups in `dashboard.json`, or has not logged in again since they were added |
| claims stay pending with `ReqNodeNotAvail` | `systemctl status slurmd-claims`, when `placeholder_node` is set |
| a booking is approved but never starts | `scontrol show job ID` names the reason, often CPUs or RAM held by other jobs |
| nobody gets mail | `systemctl status dibs-outbox.path`, then `journalctl -u dibs-outbox` |
| the watchdog stops nobody under pressure | `enforcement held` in its log says why, for example unreadable `nvidia-smi` output |

To stop all enforcement, stop the watchdog: `systemctl stop dibs-watchdog`. Claims
and bookings stay in Slurm. Everyone shares the card freely until it runs again.
