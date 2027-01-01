# Sharing policy

This page says how dibs divides the memory of a card, who loses processes when it
runs short, and when. The numbers are the ones in the code. A value marked
**setting** can be changed, see [configuration.md](configuration.md). A value marked
**fixed** is a constant in the program.

## Three kinds of use

| | Claim | Booking | Unreserved |
|---|---|---|---|
| How | `dibs claim GB --for DUR` | `dibs book GB --for DUR --from WHEN` | nothing, just use the card |
| Approval | none | an admin approves | none |
| Starts | now or at `--from`, up to 90 days ahead | in the future, up to 90 days ahead | any time |
| Longest | your current claim limit | `booking_max_s` (**setting**, 7 days) | no limit |
| Guaranteed | no, it shares what bookings leave | yes, while it runs | no |
| Counts toward your fair share | no | yes | no |
| Gives way | after unreserved use | last | first |

A **claim** is a Slurm job in the partition `commons` with the comment `gpu:GB`. It
needs no approval. When the pool has room it is granted in full. When the pool is
short it gets a fair part, see below.

A **booking** is a Slurm job in the partition `reserved` with `--gres=shard:GB`. It
is held until an admin approves it. A booking still pending when its start time comes
is cancelled and its owner gets mail. A booking needs a note. It may ask for
protection from reduction, see [Idle bookings](#idle-bookings).

**Unreserved use** is every GPU process that belongs to no claim or booking job. The
watchdog finds a process's owner from its uid, from the subordinate uid ranges of
`/etc/subuid` (rootless containers), or from the user session it was started in. It
finds the job from the cgroup path. Processes of uids below 1000 or from 60000 up
with no owner are system processes. They are counted out of the unreserved pool and
never stopped.

Memory is counted per person over all their processes on a card. It fills three
layers in order: first the booking, then the claim grant, and the rest is unreserved.

**What you see.** The bars of the web page and `dibs` show your use in three colors. The
limit is what you claimed or booked.

| Color | Use | On the page |
|---|---|---|
| Green | claimed or booked | up to the first mark, the limit |
| Yellow | not claimed, within your fair share | up to the second mark |
| Red | excess, above it | past the second mark |

Yellow use runs while there is room. On a card your fair share shrinks when others claim,
and what is above it then can be stopped, see [Pressure](#pressure). For RAM and CPU the
second mark is the larger of your claims and your share. Without a claim the first mark is
at 0.

## Grants

Each card is its own pool. Its size is the shards of `--card` times `--shard-gb`
(**setting**). The rest of the card is not part of any claim or booking.

**Bookings** are guaranteed. The dashboard approves a booking only when the approved
bookings on its card never add up to more than the pool at any moment. A running
booking is held whole, minus any reduction.

**Claims** share what bookings leave: the pool minus all running bookings. The grants
are max-min fair over each person's booked plus claimed memory:

1. A person asks for the sum of their claims.
2. The watchdog finds the highest level such that everyone gets their request or
   the level minus their booked memory, whichever is less, and the sum still fits.
3. Memory left over by rounding goes out one MiB at a time, smallest request first.
4. A person's grant is split the same way over their own claims.

So a booking counts toward your share. Another person's claim does not take it
away. When everything fits, everyone gets what they asked for.

**Unreserved memory** is the card total minus running bookings, claim grants and
system processes. People who used unreserved memory within the last
`--active-window-min` (**setting**, 10 minutes) are active, and only active people
share it. The fair share of unreserved memory is again the level of max-min fairness
over booked plus unreserved memory, so a booking counts toward it and a claim does
not.

### Example

A card has a pool of 22 GB. Alice has a running booking of 8 GB, so 14 GB are left
for claims. Alice also claims 6 GB, Bob 12 GB and Carol 10 GB.

| Person | Booked | Claim | Granted |
|---|---|---|---|
| alice | 8 | 6 | 0 |
| bob | 0 | 12 | 7 |
| carol | 0 | 10 | 7 |

The level is 7 GB. Alice already holds 8 GB, so her claim gets nothing. Bob and
Carol get 7 GB each. If Carol cancels, the level rises to 11 GB: Alice gets 3 GB and
Bob gets 11 GB. If instead Bob asks with two claims of 5 and 7 GB, his 7 GB
are shared between them as 3.5 GB each. These numbers come from `claim_grants` in
`sbin/dibs-watchdog`.

## Several cards

The watchdog decides each card on its own, with its own pool, grants and pressure.
The dashboard picks the card of every claim and booking by worst fit:

- A booking goes to the card with the most free GB over its whole time span, counting
  approved bookings. A card where it does not fit is skipped. The dashboard refuses a
  booking that fits on none.
- A claim goes to the card with the most room counting bookings and claims. It is
  placed on any card whose pool is at least its size. A claim larger than the
  largest pool is refused.
- On a tie the card with fewer people in the span wins, then the lower card number.
- Approval keeps the card proposed at booking time when the booking still fits
  there. Otherwise it moves.
- Two windows that follow each other are not counted twice: the earlier one gives
  way up to 60 s early, or half its length when it is shorter (**fixed**,
  `HANDOVER_S`).

A claim submitted with plain `sbatch` has no card yet. The dashboard places it within
`loop_s` (**setting**, 30 s).

## Pressure

Pressure is the one condition under which processes are stopped. On a card it holds
when the unreserved parts of all people add up to more than the unreserved pool minus
`--room-mib` (**setting**, 2048 MiB), the room kept for a newcomer's CUDA context.

With pressure, the watchdog plans which processes to stop:

1. Only people whose unreserved part is above their fair share lose processes.
2. The person furthest over their share goes first. They lose their largest process
   of the first kind in this order: outside compute, outside graphics, claim jobs,
   booking jobs. Then it looks again.
3. A process of a claim or booking job is stopped only when the job uses more than
   its grant.
4. It stops planning when the unreserved parts fit. It takes back stops that
   turned out not to be needed.

Memory inside your own booking and claim grants is never taken to cover other
people's use.

## Warnings and the kill order

When a plan names a process, its owner gets a notice. It is written to their open
terminals, and mailed through the notify command at most once per person every 30
minutes (**fixed**, `MAIL_EVERY_S`). The notice lists the processes and the time they
are stopped. The time depends on why memory is short:

| Reason | SIGTERM after | Setting |
|---|---|---|
| A new claim got its grant | 300 s | `--claim-wait-s` |
| A booking is starting | 15 s, or at once if its owner was warned before the start | `--kill-grace-s` |
| Anything else, a person over their fair share | at once | none |

At that time the process gets SIGTERM and a notice. If it still runs
`--kill-grace-s` (**setting**, 15 s) later, it gets SIGKILL. A plan lapses when the
person frees enough memory before the time. After the SIGTERM it lapses when the
pressure has ended and the person is in no plan. A plan older than `--claim-wait-s`
plus `--kill-grace-s` plus 60 s is dropped (**fixed**, `EXPIRE_EXTRA_S`).

Further warnings:

- **Before a booking starts:** `--booking-warn-min` (**setting**, 15 minutes) ahead,
  everyone who would lose processes at its start at their current use is told which
  ones, once per booking.
- **Before a booking ends:** at the same distance its owner is told that use beyond
  their share outside claims may be stopped after the end.

Enforcement is held, and no process gets SIGTERM, when the Slurm queue read is older
than 20 s (**fixed**, `STALE_S`), when `nvidia-smi` fails or lists a process without
its memory, when the card shows less memory than its pool, or more used than total.
Deadlines move later by the time held. The log says `enforcement held` and why. A
wall clock jump of more than 5 s moves the stored deadlines with it (**fixed**,
`CLOCK_JUMP_S`).

## Idle bookings

A running booking that does not use its memory has its guarantee reduced, so claims
and unreserved use get the memory. The CLI calls this VRAM slashing. The values are
**fixed** in the watchdog:

| Name | Value | Meaning |
|---|---|---|
| `SLASH_WINDOW_S` | 7200 | Look back two hours, in buckets of `SLASH_BUCKET_S` (300 s) |
| `SLASH_EVERY_S` | 3600 | A check every hour, the first one 2 h after the start |
| `SLASH_KEEP` | 0.8 | A booking is under-used when its peak is at most 80 % of its guarantee |
| `SLASH_IDLE_MAX` | 0.95 | A bucket counts as active when the GPU computed in more than 5 % of its polls |
| `SLASH_FLOOR_MIB` | 4096 | A guarantee of 4 GB or less is not reduced |

A booking is checked only when at least an hour of the window has data. Its peak is
the largest memory it used in an active bucket. The memory of a person counts for
their bookings in proportion to what each booked.

At a check where the peak is at most 80 % of the guarantee, the first time the owner
is warned by mail with the time of the cut. At the next hourly check, if it is still
under, the guarantee drops to the larger of 4 GB, 80 % of the old guarantee and the
peak, in whole shards. Every further hour of idle use cuts another 20 %. A check
that finds more use clears the warning. A reduction is not undone.

Memory above the reduced guarantee keeps running, but it is unreserved then, so it
can be stopped under pressure. The owner can also lower a running booking with
`dibs modify ID --gb GB`.

**Protection.** A booking can ask for protection with `--protect TEXT` when booked.
An admin who approves it with `dibs protected ID` makes it protected. A protected
booking is never reduced. An approval with `dibs approve ID` leaves it unprotected.
The mail says so. Only a booking that asked can be approved with protection.

## Claim length

How long a claim may run follows how well a person's past claims were used.

1. Every claim sample records how much of the time the GPU's compute was idle.
2. A person's claim waste is `2 * idle / claimed - 1` over the claim samples of the
   last 70 days, weighted by the granted GB. A sample loses half its weight every 7
   days. The waste runs from -1 (always busy) to +1 (always idle). A person with less
   than 50 weighted GB-hours has no waste, and gets the base length.
3. The busy share is `(1 - waste) / 2`. At 50 % busy the limit is the base length,
   `claim_max_s` (**setting**, 3 h). At 0 % busy it is 1 h. Between them it rises
   linearly. From 50 % to 90 % busy it rises linearly to 6 h, and stays there. The
   result is rounded down to 15 minutes.

With the default base of 3 h:

| Claim waste | Busy | Limit |
|---|---|---|
| none | | 3 h |
| 1.0 | 0 % | 1 h |
| 0.5 | 25 % | 2 h |
| 0.0 | 50 % | 3 h |
| -0.5 | 75 % | 4 h 45 min |
| -0.8 | 90 % | 6 h |

The dashboard recomputes the limits every 5 minutes and publishes them for the submit
plugin. A longer `--time` is cut to the limit. A claim cannot be extended past it
with `dibs modify`. Those constants are **fixed**: `WASTE_HALF_LIFE_S` 7 days,
`WASTE_WINDOW_S` 70 days, `WASTE_MIN_GB_HOURS` 50, `CLAIM_CAP_LOW_S` 1 h,
`CLAIM_CAP_HIGH_S` 6 h, `CLAIM_CAP_STEP_S` 15 min, `BUSY_TARGET` 0.5, `BUSY_TOP` 0.9
and `CLAIM_CAPS_EVERY_S` 300 s. Without a database every claim gets `claim_max_s`.

A claim that ends or is preempted never restarts.

## Cores and RAM

    dibs claim 16 --cpus 8 --mem 20 --for 3h    # 16 GB of the card, 8 CPUs, 20 GB RAM
    dibs claim 0 --cpus 4 --mem 8 --for 2h      # no card memory

Such a claim takes the cores and RAM from Slurm, so Slurm gives them to no other job.
Claims do not stop programs that somebody starts outside of Slurm.

**CPUs are threads.** `--cpus` counts as Slurm does, usually two threads per core. Slurm
hands out whole cores, so on a box with two threads per core `--cpus 3` gives 4 CPUs,
which are 2 cores. `--mem` without `--cpus` takes one core with it. `--cpus` without
`--mem` holds no RAM.

**Using them.** `dibs claim` prints the CPUs, like `8 CPUs (4 cores): 2-5,18-21`. A command
after `--` runs on them. Start other work with `taskset -c 2-5,18-21 CMD`, or with
`taskset -c $DIBS_CPUS CMD` after `eval "$(dibs env ID)"`. When the CPUs stay unknown for
10 s, the command does not run and the claim is cancelled. `dibs env` and `dibs wait` exit 1.

**Two jobs, one claim.** The cores are a second Slurm job in `commons` with the comment
`cpu:8 mem:20 of:ID`, where `ID` is the claim. Its terms are stored nowhere else. `of:` counts only for a claim
of the same person that has no cores yet, anything else is refused or cancelled.

- The card part starts once the cores have started. When one part has not started after
  `cores_wait_s` (**setting**, 5 minutes), the whole claim is cancelled. The mail says what
  was missing and who had it.
- While it waits, the card part is held in Slurm. When the job with its cores is gone by
  then, for example because `dibs` was killed, the card part is cancelled after the same time.
- When the card part ends for any reason, the dashboard cancels the cores in its next
  round, `loop_s` (**setting**, 30 s). Cancelling or changing the claim does both.
- A booking with a command that needs the CPUs or RAM takes them from a claim, as from any
  job in `commons`. The card part stays.

**Unused cores.** Cores that stay unused for `cores_idle_min` (**setting**, 30 minutes) go
back together with their RAM, and the owner gets mail `cores_warn_min` (**setting**, 5
minutes) ahead. The card part stays. A claim of 0 GB ends. `dibs-ram` measures the use
every 10 s (**fixed**, `CORES_EVERY_S`): the time that threads of the owner ran on the
claimed CPUs, wherever they were started. That covers programs over ssh, in the desktop
and in rootless containers.

- Cores are unused while that time stays below 5 % of the claimed CPUs, and below half a
  CPU, over the last minute (**fixed**, `CORES_UNUSED`, `CORES_UNUSED_MAX`,
  `CORES_WINDOW_S`).
- Programs that are not bound to CPUs count with the time they happen to spend there.
- Programs that ended between two readings count as far as those CPUs were busy.
- Work on those CPUs whose owner nobody can tell, like root in a container, counts as use.
- Without readings nothing goes back. When `dibs-ram` restarts, is down or cannot read the
  CPUs of a claim, the 30 minutes start again.

**Share.** With `claims_cpus_max` and `claims_mem_max_gb` (**setting**, off) the claims of
one person together hold at most that much. The limit applies to a new claim while
somebody else has a job in Slurm, or has used more than 0.1 CPUs on average over the
last 10 minutes (**fixed**, `ACTIVE_CORES`, `ACTIVE_WINDOW_S`). When nobody can tell, it
applies. Claims that already run keep what they have.

Claims of 0 GB are not in the history, and cores do not change the claim length.

## Number of claims

A person's claims share one grant, so a second claim does not raise their share. By
default there is no limit on how many claims a person has open. With `claims_open_max`
(**setting**, off) a further claim is refused once that many are running or pending.
Claims with a command count too. Bookings and batch jobs without GPU memory do not.

## Maintenance windows

An admin schedules a window of up to 7 days (**fixed**, `MAINT_MAX_S`) with a reason.
Every user is mailed. Terminals get warnings at the minutes of
`DIBS_MAINT_WARN` (**setting**, 1440 60 15 5 1 before the start).

At the start of a window logins close, everyone outside `DIBS_MAINT_EXEMPT`
(**setting**) is logged out, and running jobs are cancelled. Logins open at the end.

Claims and bookings stay clear of a window by a margin of 120 s (**fixed**,
`MAINT_MARGIN_S`):

- A claim that would start inside a window is refused. A claim that would run into
  one is cut to end before it. If under 5 minutes would remain, it is refused
  (**fixed**, `CLAIM_MIN_S`).
- A booking that would run into a window is refused, and so is its approval.
- A window scheduled over existing jobs lists them and waits for confirmation.
  With `--cancel-overlapping` the dashboard denies pending bookings, cuts claims and
  bookings that began before the window to end before it when at least a minute
  remains, and cancels the rest. Owners are mailed.
- A job that would run into a window gets a notice from the submit plugin, which says
  Slurm holds it until the window ends unless `--time` is shorter.

Windows stay in the store for 90 days after their end (**fixed**, `MAINT_KEEP_S`).
