"""Claim length tests for slurm/job_submit.lua, run in liblua 5.4."""

import ctypes
import ctypes.util
import inspect
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent / "slurm" / "job_submit.lua"
LIBLUA = ctypes.util.find_library("lua5.4") or "liblua5.4.so.0"
ME, OTHER, DASHBOARD = 1001, 1002, 990
HOST = "box1"
HOUR = 3600

SLURM = """
LOG = {}
slurm = {NO_VAL = 4294967294, NO_VAL64 = 18446744073709551614, INFINITE = 4294967295,
         SUCCESS = 0, ERROR = -1, log_user = function(msg) table.insert(LOG, msg) end}
slurm.jobs = {}
PARTS = {commons = {flag_default = 1, default_time = 60}, reserved = {flag_default = 0, default_time = 60}}
"""


def lua(script):
    """The string a Lua chunk returns, raising on a Lua error."""
    lib = ctypes.CDLL(LIBLUA)
    lib.luaL_newstate.restype = ctypes.c_void_p
    lib.luaL_openlibs.argtypes = [ctypes.c_void_p]
    lib.luaL_loadstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.lua_pcallk.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    lib.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    lib.lua_tolstring.restype = ctypes.c_char_p
    lib.lua_close.argtypes = [ctypes.c_void_p]
    state = lib.luaL_newstate()
    try:
        lib.luaL_openlibs(state)
        if lib.luaL_loadstring(state, script.encode()) or lib.lua_pcallk(state, 0, 1, 0, None, None):
            raise RuntimeError(lib.lua_tolstring(state, -1, None).decode())
        return lib.lua_tolstring(state, -1, None).decode()
    finally:
        lib.lua_close(state)


def conf(tmp, **over):
    """Write tmp/submit.conf with the test values, a None override drops the key, and return its path."""
    values = {
        "pool_gb": "88",
        "booking_max": "7-00:00:00",
        "claim_max": "03:00:00",
        "slurm_uid": "64030",
        "dashboard_uid": str(DASHBOARD),
        "claim_caps": str(tmp / "claim-caps"),
        "maintenance": str(tmp / "maintenance"),
        "host": HOST,
    }
    values.update(over)
    path = tmp / "submit.conf"
    path.write_text("# test settings\n" + "".join(f"{k} = {v}\n" for k, v in values.items() if v is not None))
    return path


def plugin(tmp, **over):
    """The plugin source, with DIBS_SUBMIT_CONF pointing at a submit.conf written for the test."""
    os.environ["DIBS_SUBMIT_CONF"] = str(conf(tmp, **over))
    return PLUGIN.read_text()


def submit(tmp, time_limit, uid=ME, caps=None, begin=None, comment="gpu:8", partition="commons", full=False):
    """(rc, time limit, user messages) of a commons job submitted by uid, the 8 GB claim by default."""
    if caps is not None:
        (tmp / "claim-caps").write_text(caps)
    limit = "nil" if time_limit is None else time_limit
    extra = "" if begin is None else f", begin_time = {begin}"
    out = lua(
        plugin(tmp)
        + SLURM
        + f"""
local job = {{partition = "{partition}", comment = "{comment}", time_limit = {limit}{extra}}}
local rc = slurm_job_submit(job, PARTS, {uid})
return rc .. "|" .. tostring(job.time_limit) .. "|" .. table.concat(LOG, ";")
"""
    )
    rc, limit, log = out.split("|", 2)
    return int(rc), int(limit) if limit != "nil" else None, log


def windows(tmp, *lines):
    (tmp / "maintenance").write_text("".join(line + "\n" for line in lines))


