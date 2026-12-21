"""Tests for dibs-metrics, dibs-beat and dibs-beat-recv on real file trees, sockets and processes.

Run with pytest or directly: python3 test/metrics.py
"""

import datetime as dt
import http.server
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

SBIN = Path(__file__).resolve().parent.parent / "sbin"
MIB = 1024 * 1024


def load(name, path):
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


sm = load("dibs_metrics", SBIN / "dibs-metrics")
beat = load("dibs_beat", SBIN / "dibs-beat")
RECV = SBIN / "dibs-beat-recv"
UID = os.getuid()


def tmp_path():
    return Path(tempfile.mkdtemp(prefix="dibs-metrics-test-"))


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def make_cgroup(path, anon=0, file=0, shmem=0, swap=0, cpu_usec=0, stall=0, pressure=True):
    write(path / "memory.stat", f"anon {anon}\nfile {file}\nshmem {shmem}\nkernel 1\n")
    write(path / "memory.swap.current", f"{swap}\n")
    write(path / "cpu.stat", f"usage_usec {cpu_usec}\nuser_usec 1\nsystem_usec 2\n")
    if pressure:
        write(
            path / "memory.pressure",
            f"some avg10=0.00 avg60=0.00 avg300=0.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total={stall}\n",
        )


def make_proc(proc, pid, comm, cmdline, rss_pages, ticks=(100, 50), start=1000):
    base = proc / str(pid)
    write(base / "statm", f"1000 {rss_pages} 10 1 0 1 0\n")
    fields = [
        "S",
        "1",
        "1",
        "1",
        "0",
        "-1",
        "0",
        "0",
        "0",
        "0",
        "0",
        str(ticks[0]),
        str(ticks[1]),
        "0",
        "0",
        "20",
        "0",
        "1",
        "0",
        str(start),
        "0",
        "0",
    ]
    write(base / "stat", f"{pid} ({comm}) " + " ".join(fields) + "\n")
    (base / "cmdline").write_bytes(b"\0".join(a.encode() for a in cmdline) + b"\0")


def entry(uid=1, key="k", anon=0, file=0, shmem=0, swap=0, cpu=0, stall=0):
    return sm.Entry(uid, key, anon, file, shmem, swap, cpu, stall)


def test_slice_parsing_survives_a_vanished_file():
    root, proc = tmp_path(), tmp_path()
    make_cgroup(
        root / "user.slice/user-1000.slice", anon=5 * MIB, file=2 * MIB, swap=MIB, cpu_usec=7, stall=9, pressure=False
    )
    (root / "user.slice/user-1001.slice").mkdir()
    (root / "user.slice/user-1002.slice").mkdir()
    write(root / "user.slice/user-1002.slice/memory.stat", "anon 1\nfile 2\n")
    (root / "user.slice/user-1002.slice/memory.swap.current").unlink(missing_ok=True)
    entries = {e.uid: e for e in sm.read_entries(str(root), str(proc))}
    assert set(entries) == {1000, 1002}
    assert entries[1000].anon == 5 * MIB and entries[1000].file == 2 * MIB and entries[1000].swap == MIB
    assert entries[1000].cpu_usec == 7 and entries[1000].stall_usec == 0
    assert entries[1002].swap == 0 and entries[1002].cpu_usec == 0


REPQUOTA_CSV = """User,BlockStatus,FileStatus,BlockUsed,BlockSoftLimit,BlockHardLimit,BlockGrace,FileUsed,FileSoftLimit,FileHardLimit,FileGrace
#0,ok,ok,2124,0,0,,13,0,0,
#10001,ok,ok,1592075268,0,0,,7021573,0,0,
#10002,ok,ok,257056720,419430400,629145600,,1449915,0,0,
#1234,ok,ok,1024,0,0,,1,0,0,
#64030,ok,ok,2048,0,0,,3,0,0,
#100000,ok,ok,1048576,0,0,,9,0,0,
#232071,ok,ok,2097152,0,0,,5,0,0,
#500000,ok,ok,3072,0,0,,1,0,0,
"""


