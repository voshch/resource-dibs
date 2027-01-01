"""Accounting, admission and stop planning tests for sbin/dibs-ram on a made-up cgroup and proc tree."""

import importlib.machinery
import importlib.util
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parent.parent / "sbin" / "dibs-ram"
LOADER = importlib.machinery.SourceFileLoader("dibs_ram", str(PATH))
ram = importlib.util.module_from_spec(importlib.util.spec_from_loader("dibs_ram", LOADER))
sys.modules["dibs_ram"] = ram
LOADER.exec_module(ram)

GIB, MIB = ram.GIB, ram.MIB
T0 = time.time()
A, B, C, D = 59001, 59002, 59003, 59004
HEX = "ab" * 32


class Box:
    """A box with a cap of 102 GB, a queue and programs of whole GB."""

    def __init__(self, tmp, monkeypatch, cap=102):
        self.tmp, self.cap, self.jobs, self.progs, self.cache, self.low = tmp, cap, [], {}, {}, 0
        self.job_mem, self.headroom, self.queue_ok, self.clock = {}, True, True, 0
        (tmp / "bin").mkdir()
        squeue = tmp / "bin" / "squeue"
        squeue.write_text(f"#!/bin/sh\nexec cat {tmp}/queue.json\n")
        squeue.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp}/bin:{os.environ['PATH']}")
        (tmp / "out").mkdir()

    def user(self, uid, held=0, cache=0):
        """A user with one program of held GB, 0 for none."""
        self.cache[uid] = cache
        return self.prog(uid, held) if held else None

    def prog(self, uid, gb, exe="python3", ppid=1, cgroup="session-1.scope", comm=None, ns=None, pid=None):
        pid = pid or 100 + len(self.progs)
        self.cache.setdefault(uid, 0)
        self.progs[pid] = dict(
            uid=uid,
            size=int(gb * GIB),
            exe=exe,
            ppid=ppid,
            cgroup=cgroup,
            comm=comm or os.path.basename(exe),
            ns=ns or [pid],
        )
        return pid

    def job(self, jid, uid, comment="", mem=100, part="commons", hours=3):
        num = {"set": True, "infinite": False}
        self.cache.setdefault(uid, 0)
        self.jobs.append(
            {
                "job_id": jid,
                "user_name": str(uid),
                "partition": part,
                "job_state": ["RUNNING"],
                "comment": comment,
                "start_time": dict(num, number=int(T0)),
                "end_time": dict(num, number=int(T0 + hours * 3600)),
                "memory_per_node": dict(num, number=mem),
            }
        )

    def end(self, jid):
        self.jobs = [j for j in self.jobs if j["job_id"] != jid]

    def cg(self, path, core, current, shmem=0, low=0, limit="max"):
        d = self.tmp / "cg" / path
        d.mkdir(parents=True, exist_ok=True)
        (d / "memory.stat").write_text(
            f"anon {core - shmem}\nshmem {shmem}\nkernel 5000\nslab_reclaimable 5000\nfile 1\n"
        )
        (d / "memory.current").write_text(str(current))
        (d / "memory.min").write_text(str(low))
        (d / "memory.max").write_text(str(limit))
        (d / "cpu.stat").write_text(f"usage_usec {self.clock * 2_000_000}\nuser_usec 1\n")

    def write(self):
        for sub in ("cg", "proc"):
            os.system(f"rm -rf {self.tmp}/{sub}")
        procs = self.tmp / "proc"
        (procs / "self").mkdir(parents=True)
        (procs / "self" / "mountinfo").write_text("")
        ticks = int(self.clock * 2 * (len(self.cache) + 0.5) * ram.CLK_TCK)
        cores = "".join(f"cpu{i} 0 0 0 0 0 0 0 0\n" for i in range(32))
        (procs / "stat").write_text(f"cpu  {ticks} 0 0 {self.clock * 900} 50 0 0 0 0 0\n{cores}intr 1\n")
        (procs / "meminfo").write_text(f"MemTotal: {128 * GIB // 1024} kB\n")
        core = {u: sum(p["size"] for p in self.progs.values() if p["uid"] == u) for u in self.cache}
        total = sum(core.values())
        cached = sum(self.cache.values()) * GIB
        self.cg("user.slice", total, total + cached, limit=self.cap * GIB)
        for u, c in core.items():
            self.cg(f"user.slice/user-{u}.slice", c, c + self.cache[u] * GIB, low=self.low)
        (self.tmp / "cg/system.slice").mkdir()
        if self.headroom:
            d = self.tmp / "cg/system.slice/os-headroom.service"
            d.mkdir(parents=True)
            (d / "cgroup.procs").write_text("77\n")
        for jid, gb in self.job_mem.items():
            self.cg(f"system.slice/box_slurmstepd.scope/job_{jid}", gb * GIB, gb * GIB)
        for pid, p in self.progs.items():
            cg = self.tmp / f"cg/user.slice/user-{p['uid']}.slice" / p["cgroup"]
            cg.mkdir(parents=True, exist_ok=True)
            with open(cg / "cgroup.procs", "a") as f:
                f.write(f"{pid}\n")
            d = procs / str(pid)
            d.mkdir()
            kb = p["size"] // 1024
            ns = " ".join(map(str, p["ns"]))
            (d / "status").write_text(
                f"Name:\t{p['comm']}\nPPid:\t{p['ppid']}\nUid:\t{p['uid']} 0 0 0\nNSpid:\t{ns}\nRssAnon:\t{kb} kB\nRssShmem:\t0 kB\n"
            )
            fields = ["S", str(p["ppid"])] + ["0"] * 17 + [str(pid * 10), "0", str(p["size"] // ram.PAGE)]
            (d / "stat").write_text(f"{pid} ({p['comm']}) {' '.join(fields)}\n")
            (d / "smaps_rollup").write_text(f"0-1 ---p 0 00:00 0 [rollup]\nPss_Anon: {kb} kB\nPss_Shmem: 0 kB\n")
            (d / "cmdline").write_text(f"{p['exe']}\0")
            os.symlink(p["exe"] if "/" in p["exe"] else f"/usr/bin/{p['exe']}", d / "exe")
        (self.tmp / "queue.json").write_text(json.dumps({"jobs": self.jobs}) if self.queue_ok else "down")

    def start(self, *extra):
        t = self.tmp
        args = ["--log", "--out", f"{t}/out", "--state", f"{t}/out/state.json", "--queue-every", "2"]
        args += ["--cgroup-root", f"{t}/cg", "--proc-root", f"{t}/proc", *extra]
        a = ram.parse_args(args)
        cfg = ram.Settings(
            a.share_mb * MIB, a.margin_mb * MIB, a.claim_max_gb * GIB, a.small_claim_gb * GIB, a.free_gb * GIB, a.wait_s
        )
        self.w = ram.Watcher(a, cfg)
        return self

    def run(self, steps=1, every=2):
        for _ in range(steps):
            self.clock += 1
            self.time = getattr(self, "time", 0) + every
            self.write()
            assert self.w.step(T0 + self.time, 1000.0 + self.time)
            self.w.publish(T0 + self.time, 1000.0 + self.time)
        return self

    def events(self, *kinds):
        rows = [json.loads(line) for line in (self.tmp / "out/decisions.jsonl").read_text().splitlines()]
        return [r for r in rows if not kinds or r["event"] in kinds]

    def claims(self):
        return {c.id: c.state for c in self.w.claims}

    def state(self):
        return json.loads((self.tmp / "out/state.json").read_text())["ram"]


@pytest.fixture
def box(tmp_path, monkeypatch):
    return Box(tmp_path, monkeypatch)


# ---- the ten cases of the plan ----


def test_case_largest_loan_goes(box):
    box.user(A, 50)
    for i in range(5):
        box.user(C + i, 10)
    box.user(B)
    box.job(1, B, "mem:30")
    box.start().run(2)
    (stop,) = box.events("stop")
    assert stop["target"] == 32 * 1024 and [(s["user"], s["size"], s["loan"]) for s in stop["stops"]] == [
        (str(A), 50 * 1024, 46 * 1024)
    ]
    assert box.claims() == {1: "active"} and box.w.view.loans[str(A)] == 0


def test_case_cache_is_no_shortage(box):
    for i in range(8):
        box.user(A + i, 2, cache=8)
    box.job(1, A, "mem:40")
    box.start().run(2)
    assert not box.events("stop", "uncovered")
    (active,) = box.events("activate")
    assert active["held"] == 16 * 1024 and active["cache_to_take_back"] == 16 * 1024


def test_case_protected_cache_counts_until_the_share_is_low(box):
    box.low = 10 * GIB
    for i in range(8):
        box.user(A + i, 2, cache=8)
    box.job(1, A, "mem:40")
    box.start().run(2)
    (refused,) = box.events("refuse")
    assert refused["short"] == 12 * 1024 and refused["largest_gb"] == 28 and not any(box.w.view.loans.values())


def test_case_small_claim_within_share(box):
    for i in range(11):
        box.user(A + i, 1.5)
    box.job(1, A, "mem:1")
    box.start().run(2)
    assert box.events("admit")[0]["why"] == "share" and box.claims() == {1: "active"}


def test_case_claim_below_what_the_user_holds(box):
    box.user(A, 35)
    box.prog(A, 15)
    box.user(B, 40)
    box.job(1, A, "mem:20")
    box.start().run(2)
    (admit,) = box.events("admit")
    assert (admit["holds"], admit["left_for_new"]) == (50 * 1024, 0)
    assert box.claims() == {1: "active"} and not box.events("stop") and box.w.view.loans[str(A)] == 30 * GIB


def test_case_second_program_needs_a_claim_of_the_total(box):
    kept = box.user(A, 25)
    big = box.user(B, 60)
    box.job(1, A, "mem:40")
    box.start().run(2)
    (stop,) = box.events("stop")
    assert stop["target"] == 2 * 1024 and [s["root"] for s in stop["stops"]] == [big] != [kept]
    assert box.w.view.unused == 15 * GIB and box.w.view.loans[str(A)] == 0


def test_case_two_claims_in_one_second(box):
    first, second = box.user(A, 25), box.prog(A, 20)
    box.user(D, 9)
    box.user(D + 1, 9)
    box.job(1, B, "mem:30")
    box.job(2, C, "mem:30")
    box.start().run(3)
    (stop,) = box.events("stop")
    assert (stop["claim"], stop["target"]) == (2, 25 * 1024)
    assert [s["root"] for s in stop["stops"]] == [first] != [second]
    assert box.claims() == {1: "active", 2: "active"}


def test_case_tiny_shortage_costs_a_small_program(box):
    for gb in (30, 12, 0.5, 0.06, 0.04):
        box.prog(A, gb)
    box.user(C, 25.5)
    box.job(1, B, "mem:30")
    box.start().run(2)
    (stop,) = box.events("stop")
    assert stop["target"] == 102 and [s["size"] for s in stop["stops"]] == [512]


def test_case_small_unit_is_measured_before_it_goes(box):
    for gb in (*[2] * 20, 0.5):
        box.prog(A, gb)
    box.user(C, 27.6)
    box.job(1, B, "mem:30")
    box.start().run(2)
    (stop,) = box.events("stop")
    assert [(s["size"], s["exact"]) for s in stop["stops"]] == [(512, True)]


def test_case_editor_of_a_small_user_comes_last(box):
    first, second = box.prog(A, 14), box.prog(A, 10)
    editor = box.prog(C, 5, comm="node")
    for i in range(15):
        box.user(D + i, 3.9)
    box.job(1, B, "mem:30")
    box.start().run(2)
    (stop,) = box.events("stop")
    assert box.w.reading.slices[str(C)].core == 5 * GIB
    assert [s["root"] for s in stop["stops"]] == [first, second] and editor not in (first, second)


def test_editor_goes_only_when_the_larger_excess_is_used_up():
    def unit(user, n):
        return ram.Unit(f"{user}{n}", "program", user, n, size=n)

    units = [unit("a", 14), unit("a", 10), unit("editor", 5)]
    loans, above = {"a": 20, "editor": 1}, {"a": 24, "editor": 5}
    assert [u.key for u in ram.plan_stops(units, loans, above, 20)[0]] == ["a14", "a10"]
    assert [u.key for u in ram.plan_stops(units, loans, above, 25)[0]] == ["a14", "a10", "editor5"]


def test_two_users_cannot_claim_the_whole_box(box):
    box.job(1, A, "mem:40")
    box.job(2, B, "mem:40")
    box.job(3, B, "mem:34")
    for i in range(4):
        box.job(4 + i, C + i, "mem:8")
    box.start().run(2)
    refused = {e["claim"]: e["largest_gb"] for e in box.events("refuse")}
    assert refused == {2: 34, 7: 0} and sum(c.size for c in box.w.claims if c.state == "active") == 98 * GIB


def test_case_claim_that_never_fits_ends(box):
    box.prog(A, 45, exe="bash")
    box.user(D, 9)
    box.user(D + 1, 9)
    box.job(1, B, "mem:30")
    box.job(2, C, "mem:30")
    box.start().run(3)
    assert box.claims() == {1: "active", 2: "waiting"} and box.events("uncovered")[0]["by"] == "programs"
    waiting = box.state()["claims"][1]
    assert (waiting["state"], waiting["short_mib"]) == ("waiting", 25 * 1024) and waiting["wait_until"] > T0 + 600
    box.run(40, every=16)
    assert box.claims() == {1: "active", 2: "expired"} and not box.events("stop")
    assert len(box.events("uncovered")) < 20


def test_case_supervisor_and_workers_are_one(box):
    top = box.prog(A, 0.1)
    for _ in range(40):
        box.prog(A, 1, ppid=top)
    box.user(B)
    box.user(C, 40)
    box.job(1, B, "mem:30")
    box.start().run(2)
    (s,) = box.events("stop")[0]["stops"]
    assert (s["root"], s["processes"], s["size"]) == (top, 41, 41062)


def test_case_restart_keeps_claim_and_use(box):
    box.user(A, 15)
    box.job(1, A, "mem:20")
    box.start().run(2)
    box.prog(A, 12)
    box.run()
    assert box.w.claims[0].used == 20 * GIB and box.w.view.loans[str(A)] == 7 * GIB
    box.start().run()
    assert box.w.claims[0].used == 20 * GIB and box.claims() == {1: "active"} and len(box.events("admit")) == 1


def test_case_large_batch_job(box):
    box.user(A, 1)
    box.job(1, A, "mem:100", mem=100 * 1024)
    box.job(2, B, "", mem=100 * 1024)
    box.job_mem = {2: 60}
    box.start().run(2)
    assert box.events("refuse")[0]["why"] == "over the limit per user"
    assert box.w.view.loans[str(B)] == 56 * GIB
    box.cap = 62
    box.user(D, 30)
    box.job(3, C, "mem:40")
    box.start("--free-gb", "0").run(2)
    assert box.events("stop")[0]["stops"][0]["kind"] == "job" and box.claims()[3] == "active"


def test_case_files_are_no_loan():
    r = ram.Reading(128 * GIB, 102 * GIB, 0, {"a": ram.Mem(32 * GIB, 32 * GIB, 0, 30 * GIB)}, 0, True)
    v = ram.view_of(r, r.cap, {"a": 30 * GIB}, {}, [], {}, ram.Settings())
    assert v.loans["a"] == 0 and v.claimable == (98 - 32) * GIB


def test_case_longer_work_extends_in_place(box):
    box.user(A, 1)
    box.job(1, A, "mem:40", hours=10)
    box.start().run(2)
    box.jobs[0]["end_time"]["number"] += 7200
    box.run()
    assert box.claims() == {1: "active"} and box.w.claims[0].end == int(T0 + 12 * 3600)
    assert len(box.events("admit")) == 1


# ---- comments, accounting ----


def test_comment_grammar():
    good = {"mem:40": (40, None, None), "mem:40 gpu:20": (40, 20, None), "mem:40 gpu:20@1": (40, 20, 1)}
    good |= {"gpu:20": (None, 20, None), "gpu:20@0": (None, 20, 0)}
    for text, want in good.items():
        assert ram.parse_comment(text) == want
    for text in (
        "",
        "mem:0",
        "mem:-1",
        "mem:4O",
        "gpu:2 mem:4",
        "mem:4  gpu:2",
        "mem:4\n",
        "mem:4 x",
        "mem:\u0664",
        "xmem:4",
    ):
        assert ram.parse_comment(text) is None


def test_allowed_is_the_larger_of_share_and_claims():
    def view(held, *sizes):
        r = ram.Reading(128, 100, 0, {"a": ram.Mem(held, held, 0, 0)}, 0, True)
        claims = [ram.Claim(i, "a", n) for i, n in enumerate(sizes)]
        v = ram.view_of(r, 100, {}, {}, claims, {}, ram.Settings(share=10, margin=4))
        return v.loans["a"], v.unused

    assert [view(8), view(15), view(8, 5), view(3, 5)] == [(0, 0), (5, 0), (0, 0), (0, 2)]
    assert [view(8, 20), view(20, 20), view(35, 20), view(35, 20, 10)] == [(0, 12), (0, 0), (15, 0), (5, 0)]


def test_use_is_split_over_claims_oldest_first(box):
    box.user(A, 15)
    box.job(1, A, "mem:10")
    box.start().run(2)
    box.job(2, A, "mem:10")
    box.run(2)
    assert [c.used // GIB for c in box.w.claims] == [10, 5] and box.w.view.unused == 5 * GIB


def test_stops_free_only_what_lies_above_the_claims():
    units = [ram.Unit(u, "program", u, 1, size=n) for u, n in (("a", 45), ("b", 8))]
    picks, freed = ram.plan_stops(units, {"a": 10, "b": 8}, {"a": 10, "b": 18}, 12)
    assert ([u.key for u in picks], freed) == (["a", "b"], 18)


def test_batch_claim_counts_its_own_job(box):
    box.user(A, 1)
    box.job(1, A, "mem:20", mem=20 * 1024)
    box.job_mem = {1: 5}
    box.start().run(3)
    assert box.claims() == {1: "active"} and box.w.view.unused == 14 * GIB and box.w.view.loans[str(A)] == 0


def test_admission_limits(box):
    box.user(A, 1)
    for i, n in enumerate((40, 28, 8)):
        box.job(i + 1, A + i, f"mem:{n}")
    box.job(9, D, "mem:11")
    box.user(D, 20)
    box.job(10, A, "mem:1")
    box.start().run(2)
    assert box.claims() == {1: "active", 2: "active", 3: "active", 9: "refused", 10: "refused"}
    refused = {e["claim"]: (e["why"], e["largest_gb"]) for e in box.events("refuse")}
    assert refused == {9: ("large claims leave 24 GB for the small ones", 8), 10: ("over the limit per user", 0)}


# ---- while a claim runs ----


def test_fallen_cap_stops_nothing_grown_loans_do(box):
    old = box.user(A, 30)
    box.user(B, 5)
    box.job(1, B, "mem:30")
    box.start().run(2)
    box.cap = 60
    box.run(5)
    assert not box.events("stop") and len(box.events("leave")) == 1
    box.cap = 102
    box.run()
    grown = box.prog(A, 40)
    box.run()
    (stop,) = box.events("stop")
    assert stop["target"] == 2 * 1024 and stop["stops"][0]["root"] == old != grown


def test_planned_stops_count_once_until_they_exit(box):
    big = box.user(A, 50)
    box.user(C, 45)
    box.user(B)
    box.job(1, B, "mem:30")
    box.start().run(2)
    assert box.w.gone == {str(A): 50 * GIB} and box.state()["held_mib"] == 95 * 1024
    box.run(5)
    assert len(box.events("stop")) == 1
    del box.progs[big]
    box.run()
    assert box.w.gone == {} and box.w.keep["gone"] == [] and len(box.events("stop")) == 1


def test_no_decision_without_headroom_or_queue(box):
    box.user(A, 50)
    box.user(C, 45)
    box.job(1, B, "mem:30")
    box.headroom = False
    box.start().run(3)
    assert not box.events("stop", "activate") and box.events("hold")[0]["why"] == "os-headroom is not running"
    box.headroom = True
    box.queue_ok = False
    box.run(12)
    assert box.events("hold")[1]["why"] == "the queue is stale" and box.claims()[1] == "active"
    box.job(2, D, "mem:1")
    box.run()
    assert 2 not in box.claims()


def test_idle_claims_by_both_rules(box):
    box.user(A, 0.5)
    box.user(B, 5)
    box.user(C, 5)
    box.user(D, 20)
    for i in range(3):
        box.job(1 + i, A + i, "mem:20")
    box.job(4, D, "mem:20")
    box.job(5, D + 1, "mem:8 gpu:4")
    box.start().run(2)
    box.prog(C, 8)
    box.run(8, every=200)
    assert not box.events("would end idle")
    box.run(2, every=200)
    assert {(e["claim"], e["rule"]) for e in box.events("would end idle")} == {
        (1, "held"),
        (1, "growth"),
        (2, "growth"),
    }
    box.end(2)
    box.run()
    assert box.events("end")[0]["would_end_idle"] == ["growth"] and len(box.events("would end idle")) == 3


# ---- programs ----


def units(box, uid=A):
    box.start().run()
    return {u.root: u for u in box.w.scan({str(uid)})}


def test_shell_inside_an_editor_starts_its_own_unit(box):
    editor = box.prog(A, 2)
    shell = box.prog(A, 0, exe="bash", ppid=editor)
    train = box.prog(A, 5, ppid=shell)
    found = units(box)
    assert set(found) == {editor, train} and [p.pid for p in found[editor].procs] == [editor]


@pytest.mark.parametrize("init_gb", [0.01, 30])
def test_container_survives_unless_its_init_is_the_work(box, init_gb):
    conmon = box.prog(A, 0, exe="bash", cgroup="session-1.scope")
    path = f"user@59001.service/app.slice/{HEX}"
    init = box.prog(A, init_gb, ppid=conmon, cgroup=path, ns=[500, 1])
    child = box.prog(A, 4, ppid=init, cgroup=path, ns=[501, 7])
    shell = box.prog(A, 3, ppid=conmon, cgroup=path, ns=[502, 8])
    found = units(box)
    if init_gb > 1:
        assert set(found) == {init} and len(found[init].procs) == 3 and found[init].kind == "container"
    else:
        assert set(found) == {child, shell}


def test_service_run_by_a_shell_is_one_unit(box):
    path = "user@59001.service/app.slice/train.service"
    main = box.prog(A, 0, exe="bash", ppid=90, cgroup=path)
    box.prog(A, 5, ppid=main, cgroup=path)
    (unit,) = units(box).values()
    assert (unit.kind, unit.root, len(unit.procs)) == ("service", main, 2)


def test_name_alone_spares_nothing(box, tmp_path):
    fake = tmp_path / "tmux"
    fake.write_text("")
    pid = box.prog(A, 20, exe=str(fake), comm="tmux")
    assert set(units(box)) == {pid}


def test_dibs_scope_goes_last(box):
    kept = box.prog(A, 30, cgroup="user@59001.service/app.slice/dibs-7.scope")
    first = box.prog(A, 20)
    box.user(C, 40)
    box.job(1, B, "mem:20")
    box.start().run(2)
    assert [s["root"] for s in box.events("stop")[0]["stops"]] == [first] != [kept]


def test_size_counts_shared_memory_without_a_file():
    text = "".join(
        f"7f00-7f01 rw-s 00000000 {dev} 5   {name}\nPss: {pss} kB\nAnonymous: 0 kB\n"
        for dev, name, pss in [
            ("00:01", "/memfd:x (deleted)", 100),
            ("00:1c", "/dev/shm/gone (deleted)", 20),
            ("00:1c", "/dev/shm/there", 500),
            ("00:01", "/SYSV00000000 (deleted)", 500),
            ("103:02", "/home/a/lib.so (deleted)", 500),
        ]
    )
    assert ram.deleted_shmem(text) == 120 * 1024


def test_unneeded_stops_are_dropped():
    def unit(user, n):
        return ram.Unit(f"{user}{n}", "program", user, n, size=n)

    picks, freed = ram.plan_stops(
        [unit("a", 5), unit("a", 4), unit("b", 30)], {"a": 40, "b": 38}, {"a": 50, "b": 48}, 30
    )
    assert ([u.key for u in picks], freed) == (["b30"], 30)


def test_hanging_read_is_left_behind():
    gate = threading.Event()
    began = time.monotonic()
    out = ram.Reader().each(lambda x: gate.wait() if x == 1 else x, [0, 1, 2], timeout=0.2)
    gate.set()
    assert (out[0], type(out[1]), out[2]) == (0, TimeoutError, 2) and time.monotonic() - began < 2


# ---- files ----


def test_sample_says_what_everyone_holds(box):
    box.low = 10 * GIB
    box.user(A, 3, cache=20)
    box.user(B, 15)
    box.job(1, A, "mem:5")
    box.start().run(2)
    box.w.sample(T0, 1000.0)
    line = json.loads((box.tmp / "out/usage.jsonl").read_text())
    assert line["users"][str(A)] == {"held": 10240, "core": 3072, "files": 0, "jobs": 0, "claims": 5120}
    want = dict(cap=102 * 1024, margin=4096, held=25 * 1024, unused=0, free=73 * 1024, rest=0)
    assert line["box"] == want


def test_state_has_every_field_of_the_page(box):
    box.user(A, 50)
    box.user(C, 45)
    box.job(1, B, "mem:30 gpu:20")
    box.start().run(3)
    r = box.state()
    totals = "mode total_mib cap_mib margin_mib share_mib held_mib unused_mib free_mib loans_mib claimable_mib users claims stops"
    assert set(r) == set(totals.split()) and r["mode"] == "log"
    assert set(r["users"][str(A)]) == {"held_mib", "used_mib", "claims_mib", "loan_mib", "files_mib"}
    (claim,) = r["claims"]
    fields = "id user state size_mib used_mib gpu_mib short_mib start end wait_until"
    assert set(claim) == set(fields.split()) and (claim["state"], claim["gpu_mib"]) == ("trial", 20480)
    stop = "ts user program size_mib claim claimant claim_mib held_mib loan_mib result"
    assert set(r["stops"][0]) == set(stop.split()) and r["stops"][0]["result"] == "planned"


def test_cpu_block_of_the_page(box):
    box.user(A, 1)
    box.user(B, 1)
    box.start().run()
    assert "cpu" not in json.loads((box.tmp / "out/state.json").read_text())
    box.run(8)
    cpu = json.loads((box.tmp / "out/state.json").read_text())["cpu"]
    one = {"used_milli": 1000}
    assert cpu == dict(
        mode="log",
        total_milli=32000,
        pool_milli=32000,
        system_milli=500,
        used_milli=2500,
        users={str(A): one, str(B): one},
    )
    assert box.w.cpus[-1][0] - box.w.cpus[0][0] <= ram.CPU_WINDOW_S + 6


@pytest.mark.parametrize("text, want", [("1-31\n", 31), ("0-3,8,10-11\n", 7), ("5\n", 1), ("\n", None), ("x", None)])
def test_cores_of_the_users(tmp_path, text, want):
    assert ram.read_pool(tmp_path, "user.slice") is None
    (tmp_path / "user.slice").mkdir()
    (tmp_path / "user.slice/cpuset.cpus.effective").write_text(text)
    assert ram.read_pool(tmp_path, "user.slice") == want
    block = ram.cpu_block((0, {}, 0, 32), (10, {}, 0, 32), want)
    assert (block["total_milli"], block["pool_milli"]) == (32000, (want or 32) * 1000)


def test_cpu_of_users_that_come_and_go():
    block = ram.cpu_block(
        (0, {"a": 5_000_000, "gone": 9_000_000}, 0, 4), (10, {"a": 15_000_000, "new": 5_000_000}, 14, 4)
    )
    assert block["users"] == {"a": {"used_milli": 1000}, "new": {"used_milli": 500}}
    assert (block["used_milli"], block["system_milli"]) == (1500, 0)


def test_unreadable_cpu_keeps_the_ram_block(box):
    box.user(A, 1)
    box.start().run()
    box.write()
    (box.tmp / "proc/stat").unlink()
    doc = box.w.state_doc(T0, 1010.0)
    assert "cpu" not in doc and doc["ram"]["users"][str(A)]["held_mib"] == 1024


def test_usage_per_claim_and_cores(box):
    box.user(A, 10)
    box.job(1, A, "mem:20")
    box.start().run(2)
    box.w.sample(T0, 1000.0)
    box.prog(A, 8)
    box.run()
    box.w.sample(T0 + 2, 1002.0)
    box.end(1)
    box.run()
    lines = [json.loads(x) for x in (box.tmp / "out/usage.jsonl").read_text().splitlines()]
    assert [x["claims"][0]["used"] for x in lines] == [10240, 18432] and lines[1]["cores"] == {str(A): 1.0}
    (end,) = box.events("end")
    assert (end["average"], end["peak"], end["idle_share"], end["samples"]) == (14336, 18432, 0.0, 2)


@pytest.mark.parametrize("text", ["", "[]", '{"version": 9}', '{"version": 1, "boot": "x"}'])
def test_broken_kept_state_starts_fresh(box, text):
    (box.tmp / "out/persist.json").write_text(text)
    box.user(A, 1)
    box.start().run()
    assert box.w.claims == [] and box.events("start")[0]["fresh"]


class Cpus:
    """A proc and cgroup tree of 8 CPUs, driven by who runs where for a while."""

    def __init__(self, tmp):
        self.tmp, self.busy, self.threads, self.slices, self.mono = tmp, [0] * 8, {}, {A: 0, B: 0}, 0
        self.use = ram.CpuUse(f"{tmp}/cg", f"{tmp}/proc", "user.slice")

    def round(self, cpus="2-5", hidden=None, seconds=10, **work):
        """One reading after work, {name: (uid, cgroup, cpu, seconds of CPU)} per thread. hidden is (uid, cpu, seconds)."""
        for name, (uid, cgroup, cpu, used) in work.items():
            old = self.threads.get(name, (0, 0, 0, 0))[3]
            self.threads[name] = (uid, cgroup, cpu, old + int(used * ram.CLK_TCK))
            self.busy[cpu] += int(used * ram.CLK_TCK)
            if "user.slice" in cgroup:
                self.slices[int(ram.SLICE_RE.search(cgroup).group(1))] += used
        if hidden:
            self.slices[hidden[0]] += hidden[2]
            self.busy[hidden[1]] += int(hidden[2] * ram.CLK_TCK)
        proc = self.tmp / "proc"
        proc.mkdir(exist_ok=True)
        (proc / "stat").write_text("cpu  0\n" + "".join(f"cpu{i} {t} 0 0 9 0 0 0 0\n" for i, t in enumerate(self.busy)))
        for pid, (uid, cgroup, cpu, ticks) in enumerate(self.threads.values(), 100):
            d = proc / str(pid) / "task" / str(pid)
            d.mkdir(parents=True, exist_ok=True)
            f = ["S"] + ["0"] * 10 + [str(ticks), "0"] + ["0"] * 6 + ["5"] + ["0"] * 16 + [str(cpu)]
            for path in (d, proc / str(pid)):
                (path / "stat").write_text(f"{pid} (a b) c) {' '.join(f)}\n")
            (proc / str(pid) / "status").write_text(f"Name:\tx\nUid:\t{uid} {uid} {uid} {uid}\n")
            (proc / str(pid) / "cgroup").write_text(f"0::/{cgroup}\n")
        for uid, used in self.slices.items():
            d = self.tmp / f"cg/user.slice/user-{uid}.slice"
            d.mkdir(parents=True, exist_ok=True)
            (d / "cpu.stat").write_text(f"usage_usec {int(used * 1e6)}\n")
        self.mono += seconds
        claimed = None if cpus is None else ram.cpu_numbers(cpus)
        return self.use.look({7: (str(A), claimed)}, 1000.0 + self.mono, self.mono)[7]


def session(uid):
    return f"user.slice/user-{uid}.slice/session-1.scope"


def test_unused_cores_count_from_the_first_quiet_reading(tmp_path):
    box = Cpus(tmp_path)
    assert box.round() is None
    assert box.round() == 1010
    assert box.round(mate=(B, session(B), 3, 9)) == 1010
    assert box.round(elsewhere=(A, session(A), 1, 9)) == 1010


def test_work_of_the_owner_anywhere_keeps_the_cores(tmp_path):
    for i, (uid, cgroup) in enumerate(
        [
            (A, session(A)),
            (0, session(A)),
            (A, "system.slice/docker-1.scope"),
            (0, f"system.slice/docker-{HEX}.scope"),
        ]
    ):
        (tmp_path / str(i)).mkdir()
        box = Cpus(tmp_path / str(i))
        box.round()
        assert box.round() is not None
        assert box.round(job=(uid, cgroup, 4, 9)) is None, (uid, cgroup)


def test_programs_that_ended_between_readings_count_where_cpus_were_busy(tmp_path):
    box = Cpus(tmp_path)
    box.round()
    assert box.round(hidden=(A, 1, 9)) is not None
    assert box.round(hidden=(A, 3, 9)) is None


def test_missing_data_starts_the_count_again(tmp_path):
    box = Cpus(tmp_path)
    box.round()
    assert box.round() == 1010
    assert box.round(cpus=None) is None
    assert box.round() == 1030
    assert box.round(seconds=60) is None
    assert box.round() == 1100


def test_comment_of_claimed_cores():
    assert ram.parse_cores("cpu:8 mem:20 of:12") == (20, 12)
    assert ram.parse_cores("cpu:8") == (None, None)
    for text in ("cpu:0", "mem:20", "cpu:8 of:1 mem:2", "cpu:8\n"):
        assert ram.parse_cores(text) is None, text


def test_cores_without_a_readable_cpuset_are_never_unused(box):
    box.user(A, 2)
    box.start().job(6, A, "gpu:4@0")
    box.job(7, A, "cpu:4 mem:8 of:6")
    box.jobs[-1]["cpus"] = {"set": True, "infinite": False, "number": 4}
    box.run(12, every=5)
    state = json.loads((box.tmp / "out" / "state.json").read_text())
    assert state["cores"] == [{"job": 7, "idle_since": None}]
    assert [c["id"] for c in state["ram"]["claims"]] == [6]


def test_claimed_cpus_in_the_cpu_block():
    block = ram.cpu_block((0, {}, 0, 32), (10, {"amy": 30_000_000, "bob": 10_000_000}, 40, 32), 30)
    rows = [
        ram.Row(8, "amy", "commons", 20, None, None, 1, 2, cpus=8, of=7),
        ram.Row(9, "zoe", "commons", None, None, None, 1, 2, cpus=4),
    ]
    out = ram.add_cpu_claims(block, rows)
    assert [(c["id"], c["user"], c["size_milli"]) for c in out["claims"]] == [(7, "amy", 8000), (9, "zoe", 4000)]
    assert out["users"] == {
        "amy": {"used_milli": 3000, "claims_milli": 8000},
        "bob": {"used_milli": 1000},
        "zoe": {"used_milli": 0, "claims_milli": 4000},
    }
    assert out["unused_milli"] == 9000


def test_one_busy_thread_keeps_a_large_claim(tmp_path):
    box = Cpus(tmp_path)
    box.round(cpus="0-7")
    assert box.round(cpus="0-7") == 1010
    assert box.round(cpus="0-7", job=(A, session(A), 4, 10)) is None


def test_of_counts_only_for_the_owner_of_the_claim():
    job = {"partition": "commons", "job_state": ["RUNNING"], "cpus": {"set": True, "number": 2}}
    card = {"job_id": 7, "user_name": "amy", "comment": "gpu:16@0", "partition": "commons", "job_state": ["PENDING"]}
    mine, forged = (dict(job, job_id=i, user_name=u, comment="cpu:2 of:7") for i, u in ((8, "amy"), (9, "bob")))
    assert [(r.id, r.of) for r in ram.parse_squeue(json.dumps({"jobs": [card, mine, forged]}))] == [(8, 7), (9, None)]


def test_ram_that_slurm_holds_is_active_at_any_size(box):
    box.user(A, 2)
    box.start().job(7, A, "cpu:4 mem:60")
    box.run(3)
    [claim] = json.loads((box.tmp / "out/state.json").read_text())["ram"]["claims"]
    assert (claim["id"], claim["state"], claim["size_mib"]) == (7, "active", 60 * 1024)