def stamp(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def modify(tmp, time_limit, uid=ME, owner=ME, caps=None, rec_limit=60):
    """(rc, user messages) of a TimeLimit change on owner's running 8 GB claim by uid."""
    if caps is not None:
        (tmp / "claim-caps").write_text(caps)
    out = lua(
        plugin(tmp)
        + SLURM
        + f"""
local rec = {{partition = "commons", comment = "gpu:8", time_limit = {rec_limit}, start_time = {int(time.time())}, job_state = 1, user_id = {owner}}}
local rc = slurm_job_modify({{time_limit = {time_limit}}}, rec, PARTS, {uid})
return rc .. "|" .. table.concat(LOG, ";")
"""
    )
    rc, log = out.split("|")
    return int(rc), log


def test_claim_without_time_gets_its_owners_cap(tmp_path):
    rc, limit, log = submit(tmp_path, None, caps=f"{OTHER} 360\n{ME} 165\n")
    assert (rc, limit) == (0, 165)
    assert log == "your claims run at most 02:45:00 right now, --time set to that"


def test_claim_over_its_cap_is_cut_to_it(tmp_path):
    rc, limit, log = submit(tmp_path, 360, caps=f"{ME} 165\n")
    assert (rc, limit) == (0, 165)
    assert log == "your claims run at most 02:45:00 right now, --time cut to that"


def test_claim_within_its_cap_keeps_its_time(tmp_path):
    assert submit(tmp_path, 120, caps=f"{ME} 165\n") == (0, 120, "")


def test_good_record_allows_six_hour_claims(tmp_path):
    assert submit(tmp_path, 360, caps=f"{ME} 360\n") == (0, 360, "")


def test_user_without_a_record_gets_the_default(tmp_path):
    assert submit(tmp_path, 240, caps=f"{OTHER} 60\n")[:2] == (0, 180)
    assert submit(tmp_path, None)[:2] == (0, 180)


def test_missing_caps_file_falls_back_to_the_default(tmp_path):
    assert submit(tmp_path, 240)[:2] == (0, 180)
    assert submit(tmp_path, 120)[:2] == (0, 120)


def test_garbled_caps_lines_are_skipped(tmp_path):
    assert submit(tmp_path, 240, caps=f"junk\n{ME} x\n{ME} 165\n")[:2] == (0, 165)


def test_longer_claim_than_the_cap_is_refused_on_modify(tmp_path):
    rc, log = modify(tmp_path, 200, caps=f"{ME} 165\n")
    assert rc == -1 and log == "your claims allow --time up to 02:45:00 right now, claim again when it ends"
    assert modify(tmp_path, 165, caps=f"{ME} 165\n") == (0, "")


def test_modify_uses_the_owners_cap_and_lets_the_dashboard_through(tmp_path):
    caps = f"{ME} 165\n{OTHER} 360\n"
    assert modify(tmp_path, 300, owner=OTHER, uid=OTHER, caps=caps) == (0, "")
    assert modify(tmp_path, 300, uid=DASHBOARD, caps=caps) == (0, "")


def test_claim_running_into_a_window_is_cut_to_end_before_it(tmp_path):
    now = int(time.time())
    windows(tmp_path, f"7 {now + 2 * HOUR + 30} {now + 4 * HOUR} kernel update")
    assert submit(tmp_path, 90, caps=f"{ME} 360\n") == (0, 90, "")
    rc, limit, log = submit(tmp_path, 180, caps=f"{ME} 360\n")
    assert (rc, limit) == (0, 118)
    assert log == (
        f"{HOST} goes down for maintenance from {stamp(now + 2 * HOUR + 30)} until "
        f"{stamp(now + 4 * HOUR)}: kernel update, --time cut to 01:58:00 so the claim ends before it"
    )


def test_claim_inside_a_window_is_refused(tmp_path):
    now = int(time.time())
    windows(tmp_path, f"7 {now - HOUR} {now + HOUR} kernel update")
    rc, _, log = submit(tmp_path, 60)
    assert rc == -1
    assert log == (
        f"{HOST} is down for maintenance from {stamp(now - HOUR)} until {stamp(now + HOUR)}: "
        "kernel update, claim after it ends"
    )


def test_claim_with_under_five_minutes_before_a_window_is_refused(tmp_path):
    now = int(time.time())
    windows(tmp_path, f"7 {now + 240} {now + HOUR} disk swap")
    rc, _, log = submit(tmp_path, 60)
    assert rc == -1 and "disk swap" in log and "less than 5 minutes remain" in log
    windows(tmp_path, f"7 {now + 450} {now + HOUR} disk swap")
    rc, limit, _ = submit(tmp_path, 60)
    assert (rc, limit) == (0, 5)


def test_future_begin_time_decides_which_window_a_claim_meets(tmp_path):
    now = int(time.time())
    windows(tmp_path, f"7 {now + 2 * HOUR} {now + 4 * HOUR} kernel update")
    assert submit(tmp_path, 60, begin=now + 5 * HOUR)[:2] == (0, 60)
    rc, _, log = submit(tmp_path, 60, begin=now + 3 * HOUR)
    assert rc == -1 and "is down for maintenance" in log
    rc, limit, _ = submit(tmp_path, 120, begin=now + HOUR + 1770)
    assert (rc, limit) == (0, 28)


def test_missing_and_empty_windows_files_change_nothing(tmp_path):
    assert submit(tmp_path, 120) == (0, 120, "")
    windows(tmp_path)
    assert submit(tmp_path, 120) == (0, 120, "")


def test_malformed_and_expired_window_lines_are_ignored(tmp_path):
    now = int(time.time())
    windows(
        tmp_path,
        "junk",
        "7 x y z",
        f"8 {now + HOUR}",
        f"9 {now - 2 * HOUR} {now - HOUR} done",
        f"10 {now - 2 * HOUR} {now} ended just now",
        f"11 {now + HOUR} {now + 2 * HOUR}",
    )
    assert submit(tmp_path, 120) == (0, 120, "")


def test_window_after_the_cap_clamp_applies_to_the_capped_time(tmp_path):
    now = int(time.time())
    windows(tmp_path, f"7 {now + 2 * HOUR + 630} {now + 4 * HOUR} kernel update")
    rc, limit, log = submit(tmp_path, 360, caps=f"{ME} 165\n")
    assert (rc, limit) == (0, 128)
    assert log.startswith("your claims run at most 02:45:00 right now, --time cut to that;")
    assert submit(tmp_path, 360, caps=f"{ME} 90\n")[:2] == (0, 90)


def test_commons_job_running_into_a_window_gets_a_notice(tmp_path):
    now = int(time.time())
    windows(tmp_path, f"7 {now + HOUR} {now + 3 * HOUR} kernel update")
    rc, limit, log = submit(tmp_path, 180, comment="", partition="commons")
    assert (rc, limit) == (0, 180)
    assert log == (
        f"this job would run into maintenance 7 from {stamp(now + HOUR)} to {stamp(now + 3 * HOUR)}: "
        f"kernel update, Slurm holds it until {stamp(now + 3 * HOUR)} unless --time is shortened"
    )
    assert submit(tmp_path, 30, comment="")[2] == ""


def test_job_without_time_uses_the_partition_default_for_the_notice(tmp_path):
    now = int(time.time())
    windows(tmp_path, f"7 {now + 1800} {now + 3 * HOUR} kernel update")
    rc, limit, log = submit(tmp_path, None, comment="")
    assert rc == 0 and limit is None
    assert "would run into maintenance 7" in log


def test_reserved_job_running_into_a_window_gets_a_notice(tmp_path):
    now = int(time.time())
    windows(tmp_path, f"7 {now + 1800} {now + 3 * HOUR} kernel update")
    out = lua(
        plugin(tmp_path)
        + SLURM
        + """
local job = {partition = "reserved", tres_per_node = "gres:shard:8", time_limit = 120}
local rc = slurm_job_submit(job, PARTS, 1001)
return rc .. "|" .. table.concat(LOG, ";")
"""
    )
    assert out.startswith("0|this job would run into maintenance 7")


def test_claim_extension_into_a_window_is_refused_on_modify(tmp_path):
    now = int(time.time())
    windows(tmp_path, f"7 {now + 2 * HOUR} {now + 4 * HOUR} kernel update")
    caps = f"{ME} 360\n"
    rc, log = modify(tmp_path, 150, caps=caps)
    assert rc == -1
    assert log == (
        f"a longer --time would run into maintenance 7 from {stamp(now + 2 * HOUR)} until "
        f"{stamp(now + 4 * HOUR)}: kernel update, keep it shorter or claim again after it ends"
    )
    assert modify(tmp_path, 100, caps=caps) == (0, "")
    assert modify(tmp_path, 50, caps=caps, rec_limit=60) == (0, "")


def test_privileged_uids_extend_through_a_window(tmp_path):
    now = int(time.time())
    windows(tmp_path, f"7 {now + 2 * HOUR} {now + 4 * HOUR} kernel update")
    caps = f"{ME} 360\n"
    assert modify(tmp_path, 300, uid=DASHBOARD, caps=caps) == (0, "")
    assert modify(tmp_path, 300, uid=0, caps=caps) == (0, "")


WRAPPED = "#!/bin/sh\\n# This script was created by sbatch --wrap.\\n\\nexec sleep infinity\\n"


def nodes(tmp, job, **over):
    """(required, excluded) nodes the plugin leaves on a submitted job given as Lua fields."""
    out = lua(
        plugin(tmp, **over)
        + SLURM
        + f"""
local job = {{time_limit = 60, {job}}}
assert(slurm_job_submit(job, PARTS, {ME}) == 0, table.concat(LOG, ";"))
return tostring(job.req_nodes) .. "|" .. tostring(job.exc_nodes)
"""
    )
    return tuple(None if v == "nil" else v for v in out.split("|"))


def test_claims_and_bookings_without_a_command_go_to_the_placeholder_node(tmp_path):
    on = {"placeholder_node": "box1-claims"}
    claim = 'partition = "commons", comment = "gpu:8"'
    booking = 'partition = "reserved", tres_per_node = "gres:shard:8"'
    for held in (claim, booking, 'tres_per_node = "gres/shard:8"'):
        assert nodes(tmp_path, f'{held}, script = "{WRAPPED}"', **on) == ("box1-claims", None)
        assert nodes(tmp_path, f'{held}, script = "#!/bin/sh\\npython train.py\\n"', **on) == (None, "box1-claims")
        assert nodes(tmp_path, held, **on) == (None, "box1-claims")


def test_every_other_job_stays_off_the_placeholder_node(tmp_path):
    on = {"placeholder_node": "box1-claims"}
    assert nodes(tmp_path, f'partition = "commons", script = "{WRAPPED}"', **on) == (None, "box1-claims")
    assert nodes(tmp_path, 'partition = "commons", exc_nodes = "box9"', **on) == (None, "box9,box1-claims")


def test_without_a_placeholder_node_no_job_is_steered(tmp_path):
    claim = f'partition = "commons", comment = "gpu:8", script = "{WRAPPED}"'
    assert nodes(tmp_path, claim) == (None, None)
    assert nodes(tmp_path, claim, placeholder_node="") == (None, None)


def claim_burst(tmp, count, jobs="", uid=ME, job='comment = "gpu:8"', **over):
    """(accepted, last message) of count submissions in a row, with slurm.jobs fixed to jobs."""
    out = lua(
        plugin(tmp, **over)
        + SLURM
        + f"""
slurm.jobs = {{{jobs}}}
local ok = 0
for _ = 1, {count} do
  if slurm_job_submit({{partition = "commons", time_limit = 60, {job}}}, PARTS, {uid}) == 0 then ok = ok + 1 end
end
return ok .. "|" .. (LOG[#LOG] or "")
"""
    )
    ok, log = out.split("|")
    return int(ok), log


def open_job(uid=ME, state=1, comment="gpu:4@0", partition="commons", age=600):
    return (
        f'{{user_id = {uid}, job_state = {state}, comment = "{comment}", partition = "{partition}", '
        f"submit_time = {int(time.time()) - age}}}"
    )


def test_open_claims_have_no_limit_by_default(tmp_path):
    held = ",".join([open_job()] * 40)
    assert claim_burst(tmp_path, 30, held) == (30, "")
    assert claim_burst(tmp_path, 30, held, claims_open_max="0") == (30, "")


def test_a_claim_over_the_limit_is_refused_with_the_way_out(tmp_path):
    held = ",".join([open_job(), open_job(state=0)])
    assert claim_burst(tmp_path, 2, held, claims_open_max="3") == (
        1,
        "you have 3 open claims and box1 allows 3 per person, more claims give you no larger share, "
        "resize one with dibs modify ID --gb GB or end one with dibs cancel ID",
    )


def test_a_burst_counts_before_slurm_lists_it(tmp_path):
    assert claim_burst(tmp_path, 9, claims_open_max="3")[0] == 3


def test_only_open_claims_of_the_same_person_count(tmp_path):
    others = ",".join(
        [open_job(uid=OTHER), open_job(state=3), open_job(comment=""), open_job(comment="gpu:4", partition="reserved")]
    )
    assert claim_burst(tmp_path, 2, others, claims_open_max="1")[0] == 1


def test_the_limit_leaves_batch_jobs_and_privileged_uids_alone(tmp_path):
    held = open_job()
    assert claim_burst(tmp_path, 5, held, job='comment = ""', claims_open_max="1")[0] == 5
    assert claim_burst(tmp_path, 5, held, uid=DASHBOARD, claims_open_max="1")[0] == 5


def test_with_a_limit_claims_take_no_arrays(tmp_path):
    array = 'comment = "gpu:8", array_inx = "1-9"'
    assert claim_burst(tmp_path, 1, job=array)[0] == 1
    assert claim_burst(tmp_path, 1, job=array, claims_open_max="3") == (
        0,
        "claims take no job arrays, claim each job separately",
    )


def test_a_pending_job_cannot_become_a_claim_over_the_limit(tmp_path):
    out = lua(
        plugin(tmp_path, claims_open_max="1")
        + SLURM
        + f"""
slurm.jobs = {{{open_job()}}}
local rec = {{partition = "commons", comment = "", time_limit = 60, job_state = 0, user_id = {ME}}}
local rc = slurm_job_modify({{comment = "gpu:4"}}, rec, PARTS, {ME})
rec.comment = "gpu:8"
return rc .. "|" .. slurm_job_modify({{comment = "gpu:4"}}, rec, PARTS, {ME}) .. "|" .. LOG[1]
"""
    )
    assert out.startswith("-1|0|you have 1 open claim and")


def load_error(tmp, **over):
    """The Lua error raised while loading the plugin with these submit.conf overrides."""
    try:
        lua(plugin(tmp, **over) + "return 'loaded'")
    except RuntimeError as e:
        return str(e)
    raise AssertionError("plugin loaded")


def test_missing_submit_conf_names_the_file(tmp_path):
    os.environ["DIBS_SUBMIT_CONF"] = str(tmp_path / "absent.conf")
    try:
        lua(PLUGIN.read_text() + "return 'loaded'")
    except RuntimeError as e:
        assert str(tmp_path / "absent.conf") in str(e)
    else:
        raise AssertionError("plugin loaded")


def test_missing_key_names_the_file_and_the_key(tmp_path):
    for key in (
        "pool_gb",
        "booking_max",
        "claim_max",
        "slurm_uid",
        "dashboard_uid",
        "claim_caps",
        "maintenance",
        "host",
    ):
        err = load_error(tmp_path, **{key: None})
        assert str(tmp_path / "submit.conf") in err and key in err


def test_malformed_number_names_the_file_and_the_key(tmp_path):
    for key, bad in (
        ("pool_gb", "88GB"),
        ("slurm_uid", "x"),
        ("dashboard_uid", "-1"),
        ("claim_max", "3h"),
        ("booking_max", "7-00:00"),
        ("claims_open_max", "three"),
    ):
        err = load_error(tmp_path, **{key: bad})
        assert str(tmp_path / "submit.conf") in err and key in err and bad in err


def test_comments_and_spacing_in_submit_conf_are_tolerated(tmp_path):
    path = conf(tmp_path)
    path.write_text(
        "# first\n\n  pool_gb=16  \n"
        + "".join(line for line in path.read_text().splitlines(keepends=True) if not line.startswith(("#", "pool_gb")))
    )
    os.environ["DIBS_SUBMIT_CONF"] = str(path)
    out = lua(
        PLUGIN.read_text()
        + SLURM
        + """
local job = {partition = "commons", comment = "gpu:17", time_limit = 60}
return slurm_job_submit(job, PARTS, 1001) .. "|" .. table.concat(LOG, ";")
"""
    )
    assert out == "-1|--comment=gpu:17 is outside 1 to 16 GB"


def test_cli_name_defaults_to_dibs_and_follows_the_setting(tmp_path):
    def hint(**over):
        out = lua(
            plugin(tmp_path, **over)
            + SLURM
            + """
local job = {partition = "commons", tres_per_node = "gpu:1"}
slurm_job_submit(job, PARTS, 1001)
return table.concat(LOG, ";")
"""
        )
        return out

    assert hint() == "commons takes no --gres=gpu, use dibs claim for GPU memory now, dibs book to reserve it ahead"
    assert hint(cli_name="mygpu") == (
        "commons takes no --gres=gpu, use mygpu claim for GPU memory now, mygpu book to reserve it ahead"
    )


def test_huge_numbers_are_refused_with_a_message(tmp_path):
    rc, _, log = submit(tmp_path, 60, comment="gpu:" + "9" * 20)
    assert rc != 0 and "is outside 1 to 88 GB" in log
    windows(tmp_path, f"1 {'9' * 20} {'9' * 21} far away")
    assert submit(tmp_path, 120) == (0, 120, "")


def test_terminal_escapes_reach_nobody(tmp_path):
    for comment in ("x\u009b31m", "x\\27[2J"):
        rc, _, log = submit(tmp_path, 60, comment=comment)
        assert rc != 0 and "control characters" in log, comment
    now = int(time.time())
    windows(tmp_path, f"3 {now - 60} {now + HOUR} a\x1b]0;b\u009dc")
    rc, _, log = submit(tmp_path, 60)
    assert rc != 0 and "a?]0;b?c" in log


SLEEP = "#!/bin/sh\\nexec sleep infinity\\n"


def cores(tmp, comment, jobs="", active=None, uid=ME, extra="", script=SLEEP, **over):
    """(rc, comment, CPUs, MB of RAM, excluded nodes, last message) of a claim of cores beside jobs."""
    if active is not None:
        (tmp / "active-users").write_text(active)
    over = {"claims_cpus_max": "8", "claims_mem_max_gb": "20", "active_users": str(tmp / "active-users"), **over}
    out = lua(
        plugin(tmp, placeholder_node="box1-claims", **over).replace(
            "local THREADS = core_threads()", "local THREADS = 2"
        )
        + SLURM
        + f"""
slurm.NO_VAL16 = 65534
slurm.jobs = {{{jobs}}}
local job = {{partition = "commons", comment = "{comment}", time_limit = 60, script = "{script}"{extra}}}
local rc = slurm_job_submit(job, PARTS, {uid})
return table.concat({{rc, job.comment, tostring(job.cpus_per_task), tostring(job.pn_min_memory),
  tostring(job.exc_nodes), LOG[#LOG] or ""}}, "|")
"""
    )
    rc, comment, cpus, mem, nodes, log = out.split("|", 5)
    return int(rc), comment, cpus, mem, nodes, log


def held(uid, comment, state=1, job_id=7):
    return f'{{job_id = {job_id}, user_id = {uid}, partition = "commons", comment = "{comment}", job_state = {state}, submit_time = 1}},'


def test_a_claim_of_cores_gets_what_its_comment_names(tmp_path):
    card = held(ME, "gpu:8@0", job_id=12)
    assert cores(tmp_path, "cpu:8 mem:20 of:12", card)[:5] == (0, "cpu:8 mem:20 of:12", "8", "20480", "box1-claims")
    big = ", cpus_per_task = 30, min_cpus = 30, pn_min_memory = 99999"
    assert cores(tmp_path, "cpu:3", extra=big)[:4] == (0, "cpu:4", "4", "100")


def test_a_claim_of_cores_takes_no_command_and_no_way_to_more_cpus(tmp_path):
    assert "runs no command" in cores(tmp_path, "cpu:2", script="#!/bin/sh\\npython3 x\\n")[5]
    for extra in (", shared = 0", ", ntasks_per_node = 16"):
        rc, *_, log = cores(tmp_path, "cpu:2", extra=extra)
        assert rc != 0 and "--exclusive" in log
    for extra in (", threads_per_core = 1", ", ntasks_per_core = 1"):
        rc, *_, log = cores(tmp_path, "cpu:2", extra=extra)
        assert rc != 0 and "no option about threads" in log
    assert cores(tmp_path, "cpu:2", extra=', array_inx = "1-9"')[0] != 0
    assert cores(tmp_path, "cpu:2", extra=', tres_per_node = "gres/shard:4"')[0] != 0


def test_other_comments_claim_no_cores(tmp_path):
    assert cores(tmp_path, "mem:40")[:3] == (0, "mem:40", "nil")
    bad = (
        "cpu:0",
        "cpu:8 of:1 mem:2",
        "cpu:8 mem:0",
        "cpu:99999",
        "cpu:8x",
        "cpu:8 of:12345678901",
        "cpu:8 mem:1234567",
    )
    for comment in bad:
        rc, *_, log = cores(tmp_path, comment)
        assert rc != 0 and "claims cores and reads" in log, comment


def test_of_names_only_an_open_claim_of_the_same_person_without_cores(tmp_path):
    for jobs, want in (
        (held(OTHER, "gpu:8@0"), "not an open claim of yours"),
        (held(OTHER, ""), "not an open claim of yours"),
        (held(ME, ""), "not an open claim of yours"),
        (held(ME, "cpu:2"), "not an open claim of yours"),
        (held(ME, "gpu:8@0", state=3), "not an open claim of yours"),
        (held(ME, "gpu:8@0") + held(ME, "cpu:2 of:7", job_id=8), "has cores already"),
        ("", "you have no claim 7"),
    ):
        rc, *_, log = cores(tmp_path, "cpu:2 of:7", jobs)
        assert rc != 0 and want in log, jobs
    assert cores(tmp_path, "cpu:2 of:7", held(ME, "gpu:8") + held(OTHER, "cpu:2 of:7", job_id=8))[0] == 0


def test_a_claim_that_slurm_does_not_list_yet_gets_its_cores(tmp_path):
    (tmp_path / "active-users").write_text("")
    out = lua(
        plugin(tmp_path)
        + SLURM
        + f"""
local card = {{partition = "commons", comment = "gpu:8", time_limit = 60}}
local function cores()
  return {{partition = "commons", comment = "cpu:2 of:7", time_limit = 60, script = "{SLEEP}"}}
end
local before = slurm_job_submit(cores(), PARTS, {ME})
slurm_job_submit(card, PARTS, {ME})
return before .. "|" .. slurm_job_submit(cores(), PARTS, {ME}) .. "|" .. slurm_job_submit(cores(), PARTS, {OTHER})
"""
    )
    assert out == "-1|0|-1"


def test_the_share_counts_all_claims_of_a_person_while_others_work(tmp_path):
    now = int(time.time())
    mine = held(ME, "cpu:6 mem:10 of:9", job_id=8)
    bob = held(OTHER, "gpu:8@0")
    rc, *_, log = cores(tmp_path, "cpu:4 mem:5", mine + bob, active=f"{now}\n")
    assert rc != 0
    assert "at most 8 CPUs (4 cores) and 20 GB RAM on box1 while others use it" in log
    assert "yours hold 6 CPUs (3 cores) and 10 GB RAM and you ask for 4 CPUs (2 cores) and 5 GB RAM more" in log
    assert cores(tmp_path, "cpu:2 mem:11", mine + bob)[0] != 0
    assert cores(tmp_path, "cpu:2 mem:10", mine + bob)[0] == 0
    assert cores(tmp_path, "cpu:4 mem:5", mine + bob, claims_cpus_max="0", claims_mem_max_gb="0")[0] == 0


def test_the_share_is_off_only_when_nobody_else_is_there(tmp_path):
    now = int(time.time())
    assert cores(tmp_path, "cpu:16", active=f"{now}\n{ME}\n")[0] == 0
    assert cores(tmp_path, "cpu:16", held(ME, "cpu:16"), active=f"{now}\n{ME}\n")[0] == 0
    assert cores(tmp_path, "cpu:16", held(OTHER, "", state=3), active=f"{now}\n")[0] == 0
    for active in (f"{now}\n{ME}\n{OTHER}\n", f"{now - 900}\n", "junk\n", ""):
        assert cores(tmp_path, "cpu:16", active=active)[0] != 0, active
    (tmp_path / "active-users").unlink()
    assert cores(tmp_path, "cpu:16")[0] != 0


def test_the_cores_of_a_card_claim_are_no_second_claim(tmp_path):
    full = held(ME, "gpu:8@0")
    assert cores(tmp_path, "cpu:2 of:7", full, claims_open_max="1")[0] == 0
    assert cores(tmp_path, "cpu:2", full, claims_open_max="1")[0] != 0


def test_only_dibs_changes_a_claim_of_cores(tmp_path):
    for uid, want in ((ME, -1), (DASHBOARD, 0)):
        out = lua(
            plugin(tmp_path)
            + SLURM
            + f"""
local rec = {{partition = "commons", comment = "cpu:2", time_limit = 60, job_state = 0, user_id = {ME}}}
return tostring(slurm_job_modify({{comment = "cpu:30"}}, rec, PARTS, {uid}))
"""
        )
        assert int(out) == want


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            if "tmp_path" in inspect.signature(fn).parameters:
                with tempfile.TemporaryDirectory() as tmp:
                    fn(Path(tmp))
            else:
                fn()
            print("ok  ", name)
        except Exception:
            failed += 1
            traceback.print_exc()
            print("FAIL", name)
    print(f"{len(tests) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
