# Install

You need one machine with

- Ubuntu 26.04 or a similar systemd distribution, and Python 3.12 or newer
- the NVIDIA driver, so that `nvidia-smi` works
- Slurm with slurmdbd and munge, MariaDB, and `python3-pymysql`

On Ubuntu:

    sudo apt install slurm-wlm slurm-wlm-mysql-plugin slurmdbd munge mariadb-server python3-pymysql sudo make

Slurm must run with accounting before you start here: `sacctmgr show cluster` lists
your cluster. Run everything below as root.

## 1. Programs

    git clone https://github.com/voshch/resource-dibs.git
    cd resource-dibs
    make install

This puts the programs under `/usr/local`, the examples in
`/usr/local/share/dibs/examples` and the units in `/etc/systemd/system`.

## 2. Users and groups

    useradd --system --home-dir /var/lib/dibs --shell /usr/sbin/nologin dibs
    groupadd dibs-users
    groupadd dibs-admins
    usermod -aG dibs-users alice
    usermod -aG dibs-users,dibs-admins carol

People in `dibs-users` may claim and book. People in `dibs-admins` approve. To use
groups you already have, name them in `dashboard.json`, `outbox.env`, `slurm.conf`
and `maint.conf` instead.

## 3. Database

    mysql -e "CREATE DATABASE IF NOT EXISTS dibs"
    mysql dibs < /usr/local/share/dibs/schema.sql
    mysql < /usr/local/share/dibs/examples/database.sql

## 4. Settings

    cd /usr/local/share/dibs/examples
    cp dashboard.json submit.conf watchdog.env outbox.env /etc/dibs/

Then fill in your machine:

- **Pool size.** How many GB of the card claims and bookings may share. Leave about
  2 GB for the display and CUDA contexts. It is in `dashboard.json` (MiB), `submit.conf`,
  `watchdog.env`, `slurm.conf` and `gres.conf` (GB), and must agree in all five.
- **`submit.conf`.** `slurm_uid` is `id -u slurm`, `dashboard_uid` is `id -u dibs`, and
  `host` is the machine's short name.
- **`outbox.env`.** Add `--notify-command /path/to/program` so people hear about their
  bookings, see [hooks](hooks.md).

[configuration.md](configuration.md) lists every setting.

## 5. Slurm

Merge the `slurm.conf` and `gres.conf` fragments from the examples into your files in
`/etc/slurm/` and replace what is in angle brackets. Then

    cp /usr/local/share/dibs/job_submit.lua /etc/slurm/
    systemctl restart slurmctld slurmd

`sinfo` must show the node as idle. With a new accounting database slurmctld adds
the cluster when it first starts, so wait for that. Then let the dashboard release
bookings, as a Slurm operator, and give everyone an association:

    timeout 60 sh -c 'until sacctmgr -n show cluster | grep -q .; do sleep 1; done'
    sacctmgr -i add account lab
    sacctmgr -i add user dibs account=lab
    sacctmgr -i modify user dibs set adminlevel=Operator
    sacctmgr -i add user alice account=lab

## 6. Spool directories

    install -d -o root -g root -m 755 /var/spool/dibs
    install -d -o dibs -g dibs -m 700 /var/spool/dibs/outbox /var/spool/dibs/tmp
    install -d -o root -g dibs -m 770 /var/spool/dibs/inbox

## 7. Start

    systemctl daemon-reload
    systemctl enable --now dibs-watchdog dibs-dashboard.socket dibs-dashboard dibs-outbox.path

## 8. Try it

As alice:

    dibs
    dibs claim 2 --for 10m

As carol, `dibs bookings` lists what waits for approval. The web page is at
`http://localhost:8470` through a tunnel from your own computer:

    ssh -L 8470:127.0.0.1:8470 box1

The page knows you by the local user that owns the connection. A port forward that
someone opens on the machine itself, for example `ssh -L` from the machine to itself,
therefore lets every local user act as them. Open the tunnel from your own computer.

With `"tailscale": true` the dashboard also answers Tailscale peers and asks
`tailscale whois` who they are. `logins` then names a JSON file that maps their
sign-in address to the local login. Submitting from the page needs
`examples/sudoers` in `/etc/sudoers.d/dibs`.

## What the dibs account can do

The dashboard runs as `dibs`, and this setup trusts that account in three ways:

1. Through `/etc/sudoers.d/dibs` it submits Slurm jobs as any member of `dibs-users`
   outside `dibs-admins`, `sudo` and `docker`. Whoever controls it runs commands as
   those people.
2. As a Slurm operator it can hold, change and cancel any job.
3. It writes the maintenance windows, which log people out and cancel their jobs.

Keep the account to the dashboard alone, with no login and no sudo rule of its own.

Processes of root or of a system account, for example in a Docker container that
runs as root, have no owner for dibs. They count as system memory and are never
stopped, so membership in `docker` or `sudo` means GPU memory without a limit.

## Optional parts

- **History of RAM, CPU and disk:** `systemctl enable --now dibs-metrics`
- **Uptime:** copy `examples/metrics.json` to `/etc/dibs/`, set `host`, then
  `systemctl enable --now dibs-beat`
- **Maintenance windows and a heartbeat to a second machine:**
  [operations.md](operations.md)
- **Approvals in Google Chat:** [contrib/google-chat](../contrib/google-chat/README.md)

## Another name for the command

The CLI names itself after the file it was started as. To call it something else,
link it and set `cli_name` in `dashboard.json` and `submit.conf`:

    ln -s dibs /usr/local/bin/gpu

## Upgrade

Read [CHANGELOG.md](../CHANGELOG.md) first, then

    git pull
    make install
    mysql dibs < /usr/local/share/dibs/schema.sql
    cp /usr/local/share/dibs/job_submit.lua /etc/slurm/
    systemctl daemon-reload
    systemctl restart slurmctld dibs-watchdog dibs-dashboard

`schema.sql` adds what is missing and keeps your data. Running claims and bookings
continue because the watchdog picks its timers up from disk. `make install`
overwrites the units, so put local changes in drop-ins with `systemctl edit`.