def test_parse_repquota_reads_numeric_ids_and_skips_the_header_and_junk():
    assert sm.parse_repquota(REPQUOTA_CSV + "broken,line\n")[10002] == (257056720, 419430400)
    assert sm.parse_repquota(REPQUOTA_CSV)[0] == (2124, 0)
    assert sm.parse_repquota("") == {}


def test_parse_subuid_keeps_ranges_and_skips_malformed_lines():
    assert sm.parse_subuid("alice:100000:65536\n\nbroken\nwalt:231072:65536\n") == [
        (100000, 65536, "alice"),
        (231072, 65536, "walt"),
    ]


def test_disk_rows_put_subuid_files_under_their_owner_and_the_rest_under_system():
    names = {10001: "walt", 10002: "alice"}
    subuids = [(100000, 65536, "alice"), (231072, 65536, "walt")]
    rows = sm.disk_rows("t", "/home", sm.parse_repquota(REPQUOTA_CSV), subuids, lambda uid: names.get(uid, str(uid)))
    assert rows == [
        ("t", "alice", "/home", 257056720 // 1024, 1024, 409600),
        ("t", "system", "/home", (2124 + 1024 + 2048 + 3072) // 1024, 0, 0),
        ("t", "walt", "/home", 1592075268 // 1024, 2048, 0),
    ]


def test_slurm_job_skips_its_root_slurmstepd_when_finding_the_owner():
    root, proc = tmp_path(), tmp_path()
    job = root / "system.slice/box1_slurmstepd.scope/job_7"
    make_cgroup(job, anon=50)
    write(job / "cgroup.procs", "")
    write(job / "step_a/slurm/cgroup.procs", "1\n")
    write(job / "step_b/user/task_0/cgroup.procs", "4242\n")
    (proc / "1").symlink_to("/proc/1")
    (proc / "4242").mkdir(parents=True)
    assert [e.uid for e in sm.read_entries(str(root), str(proc))] == [UID]


def test_cgroup_missing_from_the_previous_sample_adds_no_lifetime_cpu():
    entry = sm.Entry(UID, "/cg/a", 0, 0, 0, 0, 5_000_000_000, 7_000_000)
    acc = sm.Rollup(0)
    acc.add([entry], {"/cg/other": (0, 0)}, 10)
    assert acc.users[UID]["cpu"] == [0] and acc.users[UID]["stall"] == 0


def test_slurm_job_counts_toward_the_owner_found_through_a_descendant_pid():
    root, proc = tmp_path(), tmp_path()
    make_cgroup(root / f"user.slice/user-{UID}.slice", anon=100)
    job = root / "system.slice/box1_slurmstepd.scope/job_42"
    make_cgroup(job, anon=50, cpu_usec=1000)
    write(job / "cgroup.procs", "")
    write(job / "step_0/user/task_0/cgroup.procs", "4242\n")
    write(job / "step_batch/cgroup.procs", "")
    (proc / "4242").mkdir(parents=True)
    gone = root / "system.slice/box1_slurmstepd.scope/job_43"
    make_cgroup(gone, anon=999)
    write(gone / "step_0/cgroup.procs", "5555\n")
    entries = sm.read_entries(str(root), str(proc))
    assert sorted((e.uid, e.anon) for e in entries) == [(UID, 50), (UID, 100)]
    acc = sm.Rollup(0)
    acc.add(entries, None, 0)
    assert acc.users[UID]["anon"] == [150]


def test_cpu_millicores_come_from_usage_deltas():
    acc = sm.Rollup(0)
    acc.add([entry(cpu=1_000_000)], None, 0)
    acc.add([entry(cpu=3_000_000)], sm.keyed_totals([entry(cpu=1_000_000)]), 10)
    assert acc.users[1]["cpu"] == [200]


def test_negative_cpu_delta_of_a_recreated_slice_counts_as_zero():
    acc = sm.Rollup(0)
    acc.add([entry(cpu=500)], sm.keyed_totals([entry(cpu=9_000_000)]), 10)
    assert acc.users[1]["cpu"] == [0]
    assert acc.users[1]["stall"] == 0


def test_rollup_row_has_average_and_maximum():
    acc = sm.Rollup(1_700_000_100)
    prev = None
    totals = [(100, 10, 0, 0, 0), (300, 30, 200, 4_000_000, 20_000), (200, 20, 100, 6_000_000, 50_000)]
    for i, (anon, file, swap, cpu, stall) in enumerate(totals):
        e = entry(anon=anon * MIB, file=file * MIB, swap=swap * MIB, cpu=cpu, stall=stall)
        acc.add([e], prev, 10 if prev else 0)
        prev = sm.keyed_totals([e])
    (row,) = acc.rows(lambda uid: "alice")
    ts, user, anon_avg, anon_max, file_avg, swap_avg, swap_max, cpu_avg, cpu_max, stall, _, _ = row
    assert ts == dt.datetime(2023, 11, 14, 22, 15, 0) and user == "alice"
    assert (anon_avg, anon_max, file_avg, swap_avg, swap_max) == (200, 300, 20, 100, 200)
    assert cpu_max == 400 and cpu_avg == round((400 + 200) / 2)
    assert stall == 50


def test_rollup_row_has_shared_memory_and_the_peak_of_both_together():
    root, proc = tmp_path(), tmp_path()
    acc = sm.Rollup(0)
    for anon, shmem in ((300, 10), (100, 250)):
        make_cgroup(root / f"user.slice/user-{UID}.slice", anon=anon * MIB, file=400 * MIB, shmem=shmem * MIB)
        acc.add(sm.read_entries(str(root), str(proc)), None, 0)
    (row,) = acc.rows()
    assert row[-2:] == (130, 350)
    assert sm.INSERT_SQL["user_usage"].count("%s") == len(row)


def test_user_absent_from_some_samples_averages_over_all_of_them():
    acc = sm.Rollup(0)
    acc.add([entry(uid=1, anon=300 * MIB), entry(uid=2, anon=60 * MIB)], None, 0)
    acc.add([entry(uid=1, anon=300 * MIB)], None, 0)
    rows = {r[1]: r for r in acc.rows(lambda uid: f"u{uid}")}
    assert rows["u2"][2] == 30 and rows["u2"][3] == 60


def test_bucket_boundaries_follow_the_wall_clock():
    assert sm.bucket_start(1_700_000_099, 5) == 1_699_999_800
    assert sm.bucket_start(1_700_000_100, 5) == 1_700_000_100
    assert sm.bucket_start(1_700_000_399.9, 5) == 1_700_000_100
    assert sm.bucket_start(1_700_000_400, 5) == 1_700_000_400


def test_stat_parsing_splits_after_the_last_paren():
    comm, rest = sm.parse_stat("77 (a) b) S 1 2 3\n")
    assert comm == "a) b" and rest == ["S", "1", "2", "3"]


def test_script_name_of_interpreters_and_plain_commands():
    n = sm.script_name
    assert n("python3", b"/usr/bin/python3\0-m\0pkg\0--token=secret\0") == "pkg"
    assert n("python3", b"python3\0-u\0/home/a/train.py\0--lr\x001\0") == "train.py"
    assert n("cpptools", b"/opt/cpptools\0--password\0hunter2\0") == "cpptools"
    assert n("python3.11", b"python3.11\0-W\0ignore\0run.py\0x\0") == "run.py"
    assert n("python3", b"python3\0-c\0import os; secret\0") == "python3"
    assert n("bash", b"bash\0-lc\0echo hi\0") == "bash"
    assert n("node", b"node\0server.js\0--key\0abc\0") == "server.js"
    assert n("python3", b"python3 train.py --lr 1\0") == "python3"
    assert n("python3", b"python3\0") == "python3"


def test_no_argument_ever_reaches_a_stored_name():
    secrets = ["hunter2", "--token=abc", "s3cr3t"]
    cases = [
        ("python3", ["python3", "-u", "t.py", *secrets]),
        ("python3", ["python3", "-m", "pkg", *secrets]),
        ("bash", ["bash", "run.sh", *secrets]),
        ("cpptools", ["cpptools", *secrets]),
        ("python3", ["python3", "-c", *secrets]),
    ]
    for comm, argv in cases:
        name = sm.script_name(comm, b"\0".join(a.encode() for a in argv) + b"\0")
        assert not any(s in name for s in secrets), name


def test_code_given_on_the_command_line_never_becomes_a_name():
    for comm, argv in (
        ("bash", ["bash", "-lc", "curl -H token"]),
        ("perl", ["perl", "-ne", "print 1"]),
        ("python3", ["python3", "-Ic", "print(1)"]),
        ("python3", ["python3", "not a path"]),
        ("python3", ["python3", "-m", "a b"]),
    ):
        assert sm.script_name(comm, b"\0".join(a.encode() for a in argv) + b"\0") == comm


def test_renamed_interpreter_still_reports_its_script():
    assert sm.script_name("pt_main_thread", b"/venv/bin/python\0train.py\0--lr\x001\0") == "train.py"


def test_scan_reads_rss_cpu_age_and_names_from_proc():
    proc = tmp_path()
    write(proc / "uptime", "1100.00 5.0\n")
    page = os.sysconf("SC_PAGE_SIZE")
    big = 512 * MIB // page
    make_proc(proc, 11, "python3", ["python3", "train.py", "--secret"], big, ticks=(3000, 1000), start=100000)
    make_proc(proc, 12, "a) b", ["a) b"], big, ticks=(0, 0), start=100000)
    make_proc(proc, 13, "small", ["small"], 10)
    (proc / "self").mkdir()
    (proc / "99").mkdir()
    procs = {p.pid: p for p in sm.scan_procs(str(proc), page, 100)}
    assert set(procs) == {11, 12}
    assert procs[11].name == "train.py" and procs[11].rss == 512 * MIB and procs[11].uid == UID
    assert procs[11].age_s == 100 and procs[11].cpu_milli == 1000 * 40 // 100
    assert procs[12].name == "a) b"


def test_peaks_keep_the_highest_rss_of_a_process():
    peaks = {}
    for rss in (300, 900, 400):
        sm.keep_peaks(peaks, [sm.Proc(1, 7, 5, rss * MIB, "x", 10, 0)])
    assert len(peaks) == 1 and next(iter(peaks.values())).rss == 900 * MIB


def test_top_processes_take_five_per_user_and_drop_those_below_the_floor():
    peaks = {}
    procs = [sm.Proc(1, 100 + i, 1, (300 + 10 * i) * MIB, f"p{i}", 60, 5) for i in range(7)]
    procs += [
        sm.Proc(1, 200, 1, 255 * MIB, "tiny", 1, 1),
        sm.Proc(2, 300, 1, 256 * MIB, "edge", 1, 1),
        sm.Proc(2, 301, 1, 100 * MIB, "low", 1, 1),
    ]
    sm.keep_peaks(peaks, procs)
    rows = sm.top_rows(peaks, 1_700_000_100, lambda uid: f"u{uid}")
    mine = [r for r in rows if r[1] == "u1"]
    assert [r[2] for r in mine] == [1, 2, 3, 4, 5]
    assert [r[4] for r in mine] == ["p6", "p5", "p4", "p3", "p2"]
    assert [r[1:5] for r in rows if r[1] == "u2"] == [("u2", 1, 300, "edge")]
    assert all(r[5] >= 256 for r in rows)


def scan_at(ts, procs, psi=0.0, avail=1000):
    return sm.Scan(ts, procs, {UID: (2048 * MIB, 512 * MIB)}, avail, 16000, psi, 3.5)


def proc(pid, rss_mib, name="x", start=1):
    return sm.Proc(UID, pid, start, rss_mib * MIB, name, 100, 500)


def kill(pid, name="code", rss_mib=500, epoch=500.0):
    return sm.Event(sm.utc(epoch), "oom_kill", "walt", f"{name} x", epoch, pid, name, rss_mib)


def test_tracker_opens_on_pressure_and_closes_after_calm_minutes():
    t = sm.StallTracker(limit=10, clear=3)
    assert t.update(100, 0.5) is None and t.start is None
    assert t.update(160, 72.0) is None and t.start == 160
    assert t.update(220, 82.0) is None
    assert t.update(280, 4.0) is None and t.update(340, 1.0) is None
    t.kills.append("k")
    assert t.update(400, 1.0) == (160, 220, 82.0, ["k"])
    assert t.start is None and t.update(460, 1.0) is None


def test_tracker_calm_count_restarts_when_pressure_returns():
    t = sm.StallTracker(limit=10, clear=2)
    t.update(0, 50)
    assert t.update(60, 1) is None
    t.update(120, 50)
    assert t.update(180, 1) is None
    assert t.update(240, 1) == (0, 120, 50, [])


def test_pick_scan_takes_the_last_calm_scan_before_the_stall():
    ring = [scan_at(100, []), scan_at(160, [], psi=0.7), scan_at(340, [], psi=72), scan_at(520, [], psi=1)]
    assert sm.pick_scan(ring, 340).ts == 160
    assert sm.pick_scan(ring, 600).ts == 520
    assert sm.pick_scan([scan_at(100, [], psi=50)], 90).ts == 100
    assert sm.pick_scan([], 90) is None


def test_earlier_scan_is_about_five_minutes_older():
    ring = [scan_at(t, []) for t in (0, 60, 120, 300, 360)]
    assert sm.earlier_scan(ring, ring[-1]).ts == 60
    assert sm.earlier_scan(ring[3:], ring[-1]).ts == 300
    assert sm.earlier_scan(ring[-1:], ring[-1]) is None


def test_snapshot_sorts_by_rss_and_marks_a_killed_process():
    procs = [proc(1, 300), proc(2, 9000), proc(3, 500, "code")]
    doc = sm.snapshot_doc(
        scan_at(160, procs), scan_at(0, [proc(2, 8000), proc(3, 500, "code")]), [kill(3)], 200, 500, str
    )
    assert [r["pid"] for r in doc["processes"]] == [2, 3, 1]
    assert [r["killed"] for r in doc["processes"]] == [False, True, False]
    assert [r["grew_mib"] for r in doc["processes"]] == [1000, 0, 300]
    assert doc["source"] == "scan" and doc["taken"] == 160 and doc["not_listed"] == 0
    assert doc["users"] == [{"user": str(UID), "anon_mib": 2048, "swap_mib": 512}]


def test_snapshot_keeps_a_killed_process_past_the_row_limit():
    procs = [proc(i, 1000 + i) for i in range(10, 10 + sm.SNAP_PROCESSES + 5)] + [proc(3, 20, "code")]
    doc = sm.snapshot_doc(scan_at(160, procs), None, [kill(3)], 200, 500, str)
    assert len(doc["processes"]) == sm.SNAP_PROCESSES + 1 and doc["not_listed"] == 5
    assert doc["processes"][-1]["pid"] == 3 and doc["processes"][-1]["killed"]
    assert doc["processes"][0]["grew_mib"] is None


def test_snapshot_adds_a_killed_process_the_scan_never_saw():
    doc = sm.snapshot_doc(scan_at(160, [proc(1, 300)]), None, [kill(9, "python3", 12000)], 200, 500, str)
    assert [(r["pid"], r["killed"], r["absent"], r["rss_mib"]) for r in doc["processes"]] == [
        (9, True, True, 12000),
        (1, False, False, 300),
    ]


def test_snapshot_totals_many_small_processes_per_command():
    procs = [proc(i, 25, "robot_state_pub") for i in range(1, 97)] + [proc(200, 900, "big")]
    doc = sm.snapshot_doc(scan_at(160, procs), None, [], 200, 500, str)
    assert doc["commands"][0] == {"user": str(UID), "name": "robot_state_pub", "count": 96, "rss_mib": 2400}


def test_pressure_state_reads_memory_swap_pressure_and_load():
    root = tmp_path()
    write(root / "meminfo", "MemTotal: 100 kB\nMemAvailable: 2048 kB\nSwapTotal: 4096 kB\nSwapFree: 1024 kB\n")
    write(root / "pressure/memory", "some avg10=1 avg60=2 avg300=3 total=4\nfull avg10=5 avg60=72.5 avg300=7 total=8\n")
    write(root / "loadavg", "2474.57 1.0 1.0 1/2 3\n")
    assert sm.read_pressure_state(str(root)) == (2, 3, 72.5, 2474.57)


def test_user_totals_add_slices_and_jobs_of_one_user():
    a = sm.Entry(5, "/a", 10, 0, 0, 1, 0, 0)
    b = sm.Entry(5, "/b", 20, 0, 0, 2, 0, 0)
    assert sm.user_totals([a, b]) == {5: (30, 3)}


def test_oom_lines_parse_into_events():
    who = {0: "root", 10008: "alice"}.__getitem__
    a = sm.parse_oom(
        "Out of memory: Killed process 32791 ((systemd-cored)) total-vm:22716kB, anon-rss:1740kB, "
        "file-rss:9728kB, shmem-rss:0kB, UID:0 pgtables:88kB oom_score_adj:500",
        1_700_000_000,
        who,
    )
    b = sm.parse_oom(
        "Out of memory: Killed process 163881 (python3) total-vm:319497316kB, anon-rss:12575900kB, "
        "file-rss:918680kB, shmem-rss:18324kB, UID:10008 pgtables:40556kB oom_score_adj:200",
        1_700_000_000.5,
        who,
    )
    assert a.kind == "oom_kill" and a.user == "root" and a.detail == "(systemd-cored) 1.7 MB"
    assert a.pid == 32791 and a.name == "(systemd-cored)" and a.rss_mib == 1
    assert b.user == "alice" and b.detail == "python3 12.0 GB" and b.ts == dt.datetime(2023, 11, 14, 22, 13, 20)
    assert sm.parse_oom("something else", 0) is None


def test_journal_output_yields_events_and_the_newest_timestamp():
    line = (
        "Out of memory: Killed process 5 (java) total-vm:1kB, anon-rss:2097152kB, file-rss:0kB, "
        "shmem-rss:0kB, UID:7 pgtables:1kB oom_score_adj:0"
    )
    out = "\n".join(
        [
            json.dumps({"__REALTIME_TIMESTAMP": "1700000000000000", "MESSAGE": line}),
            json.dumps({"__REALTIME_TIMESTAMP": "1700000050000000", "MESSAGE": [1, 2]}),
            "not json",
        ]
    )
    events, newest = sm.parse_journal(out, lambda uid: "walt")
    assert [(e.user, e.detail) for e in events] == [("walt", "java 2.0 GB")]
    assert newest == 1_700_000_050


def test_journal_position_survives_a_restart():
    state = tmp_path() / "state.json"
    assert sm.read_state(str(state)) is None
    sm.write_state(str(state), 1234.5)
    assert sm.read_state(str(state)) == 1234.5
    state.write_text("garbage")
    assert sm.read_state(str(state)) is None


def test_host_sample_reads_cpu_memory_and_pressure():
    proc = tmp_path()
    write(
        proc / "stat",
        "cpu  200 0 100 600 100 0 0 0 0 0\ncpu0 1 0 0 1 0 0 0 0 0 0\ncpu1 1 0 0 1 0 0 0 0 0 0\nbtime 1700000000\n",
    )
    write(
        proc / "meminfo",
        "MemTotal:  2097152 kB\nMemFree: 1 kB\nMemAvailable:  1048576 kB\n"
        "SwapTotal:  4194304 kB\nSwapFree:  3145728 kB\n",
    )
    write(proc / "loadavg", "1.50 1.00 0.50 1/100 99\n")
    write(
        proc / "pressure/memory", "some avg10=0 avg60=1.5 avg300=0 total=1\nfull avg10=0 avg60=2.5 avg300=0 total=1\n"
    )
    write(proc / "pressure/io", "some avg10=0 avg60=1 avg300=0 total=1\nfull avg10=0 avg60=3.5 avg300=0 total=1\n")
    write(proc / "pressure/cpu", "some avg10=0 avg60=4.5 avg300=0 total=1\n")
    sample, jiffies = sm.read_host(str(proc), (100, 500))
    assert jiffies == (300, 1000)
    assert sample.cpu_milli == round(2 * 1000 * 200 / 500) and sample.cpu_total_milli == 2000
    assert (sample.mem_total_mib, sample.mem_avail_mib, sample.swap_total_mib, sample.swap_used_mib) == (
        2048,
        1024,
        4096,
        1024,
    )
    assert (sample.load1, sample.psi_mem_full, sample.psi_io_full, sample.psi_cpu_some) == (1.5, 2.5, 3.5, 4.5)
    assert sm.boot_time(str(proc)) == 1_700_000_000


def recv(directory, host, stdin):
    env = dict(os.environ, DIBS_BEAT_DIR=str(directory))
    return subprocess.run(["sh", str(RECV), host], input=stdin, capture_output=True, text=True, env=env, timeout=60)


def test_beat_receiver_appends_and_prints_lines_after_the_cursor():
    if shutil.which("flock") is None:
        return
    d = tmp_path()
    write(d / "h1.log", "100\n200\n")
    r = recv(d, "h1", "150\n")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.split()
    assert lines[0] == "200" and len(lines) == 2 and abs(int(lines[1]) - time.time()) < 30
    assert len((d / "h1.log").read_text().split()) == 3


def test_beat_receiver_treats_a_non_numeric_cursor_as_zero():
    if shutil.which("flock") is None:
        return
    d = tmp_path()
    write(d / "h1.log", "100\n")
    for stdin in ["abc\n", "", "1; rm -rf /\n", "9" * 30 + "\n"]:
        r = recv(d, "h1", stdin)
        assert r.returncode == 0 and r.stdout.split()[0] == "100", (stdin, r.stdout, r.stderr)


def test_beat_receiver_bounds_the_log_and_the_reply():
    if shutil.which("flock") is None:
        return
    d = tmp_path()
    write(d / "h1.log", "".join(f"{i}\n" for i in range(1, 200_006)))
    r = recv(d, "h1", "0\n")
    kept = (d / "h1.log").read_text().split()
    assert len(kept) == 200_000 and kept[0] == "7"
    assert len(r.stdout.split()) == 2000


def test_beat_receiver_rejects_a_host_name_that_could_leave_the_directory():
    d = tmp_path()
    for host in ["../x", "a/b", ".hidden"]:
        r = recv(d, host, "0\n")
        assert r.returncode != 0 and r.stdout == ""
    assert not list(d.iterdir())


def serve_once(payload, delay=0.0):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def run():
        conn, _ = srv.accept()
        time.sleep(delay)
        if payload:
            conn.sendall(payload)
        time.sleep(0.5)
        conn.close()
        srv.close()

    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1]


def test_banner_check_accepts_an_ssh_greeting():
    ok, ms = beat.check_banner("127.0.0.1", serve_once(b"SSH-2.0-OpenSSH_9.6\r\n"), 2)
    assert ok and ms < 2000


def test_banner_check_rejects_another_protocol():
    ok, _ = beat.check_banner("127.0.0.1", serve_once(b"220 smtp ready\r\n"), 2)
    assert not ok


def test_banner_check_times_out_on_a_silent_server():
    start = time.monotonic()
    ok, ms = beat.check_banner("127.0.0.1", serve_once(b"", delay=3), 0.3)
    assert not ok and 250 <= ms < 1500 and time.monotonic() - start < 2


def test_banner_check_fails_on_a_closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert beat.check_banner("127.0.0.1", port, 1)[0] is False


class Answer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(int(self.path.strip("/")))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def test_http_check_status_thresholds():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert beat.check_http(f"{base}/403", 2, None)[0]
        assert beat.check_http(f"{base}/503", 2, None)[0]
        assert beat.check_http(f"{base}/403", 2, 499)[0]
        assert beat.check_http(f"{base}/302", 2, 499)[0]
        assert not beat.check_http(f"{base}/503", 2, 499)[0]
    finally:
        srv.shutdown()
    assert not beat.check_http(f"{base}/200", 1, None)[0]


def test_checks_run_concurrently_and_report_each_target():
    ports = [serve_once(b"SSH-2.0-x\r\n", delay=0.4) for _ in range(3)]
    cfg = {"targets": [{"host": f"h{i}", "ssh": {"host": "127.0.0.1", "port": p}} for i, p in enumerate(ports)]}
    start = time.monotonic()
    rows = beat.run_checks(cfg, 3)
    assert time.monotonic() - start < 1.1
    assert [(r[0], r[1], r[2]) for r in rows] == [("h0", "ssh", 1), ("h1", "ssh", 1), ("h2", "ssh", 1)]


def test_beat_config_without_targets_or_beat_plans_no_checks():
    assert beat.plan_checks({"host": "box1"}) == []
    assert beat.run_checks({"host": "box1"}, 3) == []


def test_beat_round_without_a_beat_entry_writes_only_the_checks():
    port = serve_once(b"SSH-2.0-x\r\n")
    d = tmp_path()
    cfg = {"host": "box1", "targets": [{"host": "box1", "ssh": {"host": "127.0.0.1", "port": port}}]}
    written = []
    beat.write_rows = lambda db, checks, beats: written.append((db, checks, beats))
    args = type("A", (), {"state_dir": str(d), "timeout_s": 3, "db_name": "dibs"})()
    beat.beat_round(args, cfg, 1_700_000_040)
    ((db, checks, beats),) = written
    assert db == "dibs" and beats == [] and [(c[1], c[2], c[3]) for c in checks] == [("box1", "ssh", 1)]
    assert not (d / "beat-cursor").exists()


def test_beat_command_pins_key_and_host_key():
    cmd = beat.beat_command({"key": "/k", "known_hosts": "/kh", "user": "dibs-beat", "gateway": "gw.example"})
    assert cmd[0] == "ssh" and cmd[-1] == "dibs-beat@gw.example"
    for opt in [
        "IdentitiesOnly=yes",
        "BatchMode=yes",
        "ConnectTimeout=15",
        "UserKnownHostsFile=/kh",
        "StrictHostKeyChecking=yes",
    ]:
        assert opt in cmd
    assert cmd[cmd.index("-i") + 1] == "/k"


def test_beat_replies_become_one_row_per_minute():
    assert beat.parse_beats("1700000000\njunk\n1700000030\n\n") == [1_700_000_000, 1_700_000_030]
    assert beat.parse_beats("99999999999999999 \u00b2 \u0663 -1 17") == []
    rows = beat.beat_rows("box1", [1_700_000_000, 1_700_000_030, 1_700_000_061])
    assert rows == [(dt.datetime(2023, 11, 14, 22, 13), "box1"), (dt.datetime(2023, 11, 14, 22, 14), "box1")]


def test_beat_cursor_roundtrip_and_missing_file():
    d = tmp_path()
    assert beat.read_cursor(str(d / "c")) == 0
    beat.write_cursor(str(d / "c"), 1_700_000_000)
    assert beat.read_cursor(str(d / "c")) == 1_700_000_000


def test_beat_rounds_start_on_the_next_minute_boundary():
    assert beat.next_minute(1_700_000_000) == 1_700_000_040
    assert beat.next_minute(1_700_000_040) == 1_700_000_100
    assert beat.next_minute(1_700_000_099.9) == 1_700_000_100


def test_beat_notify_reaches_the_systemd_socket_and_is_silent_without_one():
    path = str(tmp_path() / "notify")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind(path)
        s.settimeout(2)
        old = os.environ.get("NOTIFY_SOCKET")
        try:
            os.environ["NOTIFY_SOCKET"] = path
            beat.notify("WATCHDOG=1")
            assert s.recv(64) == b"WATCHDOG=1"
            del os.environ["NOTIFY_SOCKET"]
            beat.notify("READY=1")
        finally:
            if old is not None:
                os.environ["NOTIFY_SOCKET"] = old


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
