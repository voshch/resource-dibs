"""Tests for dibs-dashboard and dibs-outbox: pure helpers on real inputs, then the HTTP layer over a real socket.

Run with pytest or directly: python3 test/dashboard_api.py
"""

import contextlib
import datetime as dt
import grp
import http.client
import http.server
import importlib.machinery
import importlib.util
import io
import ipaddress
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def load(name, path):
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


gd = load("dibs_dashboard", ROOT / "sbin/dibs-dashboard")
outbox = load("dibs_outbox", ROOT / "sbin/dibs-outbox")
chat = load("dibs_google_chat", ROOT / "contrib/google-chat/dibs-google-chat")

NOW = dt.datetime(2026, 10, 5, 12, 0).timestamp()
ME = pwd.getpwuid(os.getuid()).pw_name
MY_GROUP = grp.getgrgid(os.getgid()).gr_name
H = 3600
YOU = {"user": ME, "admin": False, "claim_waste": None, "claim_max_s": 3 * 3600}

SQUEUE_25_11 = json.dumps(
    {
        "jobs": [
            json.loads(
                '{"job_id":1,"user_name":"bob","partition":"commons","name":"gpu-claim","comment":"gpu:30","tres_per_node":"","job_state":["RUNNING"],"state_reason":"None","hold":false,"eligible_time":{"set":true,"infinite":false,"number":1791164336},"start_time":{"set":true,"infinite":false,"number":1791164336},"end_time":{"set":true,"infinite":false,"number":1791175136},"submit_time":{"set":true,"infinite":false,"number":1791164215},"time_limit":{"set":true,"infinite":false,"number":180}}'
            ),
            json.loads(
                '{"job_id":2,"user_name":"carol","partition":"reserved","name":"gpu-booking","comment":"","tres_per_node":"gres/shard:40","job_state":["RUNNING"],"state_reason":"None","hold":false,"eligible_time":{"set":true,"infinite":false,"number":1791163258},"start_time":{"set":true,"infinite":false,"number":1791163281},"end_time":{"set":true,"infinite":false,"number":1791170481},"submit_time":{"set":true,"infinite":false,"number":1791162959},"time_limit":{"set":true,"infinite":false,"number":120}}'
            ),
            json.loads(
                '{"job_id":3,"user_name":"alice","partition":"reserved","name":"gpu-booking","comment":"","tres_per_node":"gres/shard:80","job_state":["PENDING"],"state_reason":"JobHeldUser","hold":true,"eligible_time":{"set":true,"infinite":false,"number":1791277200},"start_time":{"set":true,"infinite":false,"number":1791277200},"end_time":{"set":true,"infinite":false,"number":1791320400},"submit_time":{"set":true,"infinite":false,"number":1791162961},"time_limit":{"set":true,"infinite":false,"number":720}}'
            ),
            json.loads(
                '{"job_id":4,"user_name":"carol","partition":"reserved","name":"gpu-booking","comment":"","tres_per_node":"gres/shard:30","job_state":["PENDING"],"state_reason":"JobHeldUser","hold":true,"eligible_time":{"set":true,"infinite":false,"number":1791295200},"start_time":{"set":true,"infinite":false,"number":1791295200},"end_time":{"set":true,"infinite":false,"number":1791381600},"submit_time":{"set":true,"infinite":false,"number":1791162961},"time_limit":{"set":true,"infinite":false,"number":1440}}'
            ),
            json.loads(
                '{"job_id":11,"user_name":"bob","partition":"commons","name":"gpu-claim","comment":"gpu:3","tres_per_node":"","job_state":["RUNNING"],"state_reason":"None","hold":false,"eligible_time":{"set":true,"infinite":false,"number":1791163812},"start_time":{"set":true,"infinite":false,"number":1791163814},"end_time":{"set":true,"infinite":false,"number":1791164414},"submit_time":{"set":true,"infinite":false,"number":1791163812},"time_limit":{"set":true,"infinite":false,"number":10}}'
            ),
            json.loads(
                '{"job_id":12,"user_name":"carol","partition":"reserved","name":"gpu-booking","comment":"","tres_per_node":"gres/shard:4","job_state":["RUNNING"],"state_reason":"None","hold":false,"eligible_time":{"set":true,"infinite":false,"number":1791163902},"start_time":{"set":true,"infinite":false,"number":1791163961},"end_time":{"set":true,"infinite":false,"number":1791164561},"submit_time":{"set":true,"infinite":false,"number":1791163842},"time_limit":{"set":true,"infinite":false,"number":10}}'
            ),
            json.loads(
                '{"job_id":16,"user_name":"bob","partition":"commons","name":"evil\\n55|mallory|reserved","comment":"x\\n555|mallory|reserved|gpu-booking|(null)|gres/shard:88","tres_per_node":"","job_state":["PENDING"],"state_reason":"JobHeldUser","hold":true,"eligible_time":{"set":true,"infinite":false,"number":0},"start_time":{"set":true,"infinite":false,"number":0},"end_time":{"set":true,"infinite":false,"number":0},"submit_time":{"set":true,"infinite":false,"number":1791164337},"time_limit":{"set":true,"infinite":false,"number":5}}'
            ),
        ]
    }
)


def local(*args):
    return dt.datetime(*args).timestamp()


def raises(fn, *args):
    try:
        fn(*args)
    except ValueError as e:
        return str(e)
    raise AssertionError(f"{fn.__name__}{args} did not raise")


def api_error(fn, *args):
    try:
        fn(*args)
    except gd.ApiError as e:
        return e.status, str(e)
    raise AssertionError(f"{fn.__name__}{args} did not raise")


def stamp(ts):
    return {"set": ts is not None, "infinite": False, "number": int(ts or 0)}


def job(
    job_id,
    user,
    partition,
    state,
    start=None,
    end=None,
    limit_min=60,
    comment="",
    tres="",
    hold=False,
    reason="None",
    eligible=None,
    name="gpu-claim",
):
    return {
        "job_id": job_id,
        "user_name": user,
        "partition": partition,
        "name": name,
        "comment": comment,
        "tres_per_node": tres,
        "job_state": [state],
        "state_reason": reason,
        "hold": hold,
        "eligible_time": stamp(eligible if eligible is not None else start),
        "start_time": stamp(start),
        "end_time": stamp(end),
        "submit_time": stamp(NOW - 3600),
        "time_limit": stamp(limit_min),
    }


def test_durations():
    assert gd.parse_duration("90m") == 5400
    assert gd.parse_duration("3h") == 10800
    assert gd.parse_duration("1d") == 86400
    assert gd.parse_duration("1d12h") == 129600
    assert gd.parse_duration("01:30:00") == 5400
    assert gd.parse_duration("2-03:00:00") == 2 * 86400 + 3 * 3600
    assert gd.parse_duration(" 30D ") == 30 * 86400


def test_duration_errors_list_the_forms():
    for bad in ("", "abc", "1.5h", "3 h", "10:75:00", "h"):
        msg = raises(gd.parse_duration, bad)
        assert "90m" in msg and "D-HH:MM:SS" in msg, msg


def test_times():
    assert gd.parse_when("now", NOW) == NOW
    assert gd.parse_when("now+2h", NOW) == NOW + 7200
    assert gd.parse_when("now + 1d12h", NOW) == NOW + 129600
    assert gd.parse_when("14:00", NOW) == local(2026, 10, 5, 14, 0)
    assert gd.parse_when("11:00", NOW) == local(2026, 10, 6, 11, 0)
    assert gd.parse_when("12:00", NOW) == local(2026, 10, 6, 12, 0)
    assert gd.parse_when("tomorrow 09:30", NOW) == local(2026, 10, 6, 9, 30)
    assert gd.parse_when("tomorrow 13:00", NOW) == local(2026, 10, 6, 13, 0)
    assert gd.parse_when("2026-10-06T14:00", NOW) == local(2026, 10, 6, 14, 0)
    assert gd.parse_when("2026-10-06T14:00:30", NOW) == local(2026, 10, 6, 14, 0, 30)
    utc = dt.datetime(2026, 10, 6, 12, 0, tzinfo=dt.timezone.utc).timestamp()
    assert gd.parse_when("2026-10-06T14:00+02:00", NOW) == utc
    assert gd.parse_when("2026-10-06T12:00Z", NOW) == utc


def test_time_errors_list_the_forms():
    for bad in ("yesterday", "25:00", "14:61", "now+soon", "2026-13-01T10:00"):
        msg = raises(gd.parse_when, bad, NOW)
        assert "tomorrow HH:MM" in msg or "D-HH:MM:SS" in msg, msg


def test_format_duration():
    assert gd.format_duration(5400) == "1h30m"
    assert gd.format_duration(129600) == "1d12h"
    assert gd.format_duration(86400) == "1d"
    assert gd.format_duration(59) == "1m"


def test_begin_is_relative_to_now():
    assert gd.slurm_begin(NOW + 7200.7, NOW) == "now+7200"
    assert gd.slurm_begin(NOW + 0.5, NOW) is None
    assert gd.slurm_begin(NOW - 30, NOW) is None


BOOKED = [(0, 10 * H, 40), (5 * H, 15 * H, 40)]


def test_overlap_fits_beside_one_booking():
    peak = gd.peak_gb(10 * H, 15 * H, 20, BOOKED)
    assert peak == 60
    assert peak <= 88


def test_overlap_where_both_run_does_not_fit():
    assert gd.peak_gb(6 * H, 8 * H, 8, BOOKED) == 88
    assert gd.peak_gb(6 * H, 8 * H, 10, BOOKED) == 90


def test_overlap_counts_a_booking_starting_inside_the_window():
    assert gd.peak_gb(-2 * H, 6 * H, 10, BOOKED) == 90
    assert gd.peak_gb(-2 * H, 0, 10, BOOKED) == 10
    assert gd.peak_gb(15 * H, 20 * H, 88, BOOKED) == 88


def test_squeue_json_fixture_drops_forged_job():
    rows = gd.parse_squeue_json(SQUEUE_25_11)
    assert [r["id"] for r in rows] == [1, 2, 3, 4, 11, 12, 16]
    kinds = {r["id"]: gd.classify(r) for r in rows}
    assert kinds == {
        1: ("claim", 30),
        2: ("booking", 40),
        3: ("booking", 80),
        4: ("booking", 30),
        11: ("claim", 3),
        12: ("booking", 4),
        16: None,
    }
    r3 = rows[2]
    assert r3["user"] == "alice" and r3["pending"] and r3["hold"] and gd.held(r3)
    assert r3["start"] == 1791277200 and r3["limit_s"] == 720 * 60
    assert not gd.held(rows[0]) and rows[0]["end"] == 1791175136
    assert rows[6]["start"] is None
    items = gd.build_items(rows, {}, {}, "bob")
    assert [i["id"] for i in items] == [2, 11, 12, 1, 3, 4]
    assert all(i["user"] != "mallory" for i in items)


def test_squeue_json_drops_duplicated_ids():
    text = json.dumps(
        {
            "jobs": [
                job(7, "bob", "commons", "RUNNING", NOW, NOW + H, comment="gpu:10"),
                job(7, "mallory", "reserved", "PENDING", NOW + H, tres="gres/shard:88", hold=True),
                job(8, "bob", "commons", "COMPLETED", NOW - H, NOW, comment="gpu:10"),
                job(9, "bob", "commons", "RUNNING", NOW, NOW + H, comment="gpu:5"),
            ]
        }
    )
    assert [r["id"] for r in gd.parse_squeue_json(text)] == [9]


def test_classify_needs_exact_comment_and_tres():
    rows = gd.parse_squeue_json(
        json.dumps(
            {
                "jobs": [
                    job(1, "bob", "commons", "RUNNING", NOW, comment="gpu:30\n"),
                    job(2, "bob", "commons", "RUNNING", NOW, comment=" gpu:30"),
                    job(3, "bob", "reserved", "RUNNING", NOW, tres="gres/shard:40,gres/gpu:1"),
                    job(4, "bob", "reserved", "RUNNING", NOW, tres="shard:40"),
                    job(5, "bob", "commons", "RUNNING", NOW, comment="gpu:0"),
                    job(6, "bob", "commons", "RUNNING", NOW, comment="gpu:12"),
                    job(7, "bob", "reserved", "RUNNING", NOW, tres="gres/shard:12"),
                ]
            }
        )
    )
    assert [gd.classify(r) for r in rows] == [None, None, None, None, None, ("claim", 12), ("booking", 12)]


SQUEUE_ITEMS = json.dumps(
    {
        "jobs": [
            job(
                123,
                "zoe",
                "commons",
                "RUNNING",
                local(2026, 10, 5, 11, 0),
                local(2026, 10, 6, 11, 0),
                1440,
                comment="gpu:40",
            ),
            job(
                124,
                "amy",
                "reserved",
                "RUNNING",
                local(2026, 10, 5, 10, 0),
                local(2026, 10, 8, 10, 0),
                4320,
                tres="gres/shard:40",
                name="gpu-booking",
            ),
            job(
                129,
                "dora",
                "commons",
                "RUNNING",
                local(2026, 10, 5, 11, 30),
                local(2026, 10, 5, 13, 30),
                120,
                comment="gpu:20",
                name="train",
            ),
            job(
                130,
                "dora",
                "commons",
                "RUNNING",
                local(2026, 10, 5, 11, 0),
                local(2026, 10, 5, 11, 30),
                30,
                name="notebook",
            ),
            job(
                131,
                "amy",
                "reserved",
                "RUNNING",
                local(2026, 10, 5, 11, 50),
                local(2026, 10, 5, 12, 50),
                60,
                tres="gres/shard:8",
            ),
            job(
                125,
                "amy",
                "reserved",
                "PENDING",
                eligible=local(2026, 10, 7, 9, 0),
                limit_min=480,
                tres="gres/shard:20",
                hold=True,
                reason="JobHeldUser",
            ),
            job(
                126,
                "zoe",
                "reserved",
                "PENDING",
                eligible=local(2026, 10, 6, 9, 0),
                limit_min=1440,
                tres="gres/shard:30",
                reason="BeginTime",
            ),
            job(127, "zoe", "commons", "PENDING", limit_min=120, comment="gpu:10", reason="Resources"),
            job(
                128, "dora", "reserved", "PENDING", limit_min=240, tres="gres/shard:16", hold=True, reason="JobHeldUser"
            ),
        ]
    }
)
STATE = {
    "claims": [{"id": 123, "user": "zoe", "request_mib": 40960, "grant_mib": 34816, "state": "waiting"}],
    "bookings": [
        {"id": 124, "user": "amy", "shards": 40, "state": "running", "active": True, "guarantee_mib": 32768},
        {"id": 131, "user": "amy", "shards": 8, "state": "running", "active": False},
    ],
}
NOTES = {
    125: {
        "note": "thesis runs",
        "has_command": 1,
        "protect_reason": "loads data for 2 h",
        "protected": 0,
        "start": None,
    },
    126: {"note": "sweep", "has_command": 0, "protect_reason": "ramps up", "protected": 1, "start": None},
    128: {"note": None, "has_command": 0, "start": local(2026, 10, 9, 8, 0)},
}


def test_items_from_squeue_and_state():
    items = {i["id"]: i for i in gd.build_items(gd.parse_squeue_json(SQUEUE_ITEMS), STATE, NOTES, "zoe")}
    assert sorted(items) == [123, 124, 125, 126, 127, 128, 129, 131]
    assert items[123] == {
        "id": 123,
        "user": "zoe",
        "kind": "claim",
        "request_gb": 40,
        "grant_gb": 34.0,
        "state": "waiting",
        "start": local(2026, 10, 5, 11, 0),
        "end": local(2026, 10, 6, 11, 0),
        "note": None,
        "has_command": False,
        "protect": None,
        "protected": False,
        "card": 0,
        "cores": None,
        "mine": True,
    }
    assert items[124]["kind"] == "booking" and items[124]["state"] == "active"
    assert items[124]["grant_gb"] == 32 and not items[124]["mine"]
    assert items[131]["state"] == "running"
    assert items[129]["state"] == "running" and items[129]["grant_gb"] is None
    assert items[125]["state"] == "pending" and items[125]["note"] == "thesis runs"
    assert items[125]["has_command"] is True
    assert items[125]["end"] == local(2026, 10, 7, 17, 0)
    assert items[126]["state"] == "approved" and items[126]["mine"]
    assert (items[125]["protect"], items[125]["protected"]) == ("loads data for 2 h", False)
    assert (items[126]["protect"], items[126]["protected"]) == ("ramps up", True)
    assert (items[128]["protect"], items[128]["protected"]) == (None, False)
    assert items[127]["kind"] == "claim" and items[127]["state"] == "pending"
    assert items[127]["start"] is None and items[127]["end"] is None
    assert items[128]["state"] == "pending"
    assert items[128]["start"] == local(2026, 10, 9, 8, 0)
    assert items[128]["end"] == local(2026, 10, 9, 12, 0)


def test_items_sorted_by_start_unknown_last():
    ids = [i["id"] for i in gd.build_items(gd.parse_squeue_json(SQUEUE_ITEMS), STATE, NOTES, "zoe")]
    assert ids == [124, 123, 129, 131, 126, 125, 128, 127]


def test_booked_windows_take_approved_and_running_bookings():
    items = gd.build_items(gd.parse_squeue_json(SQUEUE_ITEMS), STATE, NOTES, "zoe")
    windows = sorted(gd.booked_windows(items, NOW))
    assert [w[2] for w in windows] == [40, 8, 30]
    item = next(i for i in items if i["id"] == 125)
    start, end = gd.window(item, NOW)
    assert gd.peak_gb(start, end, item["request_gb"], windows) == 60


def test_pending_booking_start_falls_back_to_eligible_time():
    rows = gd.parse_squeue_json(
        json.dumps(
            {
                "jobs": [
                    job(
                        40,
                        "bob",
                        "reserved",
                        "PENDING",
                        eligible=NOW - 600,
                        limit_min=60,
                        tres="gres/shard:10",
                        hold=True,
                        reason="JobHeldUser",
                    ),
                    job(
                        41,
                        "bob",
                        "reserved",
                        "PENDING",
                        limit_min=60,
                        tres="gres/shard:10",
                        hold=True,
                        reason="JobHeldUser",
                    ),
                ]
            }
        )
    )
    items = gd.build_items(rows, {}, {}, None)
    assert items[0]["id"] == 40 and items[0]["start"] == NOW - 600
    assert items[0]["end"] == NOW - 600 + 3600
    assert items[1]["id"] == 41 and items[1]["start"] is None
    assert gd.overdue(items[0]["start"], NOW) and gd.overdue(items[1]["start"], NOW)
    assert not gd.overdue(NOW + 60, NOW)


def test_check_job_refuses_changed_owner_or_kind():
    rows = gd.parse_squeue_json(SQUEUE_25_11)
    by_id = {r["id"]: r for r in rows}
    assert gd.check_job(by_id[3], 3, "booking", "alice") is by_id[3]
    assert api_error(gd.check_job, by_id[3], 3, "booking", "mallory")[0] == 409
    assert api_error(gd.check_job, by_id[3], 3, "claim", "alice")[0] == 409
    assert api_error(gd.check_job, by_id[16], 16, "claim", "bob")[0] == 409
    assert api_error(gd.check_job, None, 5, "booking", "alice")[0] == 404


def modify_case(job_id, gb=None, dur=None):
    rows = {r["id"]: r for r in gd.parse_squeue_json(SQUEUE_ITEMS)}
    items = {i["id"]: i for i in gd.build_items(list(rows.values()), STATE, NOTES, None)}
    return gd.modify_plan(items[job_id], rows[job_id], gb, dur, 3 * 3600, [88], NOW)


def modify_refusal(*args, **kw):
    try:
        modify_case(*args, **kw)
    except gd.ApiError as e:
        return e.status, str(e)
    raise AssertionError("modify was not refused")


def test_modify_shrinks_a_running_booking_through_the_watchdog_and_its_time_through_slurm():
    assert modify_case(124, gb=16) == ([], {}, 16 * 1024)
    assert modify_case(124, dur=12 * 3600) == (["TimeLimit=720"], {"end": local(2026, 10, 5, 22, 0)}, None)
    assert modify_refusal(124, gb=33) == (
        409,
        "booking 124 holds 32 GB, a booking can only get smaller, book again for more memory",
    )
    assert modify_refusal(124, dur=4 * 86400)[1].startswith("booking 124 runs 3d, a booking can only")
    assert modify_refusal(124, dur=3600)[1].startswith("booking 124 started")


def test_modify_shrinks_a_pending_booking_in_slurm():
    assert modify_case(125, gb=8, dur=4 * 3600) == (
        ["TimeLimit=240", "TresPerNode=gres/shard:8"],
        {"end": local(2026, 10, 7, 13, 0), "request_mib": 8 * 1024},
        None,
    )
    assert modify_refusal(125, gb=21)[0] == 409


def test_modify_resizes_and_extends_a_claim_up_to_the_claim_maximum():
    assert modify_case(123, gb=60, dur=3 * 3600) == (
        ["TimeLimit=180", "Comment=gpu:60"],
        {"end": local(2026, 10, 5, 14, 0), "request_mib": 60 * 1024},
        None,
    )
    assert modify_refusal(123, dur=4 * 3600) == (
        409,
        "claims of zoe run at most 3h from their start right now, claim again when it ends",
    )
    assert modify_refusal(123, gb=89)[1] == "89 GB is more than the 88 GB pool for claims and bookings"


def test_cancel_marks_running_jobs_done():
    rows = {r["id"]: r for r in gd.parse_squeue_json(SQUEUE_25_11)}
    assert gd.cancelled_state(rows[3]) == "cancelled"
    assert gd.cancelled_state(rows[2]) == "done"


def test_registered_table_state():
    items = {i["id"]: i for i in gd.build_items(gd.parse_squeue_json(SQUEUE_ITEMS), STATE, NOTES, None)}
    assert gd.table_state(items[125]) == "pending"
    assert gd.table_state(items[126]) == "approved"
    assert gd.table_state(items[124]) == "running"
    assert gd.table_state(items[127]) == "pending"
    assert gd.table_state(items[129]) == "running"


def test_whois_domain_login_maps_through_the_logins_file():
    data = {
        "Node": {"Name": "laptop.example.", "Tags": None},
        "UserProfile": {"ID": 3, "LoginName": "zoe@example.org", "DisplayName": "Zoe"},
    }
    assert gd.whois_identity(data, {"zoe@example.org": "zoe"}) == {"user": "zoe", "tags": []}
    assert gd.whois_identity(data, {"zoe@example.org": "zoe2"}) == {"user": "zoe2", "tags": []}
    assert gd.whois_identity(data, {}) is None


def test_whois_outside_login_maps_through_the_logins_file():
    data = {
        "Node": {"Name": "macbook-air-4.", "Tags": None},
        "UserProfile": {"ID": 7, "LoginName": "Nina@example.org", "DisplayName": "Nina"},
    }
    logins = {"nina@example.org": "nina", "zoe@example.org": "zoe"}
    assert gd.whois_identity(data, logins) == {"user": "nina", "tags": []}
    assert gd.whois_identity(data, {}) is None


def test_whois_tagged_node():
    data = {
        "Node": {"Name": "kiosk.example.", "Tags": ["tag:kiosk"]},
        "UserProfile": {"ID": 0, "LoginName": "tagged-devices", "DisplayName": "Tagged Devices"},
    }
    assert gd.whois_identity(data, {}) == {"user": "tag:kiosk", "tags": ["tag:kiosk"]}
    untagged = {"Node": {"Tags": []}, "UserProfile": {"LoginName": "tagged-devices"}}
    assert gd.whois_identity(untagged, {}) is None


def test_tag_identity_known_only_when_admin_tag():
    cfg = gd.load_config(None)
    cfg["admin_tags"] = ["tag:kiosk"]
    assert gd.make_identity(cfg, "tag:kiosk", ["tag:kiosk"]) == {
        "user": "tag:kiosk",
        "tags": ["tag:kiosk"],
        "known": True,
        "admin": True,
    }
    ci = gd.make_identity(cfg, "tag:ci", ["tag:ci"])
    assert ci["known"] is False and ci["admin"] is False


def test_registration_counts_once_per_submission():
    assert gd.registered(1000.0, 1000.0) and gd.registered(1030.0, 1000.0)
    assert not gd.registered(None, 1000.0)
    assert not gd.registered(500.0, 1000.0)
    assert gd.registered(500.0, None)


def test_mesh_logins_map_only_to_mesh_groups():
    cfg = gd.load_config(None)
    cfg["groups"] = {"users": [MY_GROUP], "mesh": ["dibs-test-no-such-group"], "admins": ["dibs-test-no-such-group"]}
    assert gd.make_identity(cfg, ME, [])["known"] is True
    assert gd.make_identity(cfg, ME, [], mesh=True)["known"] is False
    cfg["groups"]["mesh"] = [MY_GROUP]
    assert gd.make_identity(cfg, ME, [], mesh=True)["known"] is True
    cfg["groups"]["mesh"] = []
    cfg["admin_users"] = [ME]
    assert gd.make_identity(cfg, ME, [], mesh=True) == {"user": ME, "tags": [], "known": True, "admin": True}


def test_own_mesh_address_is_refused():
    import ipaddress

    own = {ipaddress.ip_address("100.64.0.7"), ipaddress.ip_address("fd7a:115c:a1e0::7")}
    for ip in own:
        status, msg = api_error(gd.check_mesh_peer, ip, own)
        assert status == 403 and "unix socket or localhost" in msg
    assert gd.check_mesh_peer(ipaddress.ip_address("100.64.0.8"), own) is None
    assert api_error(gd.check_mesh_peer, ipaddress.ip_address("100.64.0.8"), None)[0] == 403


def test_sbatch_procless_claim():
    argv = gd.sbatch_argv("/home/zoe", "claim", 40, 90)
    assert argv == [
        "/usr/bin/sbatch",
        "--parsable",
        "-p",
        "commons",
        "-J",
        "gpu-claim",
        "--comment=gpu:40",
        "--time=90",
        "--cpus-per-task=1",
        "--mem=100M",
        "--output=/dev/null",
        "--export=NONE",
        "--wrap=exec sleep infinity",
    ]
    later = gd.sbatch_argv("/home/zoe", "claim", 40, 90, "now+3600")
    assert later[7:9] == ["--time=90", "--begin=now+3600"]


def test_sbatch_procless_booking():
    argv = gd.sbatch_argv("/home/amy", "booking", 40, 1440, "now+86400")
    assert argv == [
        "/usr/bin/sbatch",
        "--parsable",
        "-p",
        "reserved",
        "-J",
        "gpu-booking",
        "--gres=shard:40",
        "--time=1440",
        "--begin=now+86400",
        "--cpus-per-task=1",
        "--mem=100M",
        "--output=/dev/null",
        "--export=NONE",
        "--wrap=exec sleep infinity",
    ]


def test_sbatch_booking_with_command():
    command = ["python", "train.py", "--name", "it's"]
    argv = gd.sbatch_argv("/home/amy", "booking", 40, 1440, "now+86400", command, "/home/amy/proj", None, 64)
    assert argv[:-1] == [
        "/usr/bin/sbatch",
        "--parsable",
        "-p",
        "reserved",
        "-J",
        "gpu-booking",
        "--gres=shard:40",
        "--time=1440",
        "--begin=now+86400",
        "--cpus-per-task=4",
        "--mem=64G",
        "--chdir=/home/amy/proj",
        "--output=/home/amy/dibs-%j.log",
        "--export=NONE",
    ]
    assert argv[-1].startswith("--wrap=exec bash -lc '")
    outer = shlex.split(argv[-1][len("--wrap=") :])
    assert outer[:3] == ["exec", "bash", "-lc"] and len(outer) == 4
    assert outer[3] == "exec dibs wait --exec $SLURM_JOB_ID -- " + shlex.join(command)
    assert shlex.split(outer[3]) == ["exec", "dibs", "wait", "--exec", "$SLURM_JOB_ID", "--"] + command
    claim = gd.sbatch_argv("/home/zoe", "claim", 10, 60, None, ["nvidia-smi"], None, 2, None)
    assert "--chdir=/home/zoe" in claim and "--cpus-per-task=2" in claim
    assert not any(a.startswith("--mem") for a in claim)


def test_sbatch_names_the_configured_cli():
    argv = gd.sbatch_argv("/home/amy", "booking", 40, 60, None, ["python", "train.py"], None, None, None, "rig")
    assert "--output=/home/amy/rig-%j.log" in argv
    assert shlex.split(shlex.split(argv[-1][len("--wrap=") :])[3])[:2] == ["exec", "rig"]
    assert gd.DEFAULTS["cli_name"] == "dibs"


def test_configured_cli_name_reaches_server_messages():
    def check(s):
        status, err = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "1h"})
        assert status == 403 and "admins submit from a shell on the box: rig claim/book there" in err["error"]
        text = gd.announcement(
            [{"id": 7, "user": "carol", "note": "x", "protect": None}],
            {},
            1000.0,
            "http://x/",
            lambda i: "20 GB",
            cli=s.app.cfg["cli_name"],
        )[0]
        assert "Approve: rig approve 7" in text

    with_server(check, cli_name="rig", groups={"users": [MY_GROUP], "mesh": [], "admins": [MY_GROUP]})


TCP_HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def tcp_row(n, local_addr, remote, st, uid, inode):
    return (
        f"   {n}: {local_addr} {remote} {st} 00000000:00000000 00:00000000 00000000 {uid:>5} "
        f"       0 {inode} 1 0000000000000000 20 4 30 10 -1\n"
    )


def test_loopback_peer_needs_full_four_tuple():
    tcp = TCP_HEADER + "".join(
        [
            tcp_row(0, "00000000:2116", "00000000:0000", "0A", 997, 11),
            tcp_row(1, "0100007F:2116", "0100007F:D431", "01", 997, 12),
            tcp_row(2, "0200007F:D431", "0100007F:2116", "01", 1666, 13),
            tcp_row(3, "0100007F:D431", "0100007F:2116", "06", 1777, 0),
            tcp_row(4, "0100007F:D431", "0100007F:2117", "01", 1888, 15),
            tcp_row(5, "0100007F:D431", "0100007F:2116", "01", 1001, 16),
            tcp_row(6, "0100007F:D432", "0100007F:2116", "01", 1999, 0),
        ]
    )
    tcp6 = TCP_HEADER + "".join(
        [
            tcp_row(
                0, "00000000000000000000000001000000:C350", "00000000000000000000000001000000:2116", "01", 1002, 21
            ),
            tcp_row(
                1, "0000000000000000FFFF00000100007F:C351", "0000000000000000FFFF00000100007F:2116", "01", 1003, 22
            ),
        ]
    )
    server = ("127.0.0.1", 0x2116)
    assert gd.loopback_peer_uid([tcp, tcp6], ("127.0.0.1", 0xD431), server) == 1001
    assert gd.loopback_peer_uid([tcp, tcp6], ("127.0.0.2", 0xD431), server) == 1666
    assert gd.loopback_peer_uid([tcp, tcp6], ("127.0.0.1", 0xD432), server) is None
    assert gd.loopback_peer_uid([tcp, tcp6], ("::1", 0xC350), ("::1", 0x2116)) == 1002
    assert gd.loopback_peer_uid([tcp, tcp6], ("::ffff:127.0.0.1", 0xC351), server) == 1003
    assert gd.loopback_peer_uid([tcp, tcp6], ("127.0.0.1", 0x1234), server) is None


def test_host_and_origin_parsing():
    allowed = {"localhost", "127.0.0.1", "[::1]", "box1", "box1.example.org", "100.64.0.7"}
    for ok in (
        "localhost",
        "localhost:8470",
        "127.0.0.1:8470",
        "[::1]:8470",
        "[::1]",
        "BOX1:8470",
        "box1.example.org",
        "100.64.0.7:8470",
    ):
        assert gd.host_allowed(ok, allowed), ok
    for bad in (
        None,
        "",
        "evil.example",
        "evil.example:8470",
        "127.0.0.1:x",
        "127.0.0.1:8470:1",
        "[::1",
        "box1.evil.example",
        "localhost.:8470",
    ):
        assert not gd.host_allowed(bad, allowed), bad
    assert gd.origin_allowed("http://box1:8470", allowed)
    assert gd.origin_allowed("https://localhost", allowed)
    for bad in (
        "null",
        "http://evil.example",
        "file://",
        "http://user@localhost",
        "http://localhost/path",
        "ftp://localhost",
    ):
        assert not gd.origin_allowed(bad, allowed), bad


def test_gb_hours_count_polled_rows_in_any_state():
    now = local(2026, 10, 5, 12, 0)
    base = {"user": "amy", "start": now - 4 * H, "end": now - 2 * H, "request_mib": 10240, "grant_avg_mib": None}
    assert gd.gb_hours(dict(base, state="cancelled", polls=3), now) == 20.0
    assert gd.gb_hours(dict(base, state="auto_cancel", polls=1), now) == 20.0
    assert gd.gb_hours(dict(base, state="done", polls=0), now) == 0.0
    assert gd.gb_hours(dict(base, state="running", polls=5, start=None), now) == 0.0


def test_history_totals():
    now = local(2026, 10, 5, 12, 0)
    rows = [
        {
            "user": "amy",
            "kind": "booking",
            "state": "done",
            "start": now - 10 * H,
            "end": now - 6 * H,
            "request_mib": 40960,
            "grant_avg_mib": None,
            "idle_pct": 25,
            "polls": 48,
        },
        {
            "user": "amy",
            "kind": "claim",
            "state": "running",
            "start": now - 2 * H,
            "end": now + 2 * H,
            "request_mib": 10240,
            "grant_avg_mib": 10240,
            "idle_pct": None,
            "polls": 24,
        },
        {
            "user": "zoe",
            "kind": "booking",
            "state": "denied",
            "start": now + H,
            "end": now + 2 * H,
            "request_mib": 10240,
            "polls": 0,
        },
    ]
    totals = gd.history_totals(rows, [{"user": "zoe", "mib": 24 * 1024}], now, 5, {"amy": -0.5})
    assert totals == [
        {
            "user": "amy",
            "claims": 1,
            "booked_gb_hours": 180.0,
            "idle_gb_hours": 40.0,
            "unreserved_gb_hours": 0.0,
            "idle_pct": 22,
            "waste": -0.5,
        },
        {
            "user": "zoe",
            "claims": 0,
            "booked_gb_hours": 0.0,
            "idle_gb_hours": 0.0,
            "unreserved_gb_hours": 2.0,
            "idle_pct": None,
            "waste": None,
        },
    ]


def test_claim_waste_decays_and_skips_thin_histories():
    now = local(2026, 10, 5, 12, 0)
    week = 7 * 86400

    def buckets(user, ts, gb, idle, n):
        return [{"user": user, "ts": ts - i * 300, "grant_mib": gb * 1024, "sm_idle_pct": idle} for i in range(n)]

    samples = (
        buckets("busy", now, 60, 0, 12)
        + buckets("idle", now, 60, 100, 12)
        + buckets("half", now, 60, 50, 12)
        + buckets("thin", now, 40, 100, 12)
        + buckets("reformed", now, 60, 0, 12)
        + buckets("reformed", now - week, 120, 100, 12)
    )
    waste = gd.claim_waste(samples, now, 5)
    assert waste["busy"] == -1.0 and waste["idle"] == 1.0 and waste["half"] == 0.0
    assert "thin" not in waste
    assert waste["reformed"] == 0.0


def test_claim_cap_follows_busy_share_around_the_target():
    base = 3 * H
    assert gd.claim_cap_s(None, base) == base
    assert gd.claim_cap_s(0.0, base) == base
    assert gd.claim_cap_s(1.0, base) == 1 * H
    assert gd.claim_cap_s(0.5, base) == 2 * H
    assert gd.claim_cap_s(-0.4, base) == 4.5 * H
    assert gd.claim_cap_s(-0.8, base) == 6 * H
    assert gd.claim_cap_s(-1.0, base) == 6 * H
    assert gd.claim_cap_s(0.02, base) == 2.75 * H
    assert gd.claim_cap_s(-0.02, base) == base


def test_claim_caps_file_lists_known_users_in_minutes():
    uids = {"ann": 1001, "bob": 1002}
    assert gd.claim_caps_text({"bob": 6 * H, "ann": 9900, "gone": H}, uids.get) == "1001 165\n1002 360\n"
    assert gd.claim_caps_text({}, uids.get) == ""


def test_history_hides_other_users_commands():
    rows = [
        {"job_id": 1, "user": "amy", "command": "python train.py --token s3cret"},
        {"job_id": 2, "user": ME, "command": "python mine.py"},
    ]
    plain_user = {"user": ME, "tags": [], "known": True, "admin": False}
    admin = {"user": "root-admin", "tags": [], "known": True, "admin": True}
    assert [r["command"] for r in gd.visible_rows(rows, plain_user)] == [None, "python mine.py"]
    assert [r["command"] for r in gd.visible_rows(rows, admin)] == [rows[0]["command"], "python mine.py"]
    assert rows[0]["command"] == "python train.py --token s3cret"


def test_ended_items_map_table_rows_and_skip_live_jobs():
    now = local(2026, 10, 5, 12, 0)
    rows = [
        {
            "job_id": 7,
            "user": "amy",
            "kind": "booking",
            "request_mib": 40960,
            "grant_avg_mib": None,
            "note": "sweep",
            "has_command": 1,
            "protect_reason": "ramps up",
            "protected": 1,
            "start": now - 10 * H,
            "end": now - 6 * H,
            "state": "done",
            "card": 1,
            "cores": None,
        },
        {
            "job_id": 8,
            "user": ME,
            "kind": "claim",
            "request_mib": 10240,
            "grant_avg_mib": 7373,
            "note": None,
            "has_command": 0,
            "protect_reason": None,
            "protected": 0,
            "start": now - 3 * H,
            "end": now - 2 * H,
            "state": "cancelled",
            "card": None,
            "cores": None,
        },
        {
            "job_id": 9,
            "user": ME,
            "kind": "booking",
            "request_mib": 10240,
            "grant_avg_mib": 10240,
            "note": None,
            "has_command": 0,
            "protect_reason": None,
            "protected": 0,
            "start": now - H,
            "end": now + H,
            "state": "running",
            "card": 0,
        },
    ]
    assert gd.ended_items(rows, {9}, ME) == [
        {
            "id": 7,
            "user": "amy",
            "kind": "booking",
            "request_gb": 40,
            "grant_gb": None,
            "state": "done",
            "start": now - 10 * H,
            "end": now - 6 * H,
            "note": "sweep",
            "has_command": True,
            "protect": "ramps up",
            "protected": True,
            "card": 1,
            "cores": None,
            "mine": False,
        },
        {
            "id": 8,
            "user": ME,
            "kind": "claim",
            "request_gb": 10,
            "grant_gb": 7.2,
            "state": "cancelled",
            "start": now - 3 * H,
            "end": now - 2 * H,
            "note": None,
            "has_command": False,
            "protect": None,
            "protected": False,
            "card": None,
            "cores": None,
            "mine": True,
        },
    ]


def test_history_rows_carry_protect_and_protected():
    row = {"job_id": 7, "user": "amy", "note": "sweep", "protect_reason": "ramps up", "protected": 1, "state": "done"}
    assert gd.protection(row) == {
        "job_id": 7,
        "user": "amy",
        "note": "sweep",
        "state": "done",
        "protect": "ramps up",
        "protected": True,
    }
    plain_row = dict(row, protect_reason=None, protected=0)
    assert gd.protection(plain_row)["protect"] is None and gd.protection(plain_row)["protected"] is False


def test_upsert_replaces_rows_of_reused_job_ids():
    sql = gd.UPSERT
    updates = sql.split("ON DUPLICATE KEY UPDATE", 1)[1]
    for col in ("state", "`start`", "`end`"):
        assert f"{col} = IF(`user` <> VALUES(`user`), VALUES({col}), {col})" in updates, col
    assert updates.rstrip().endswith("`user` = VALUES(`user`)")
    assert "protect_reason = VALUES(protect_reason), protected = 0," in updates
    assert sql.split("VALUES", 1)[0].count(",") + 1 == sql.split("ON DUPLICATE", 1)[0].count("%s")


def test_schema_adds_guarantee_columns_idempotently():
    text = (ROOT / "sql/schema.sql").read_text()
    assert "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS protect_reason TEXT NULL;" in text
    assert "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS protected TINYINT(1) NOT NULL DEFAULT 0;" in text
    assert "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS limit_mib INT NULL;" in text
    assert text.index("CREATE TABLE IF NOT EXISTS decisions") < text.index("ALTER TABLE")


def notify_script(tmp, code=0, stderr=""):
    """An executable notify command that appends its argument count and stdin as one JSON line to a log."""
    calls = tmp / "calls"
    script = tmp / "notify"
    script.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"open({str(calls)!r}, 'a').write(json.dumps([len(sys.argv) - 1, json.load(sys.stdin)]) + '\\n')\n"
        f"sys.stderr.write({stderr!r})\nsys.exit({code})\n"
    )
    script.chmod(0o755)
    return str(script), calls


def test_outbox_drain_removes_bad_entries_without_delivering():
    with tempfile.TemporaryDirectory() as tmp:
        box = Path(tmp) / "outbox"
        box.mkdir()
        (box / "link.json").symlink_to("/etc/passwd")
        os.mkfifo(box / "fifo.json")
        (box / "dir.json").mkdir()
        (box / "big.json").write_text(json.dumps({"to": ME, "text": "x" * 20000}))
        (box / "broken.json").write_text("{not json")
        (box / "list.json").write_text("[]")
        (box / "stranger.json").write_text(json.dumps({"to": "root", "text": "hi"}))
        (box / "long.json").write_text(json.dumps({"to": ME, "text": "x" * 8001}))
        (box / "subject.json").write_text(json.dumps({"to": ME, "subject": "a\nBcc: x", "text": "hi"}))
        (box / "number.json").write_text(json.dumps({"to": ME, "text": 5}))
        sent = Path(tmp) / "sent.json"
        notify, calls = notify_script(Path(tmp))
        assert outbox.drain(str(box), os.getuid(), {ME}, notify, str(sent)) == (0, 10)
        assert list(box.iterdir()) == []
        assert json.loads(sent.read_text()) == {}
        assert not calls.exists()


def test_outbox_read_entry_checks_owner_and_type():
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "ok.json").write_text('{"to": "admins", "text": "hi"}')
        (Path(tmp) / "link.json").symlink_to(Path(tmp) / "ok.json")
        fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
        try:
            assert outbox.read_entry(fd, "ok.json", os.getuid()) == b'{"to": "admins", "text": "hi"}'
            assert "owned by uid" in raises(outbox.read_entry, fd, "ok.json", os.getuid() + 1)
            try:
                outbox.read_entry(fd, "link.json", os.getuid())
                raise AssertionError("a symlink was followed")
            except OSError:
                pass
        finally:
            os.close(fd)


def test_outbox_parse_message_recipients():
    assert outbox.parse_message(b'{"to": "admins", "text": "hi"}', set()) == ("admins", "", "hi")
    msg = json.dumps({"to": ME, "subject": "[box GPU]", "text": "approved"}).encode()
    assert outbox.parse_message(msg, {ME}) == (ME, "[box GPU]", "approved")
    assert "neither admins nor a user of the groups" in raises(outbox.parse_message, msg, set())
    assert ME in outbox.members([MY_GROUP])


def test_post_writes_through_the_tmp_dir():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = gd.load_config(None)
        cfg.update(
            outbox=str(Path(tmp) / "outbox"), outbox_tmp=str(Path(tmp) / "tmp"), slurm=False, db=None, tailscale=False
        )
        os.mkdir(cfg["outbox"])
        os.mkdir(cfg["outbox_tmp"])
        gd.App(cfg).mail(ME, "GPU booking 5 approved", "body")
        assert os.listdir(cfg["outbox_tmp"]) == []
        (entry,) = Path(cfg["outbox"]).iterdir()
        assert entry.stat().st_mode & 0o777 == 0o600
        assert json.loads(entry.read_text())["to"] == ME


def test_push_snapshot_keeps_current_and_coming_items():
    state = {
        "ts": NOW,
        "pressure": True,
        "cards": [
            {
                "index": 0,
                "total_mib": 98304,
                "used_mib": 41472,
                "pool_mib": 90112,
                "users": {"amy": {"used_mib": 2048}, "bob": {"used_mib": 0}, "carol": {"used_mib": 512}},
            },
            {
                "index": 1,
                "total_mib": 12288,
                "used_mib": 1024,
                "pool_mib": 10240,
                "users": {"amy": {"used_mib": 1024}, "bob": {"used_mib": 0}},
            },
        ],
    }
    items = [
        {
            "id": 1,
            "user": "amy",
            "kind": "claim",
            "state": "running",
            "request_gb": 30,
            "grant_gb": 24.5,
            "start": NOW - H,
            "end": NOW + H,
            "note": "private",
            "has_command": True,
            "mine": False,
        },
        {
            "id": 2,
            "user": "bob",
            "kind": "booking",
            "state": "approved",
            "request_gb": 40,
            "grant_gb": None,
            "start": NOW + 2 * H,
            "end": NOW + 5 * H,
            "note": None,
            "has_command": False,
            "mine": False,
        },
        {
            "id": 3,
            "user": "carol",
            "kind": "claim",
            "state": "running",
            "request_gb": 5,
            "grant_gb": 5,
            "start": NOW - 3 * H,
            "end": NOW - 60,
            "note": None,
            "has_command": False,
            "mine": False,
        },
    ]
    disk = {"used_gb": 10.0, "total_gb": 100.0}
    snap = gd.push_snapshot(state, items, 98, disk, NOW)
    assert snap["pool_gb"] == 98
    assert (snap["disk"], snap["pressure"], snap["users_on_gpu"]) == (disk, True, 2)
    assert [i["user"] for i in snap["items"]] == ["amy", "bob"]
    assert set(snap["items"][0]) == {"user", "kind", "state", "request_gb", "grant_gb", "start", "end"}
    assert gd.push_snapshot({}, [], 88, None, NOW)["pressure"] is False


def test_disk_usage_counts_each_filesystem_once_and_skips_missing_paths():
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "sub").mkdir()
        d = gd.disk_usage([tmp, str(Path(tmp) / "sub"), str(Path(tmp) / "missing")])
        st = os.statvfs(tmp)
        assert abs(d["used_gb"] - (st.f_blocks - st.f_bfree) * st.f_frsize / 2**30) < 0.2
        assert abs(d["total_gb"] - (st.f_blocks - st.f_bfree + st.f_bavail) * st.f_frsize / 2**30) < 0.2

    assert gd.disk_usage([str(Path(tmp) / "missing")]) is None


def test_push_posts_the_snapshot_with_the_bearer_token_at_most_every_push_s():
    seen = []

    class Target(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.headers["Authorization"], json.loads(body)))
            self.send_response(204)
            self.end_headers()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Target)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "state.json").write_text(json.dumps({"ts": NOW}))
            (tmp / "token").write_text("machine-token\n")
            cfg = gd.load_config(None)
            cfg.update(
                outbox=str(tmp),
                outbox_tmp=str(tmp),
                slurm=False,
                db=None,
                state=str(tmp / "state.json"),
                disks=[str(tmp)],
                push=[{"url": f"http://127.0.0.1:{server.server_address[1]}/x", "token_file": str(tmp / "token")}],
            )
            app = gd.App(cfg)
            app.push_state(NOW, [])
            app.push_state(NOW + 30, [])
            app.push_state(NOW + 61, [])
            assert [auth for auth, _ in seen] == ["Bearer machine-token"] * 2
            assert seen[0][1]["ts"] == NOW and seen[0][1]["disk"]["total_gb"] > 0
            assert gd.DEFAULTS["push"] == [] and gd.DEFAULTS["push_s"] == 60
    finally:
        server.shutdown()
        server.server_close()


def test_default_paths_are_where_the_companions_use_them():
    assert gd.DEFAULTS["inbox"] == chat.INBOX and gd.DEFAULTS["inbox_uid"] == 0
    assert gd.DEFAULTS["outbox"] == outbox.OUTBOX
    assert gd.DEFAULTS["tailscale"] is False and gd.DEFAULTS["db"] == "dibs"


def test_example_config_uses_only_known_keys_and_one_24_gb_card():
    cfg = gd.load_config(str(ROOT / "examples/dashboard.json"))
    assert set(json.loads((ROOT / "examples/dashboard.json").read_text())) <= set(gd.DEFAULTS)
    assert gd.App(dict(cfg, db=None, outbox=None)).pools == [22]


def test_auto_cancel_rereads_the_job_first():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = gd.load_config(None)
        cfg.update(outbox=tmp, outbox_tmp=tmp, slurm=False, db=None, tailscale=False)
        item = {
            "id": 125,
            "user": "amy",
            "kind": "booking",
            "request_gb": 20,
            "state": "pending",
            "start": NOW - 60,
            "end": NOW + H,
            "note": None,
        }
        assert gd.App(cfg).auto_cancel(item) is False
        assert os.listdir(tmp) == []


@contextlib.contextmanager
def fake_tailscale(ip="100.64.0.1"):
    """A tailscale executable first on PATH that logs each call and answers ip, yielding the log path."""
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "calls"
        script = Path(tmp) / "bin" / "tailscale"
        script.parent.mkdir()
        script.write_text(f'#!/bin/sh\necho "$@" >> {log}\n[ "$1" = ip ] && echo {ip}\nexit 1\n')
        script.chmod(0o755)
        saved = os.environ["PATH"]
        os.environ["PATH"] = f"{script.parent}:{saved}"
        try:
            yield log
        finally:
            os.environ["PATH"] = saved


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect(self.path)


def exchange(conn, method, path, body=None, headers=None):
    hdrs = {"Content-Type": "application/json"} if body is not None else {}
    hdrs.update(headers or {})
    data = body if isinstance(body, (str, bytes)) or body is None else json.dumps(body)
    conn.request(method, path, data, hdrs)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    out = json.loads(raw) if resp.getheader("Content-Type", "").startswith("application/json") else raw
    return resp, out


def request(conn, method, path, body=None, headers=None):
    resp, out = exchange(conn, method, path, body, headers)
    return resp.status, out


class Server:
    """A real dibs-dashboard in this process, Slurm, tailscale and the database off, in a tmp dir."""

    def __init__(self, tmp, listener=None, **overrides):
        self.state = {
            "ts": time.time(),
            "host": "test",
            "hold": None,
            "pressure": False,
            "cards": [
                {"index": 0, "uuid": "GPU-test", "name": "Test GPU", "total_mib": 97887, "pool_mib": 90112, "users": {}}
            ],
            "claims": [],
            "bookings": [],
            "pending_kills": [],
            "warned_bookings": [],
        }
        (tmp / "state.json").write_text(json.dumps(self.state))
        (tmp / "index.html").write_text("<!doctype html><title>GPU</title>")
        for d in ("outbox", "tmp"):
            (tmp / d).mkdir()
        cfg = {
            "socket": str(tmp / "api.sock"),
            "port": 0,
            "listen": "127.0.0.1",
            "state": str(tmp / "state.json"),
            "page": str(tmp / "index.html"),
            "announced": str(tmp / "announced.json"),
            "outbox": str(tmp / "outbox"),
            "maintenance": str(tmp / "maintenance"),
            "maintenance_store": str(tmp / "maintenance.json"),
            "outbox_tmp": str(tmp / "tmp"),
            "slurm": False,
            "db": None,
            "tailscale": False,
            "groups": {"users": [MY_GROUP], "mesh": [], "admins": ["dibs-test-no-such-group"]},
            "admin_users": [],
        }
        cfg.update(overrides)
        (tmp / "config.json").write_text(json.dumps(cfg))
        self.app, self.servers = gd.make_servers(gd.load_config(str(tmp / "config.json")), listener)
        self.sock = cfg["socket"]
        self.port = self.servers[1].server_address[1]

    def unix(self):
        return UnixConnection(self.sock)

    def tcp(self):
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)

    def close(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()


def with_server(fn, listener=None, **overrides):
    with tempfile.TemporaryDirectory() as tmp:
        server = Server(Path(tmp), listener, **overrides)
        try:
            fn(server)
        finally:
            server.close()


def test_http_as_a_plain_user():
    def check(s):
        assert oct(os.stat(s.sock).st_mode & 0o777) == "0o666"
        assert request(s.unix(), "GET", "/api/v1/me") == (200, YOU)
        assert request(s.tcp(), "GET", "/api/v1/me") == (200, YOU)
        status, state = request(s.unix(), "GET", "/api/v1/state")
        assert status == 200 and state.pop("disk")["total_gb"] > 0
        assert state == dict(s.state, me=YOU, maintenance=[], cores=[], cli_name="dibs", colors=s.app.colors())
        assert request(s.unix(), "GET", "/api/v1/bookings?from=0&to=1") == (200, {"items": []})
        status, page = request(s.tcp(), "GET", "/")
        assert status == 200 and page.startswith(b"<!doctype html>")
        status, err = request(s.unix(), "GET", "/api/v1/nope")
        assert status == 404 and "GET /api/v1/state" in err["error"]
        status, err = request(s.unix(), "GET", "/static/app.js")
        assert status == 404 and "error" in err
        for method, path, body in (
            ("GET", "/api/v1/admin/pending", None),
            ("GET", "/api/v1/admin/decisions", None),
            ("POST", "/api/v1/admin/bookings/125/approve", {}),
            ("POST", "/api/v1/admin/bookings/125/deny", {"reason": "no"}),
        ):
            status, err = request(s.unix(), method, path, body)
            assert status == 403 and "admins only" in err["error"], (path, status, err)

    with_server(check)


def test_http_submission_errors():
    def check(s):
        status, err = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "forever"})
        assert status == 400 and "D-HH:MM:SS" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "0m"})
        assert status == 400 and "more than 0" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/bookings", {"gb": 10, "for": "8d"})
        assert status == 400 and "at most 7d for a booking" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/bookings", {"gb": 10, "for": "7d"})
        assert status == 400 and "tomorrow HH:MM" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/bookings", {"gb": 89, "for": "1h"})
        assert status == 409 and "88 GB" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/bookings", {"gb": 8, "for": "1h"})
        assert status == 400 and "tomorrow HH:MM" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/bookings", {"gb": 8, "for": "1h", "from": "tomorrow 10:00"})
        assert status == 400 and "note" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/claims", {"gb": "ten", "for": "1h"})
        assert status == 400 and '"gb"' in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "1h"})
        assert status == 409 and "Slurm off" in err["error"]
        status, err = request(s.unix(), "DELETE", "/api/v1/claims/123")
        assert status == 404 and "no claim 123" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/bookings/124", {})
        assert status == 400 and 'give "gb", "for" or both' in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/bookings/124", {"for": "soon"})
        assert status == 400 and "D-HH:MM:SS" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/claims/123", {"gb": 0})
        assert status == 400 and '"gb"' in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/claims/123", {"gb": 8})
        assert status == 404 and "no claim 123" in err["error"]

    with_server(check)


def test_http_as_an_admin():
    def check(s):
        assert request(s.unix(), "GET", "/api/v1/me") == (200, dict(YOU, admin=True))
        assert request(s.unix(), "GET", "/api/v1/admin/pending") == (200, {"items": []})
        assert request(s.unix(), "GET", "/api/v1/admin/decisions") == (200, {"items": []})
        assert request(s.unix(), "GET", "/api/v1/history") == (200, {"items": [], "totals": []})
        status, err = request(s.unix(), "POST", "/api/v1/admin/bookings/125/deny", {})
        assert status == 400 and "reason" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/admin/bookings/125/approve", {})
        assert status == 404 and "no booking 125" in err["error"]

    with_server(check, admin_users=[ME])


def test_tcp_refuses_foreign_host_and_origin():
    def check(s):
        here = f"127.0.0.1:{s.port}"
        for host in ("evil.example", f"evil.example:{s.port}", "127.0.0.1.evil.example"):
            status, err = request(s.tcp(), "GET", "/api/v1/me", headers={"Host": host})
            assert status == 403 and "is not this server" in err["error"], host
        status, err = request(s.tcp(), "GET", "/", headers={"Host": "evil.example"})
        assert status == 403
        for origin in ("http://evil.example", "null", f"http://evil.example:{s.port}"):
            status, err = request(s.tcp(), "GET", "/api/v1/me", headers={"Origin": origin})
            assert status == 403 and "Origin" in err["error"], origin
        assert (
            request(s.tcp(), "GET", "/api/v1/me", headers={"Host": f"localhost:{s.port}", "Origin": f"http://{here}"})[
                0
            ]
            == 200
        )
        assert (
            request(s.unix(), "GET", "/api/v1/me", headers={"Host": "evil.example", "Origin": "http://evil.example"})[0]
            == 200
        )

    with_server(check)


def test_state_carries_the_configured_dashboard_url():
    def check(s):
        status, state = request(s.unix(), "GET", "/api/v1/state")
        assert status == 200 and state["dashboard_url"] == "https://box1.example.org/reservations/"

    with_server(check, dashboard_url="https://box1.example.org/reservations/")


def ram_state(ts, mode="enforce"):
    claim = {"state": "active", "short_mib": 0, "start": ts - H, "end": ts + H, "wait_until": None}
    return {
        "ts": ts,
        "ram": {
            "mode": mode,
            "held_mib": 60000,
            "users": {ME: {"held_mib": 20000, "loan_mib": 1000}, "bob": {"held_mib": 40000, "loan_mib": 29760}},
            "claims": [
                dict(claim, id=1, user=ME, size_mib=8192, used_mib=8000, gpu_mib=None),
                dict(claim, id=2, user="bob", size_mib=4096, used_mib=1234, gpu_mib=20480),
            ],
            "stops": [
                {"ts": ts, "user": "bob", "program": "train.py", "claim": 1, "claimant": ME},
                {"ts": ts, "user": ME, "program": "jupyter-lab", "claim": 2, "claimant": "bob"},
            ],
        },
        "cpu": {
            "mode": mode,
            "pool_milli": 31000,
            "used_milli": 9000,
            "users": {ME: {"used_milli": 2000}, "bob": {"used_milli": 7000}},
            "claims": [{"id": 2, "user": "bob", "state": "active", "size_milli": 4000, "start": ts - H, "end": ts + H}],
        },
    }


def state_with_ram(doc, **overrides):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "ram.json"
        if doc is not None:
            path.write_text(json.dumps(doc))
        got = []
        with_server(
            lambda s: got.append((s.state, request(s.unix(), "GET", "/api/v1/state"))), ram_state=str(path), **overrides
        )
        written, (status, state) = got[0]
        assert status == 200
        return written, state


def test_state_without_usable_ram_state_is_the_watchdog_state_alone():
    now = time.time()
    broken = ram_state(now)
    del broken["ram"]["users"]
    for doc in (None, ram_state(now - 31), ram_state(now, "off"), broken, [], {"ts": None}, {"ts": now}):
        written, state = state_with_ram(doc)
        state.pop("disk")
        state.pop("colors")
        assert state == dict(written, me=YOU, maintenance=[], cores=[], cli_name="dibs"), doc


def test_live_numbers_keep_one_decimal_and_fixed_sizes_stay_whole():
    if shutil.which("node") is None:
        return
    page = (Path(gd.__file__).parent.parent / "web" / "index.html").read_text()
    names = ("size", "sizeNow", "some", "coresText", "coresNow")
    code = "\n".join(next(x for x in page.splitlines() if x.startswith(f"const {n} = ")) for n in names)
    code += """
    console.log(JSON.stringify([
      [22528, 10137, 1024, 0].map(sizeNow), [8000, 12700].map(coresNow), [22528, 90112, 97887].map(size),
      [1000, 31000].map(coresText), [0, 40, 60].map(v => some(v, sizeNow)),
    ]))"""
    done = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == [
        ["22.0 GB", "9.9 GB", "1.0 GB", "0.0 GB"],
        ["8.0 CPUs", "12.7 CPUs"],
        ["22 GB", "88 GB", "96 GB"],
        ["1 CPU", "31 CPUs"],
        ["-", "-", "0.1 GB"],
    ]


def person_colors(count, dark):
    page = (Path(gd.__file__).parent.parent / "web" / "index.html").read_text()
    start = page.index("function personColor(")
    code = page[start : page.index("\n}\n", start) + 3]
    code += f"console.log(JSON.stringify(Array.from({{ length: {count} }}, (_, i) => personColor(i + 1, {json.dumps(dark)}))))"
    return json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)


def test_people_never_share_or_change_a_color():
    if shutil.which("node") is None:
        return
    for dark in (False, True):
        colors = person_colors(81, dark)
        assert len(set(colors)) == 81 and all(re.fullmatch("#[0-9a-f]{6}", c) for c in colors)
        for count in (3, 9, 27):
            assert person_colors(count, dark) == colors[:count]


def test_people_have_the_agreed_colors():
    if shutil.which("node") is None:
        return
    light, dark = person_colors(30, False), person_colors(30, True)
    assert [light[n - 1] for n in (1, 2, 3, 10, 20, 30)] == [
        "#2f72cc",
        "#dc606b",
        "#6eb54e",
        "#03639a",
        "#ff8572",
        "#6ca636",
    ]
    assert [dark[n - 1] for n in (1, 2, 3, 10, 20, 30)] == [
        "#4386e2",
        "#f2747e",
        "#82ca63",
        "#0377b7",
        "#ffa99a",
        "#80ba4c",
    ]


def test_color_numbers_follow_the_age_of_the_account():
    uids = {"new": 1003, "old": 1001, "mid": 1002, "gone": None}
    app = gd.App({"proxy_users": []})
    app.box_users = lambda: sorted(uids)
    real, gd.user_uid = gd.user_uid, uids.get
    try:
        assert app.colors() == {"old": 1, "mid": 2, "new": 3, "gone": 4}
    finally:
        gd.user_uid = real


def test_an_admin_gets_the_ram_state_as_written():
    for mode in ("log", "enforce"):
        doc = ram_state(time.time(), mode)
        _, state = state_with_ram(doc, admin_users=[ME])
        assert state["ram"] == doc["ram"] and state["cpu"] == doc["cpu"]


def test_ram_shows_without_a_cpu_block():
    doc = ram_state(time.time())
    del doc["cpu"]
    _, state = state_with_ram(doc)
    assert "ram" in state and "cpu" not in state


def test_cpu_use_shows_without_share_and_claims():
    doc = ram_state(time.time())
    del doc["cpu"]["claims"]
    _, state = state_with_ram(doc, admin_users=[ME])
    assert state["cpu"] == doc["cpu"]
    _, state = state_with_ram(doc)
    assert state["ram"]["held_mib"] == 60000 and "claims" not in state["cpu"] and state["cpu"]["pool_milli"] == 31000
    assert state["cpu"]["users"] == {ME: doc["cpu"]["users"][ME]}


def test_a_plain_user_gets_totals_and_claims_but_no_use_of_others():
    doc = ram_state(time.time())
    _, state = state_with_ram(doc)
    ram, cpu = state["ram"], state["cpu"]
    assert ram["held_mib"] == 60000 and cpu["used_milli"] == 9000
    assert ram["users"] == {ME: doc["ram"]["users"][ME]} and cpu["users"] == {ME: doc["cpu"]["users"][ME]}
    assert [s["program"] for s in ram["stops"]] == ["jupyter-lab"]
    mine, bobs = ram["claims"]
    assert mine == doc["ram"]["claims"][0]
    assert bobs == {k: v for k, v in doc["ram"]["claims"][1].items() if k != "used_mib"}
    assert cpu["claims"] == doc["cpu"]["claims"]
    assert not {"40000", "29760", "1234", "7000"} & set(re.findall(r"\d+", json.dumps([ram, cpu])))


def test_forwarded_ip_is_the_last_entry_of_the_header():
    ip = ipaddress.ip_address
    assert gd.forwarded_ip("100.64.0.9") == ip("100.64.0.9")
    assert gd.forwarded_ip("10.1.1.1, 100.64.0.9") == ip("100.64.0.9")
    assert gd.forwarded_ip(" ::ffff:100.64.0.9 ") == ip("100.64.0.9")
    assert gd.forwarded_ip("fd7a:115c:a1e0::3") == ip("fd7a:115c:a1e0::3")
    for bad in ("", None, "unknown", "100.64.0.9:443", "100.64.0.9, evil"):
        assert gd.forwarded_ip(bad) is None, bad


def test_x_forwarded_for_from_a_plain_local_user_is_ignored():
    def check(s):
        for value in ("100.64.0.9", "8.8.8.8", "garbage"):
            assert request(s.tcp(), "GET", "/api/v1/me", headers={"X-Forwarded-For": value}) == (200, YOU)

    with_server(check)


def test_proxy_user_is_named_by_x_forwarded_for():
    def check(s):
        status, err = request(s.tcp(), "GET", "/api/v1/me")
        assert status == 403 and "no usable X-Forwarded-For" in err["error"]
        status, err = request(s.tcp(), "GET", "/api/v1/me", headers={"X-Forwarded-For": "100.64.0.9, bogus"})
        assert status == 403 and "no usable X-Forwarded-For" in err["error"]
        for local in ("127.0.0.1", "::1", "100.64.0.9, 127.0.0.1"):
            status, err = request(s.tcp(), "GET", "/api/v1/me", headers={"X-Forwarded-For": local})
            assert status == 403 and "the proxy serves the mesh" in err["error"], local
        for outside in ("8.8.8.8", "192.168.1.5", "100.64.0.9, 8.8.8.8"):
            status, err = request(s.tcp(), "GET", "/api/v1/me", headers={"X-Forwarded-For": outside})
            assert status == 403 and "neither loopback nor the mesh" in err["error"], outside
        assert request(s.unix(), "GET", "/api/v1/me", headers={"X-Forwarded-For": "8.8.8.8"}) == (200, YOU)

    with fake_tailscale():
        with_server(check, proxy_users=[ME], tailscale=True)


def test_without_tailscale_the_binary_is_never_run_and_the_mesh_is_never_mentioned():
    def check(s):
        assert request(s.unix(), "GET", "/api/v1/me") == (200, YOU)
        for forwarded in ("127.0.0.1", "100.64.0.9", "8.8.8.8"):
            status, err = request(s.tcp(), "GET", "/api/v1/me", headers={"X-Forwarded-For": forwarded})
            assert status == 403 and "mesh" not in err["error"] and "tailscale" not in err["error"], forwarded
        status, err = request(s.tcp(), "GET", "/api/v1/me", headers={"X-Forwarded-For": "100.64.0.9"})
        assert "ssh -L tunnel or the unix socket" in err["error"]
        status, err = request(s.tcp(), "GET", "/api/v1/me", headers={"Host": "evil.example"})
        assert status == 403 and "mesh" not in err["error"]

    def loopback(s):
        assert request(s.unix(), "GET", "/api/v1/me") == (200, YOU)
        assert request(s.tcp(), "GET", "/api/v1/me") == (200, YOU)

    with fake_tailscale() as calls:
        with_server(check, proxy_users=[ME])
        with_server(loopback)
        assert not calls.exists()


def test_proxy_user_is_capped_across_all_peers_only():
    def check(s):
        idle = []
        for _ in range(2):
            sock = socket.create_connection(("127.0.0.1", s.port))
            idle.append(sock)
        time.sleep(0.2)
        status, err = request(s.tcp(), "GET", "/api/v1/me", headers={"X-Forwarded-For": "8.8.8.8"})
        assert status == 403 and "neither loopback nor the mesh" in err["error"]
        for sock in idle:
            sock.close()

    with fake_tailscale():
        with_server(check, request_timeout_s=2, max_per_peer=2, proxy_users=[ME], tailscale=True)


def test_post_needs_json_content_type():
    def check(s):
        body = json.dumps({"gb": 10, "for": "1h", "plan": True})
        for conn in (s.tcp(), s.unix()):
            status, err = request(conn, "POST", "/api/v1/claims", body, {"Content-Type": "text/plain"})
            assert status == 415 and "application/json" in err["error"]
        status, err = request(
            s.tcp(), "POST", "/api/v1/claims", body, {"Content-Type": "application/x-www-form-urlencoded"}
        )
        assert status == 415
        status, out = request(
            s.tcp(), "POST", "/api/v1/claims", body, {"Content-Type": "application/json; charset=utf-8"}
        )
        assert status == 200 and out["gb"] == 10

    with_server(check)


def test_options_preflight_fails_without_cors():
    def check(s):
        resp, _ = exchange(
            s.tcp(),
            "OPTIONS",
            "/api/v1/claims",
            headers={"Origin": f"http://127.0.0.1:{s.port}", "Access-Control-Request-Method": "POST"},
        )
        assert resp.status >= 400
        assert not [h for h in resp.getheaders() if h[0].lower().startswith("access-control-")]

    with_server(check)


def test_every_response_forbids_framing():
    def check(s):
        for conn, method, path in (
            (s.tcp(), "GET", "/"),
            (s.tcp(), "GET", "/api/v1/me"),
            (s.tcp(), "GET", "/api/v1/nope"),
            (s.unix(), "GET", "/api/v1/admin/pending"),
            (s.tcp(), "OPTIONS", "/"),
        ):
            resp, _ = exchange(conn, method, path)
            assert resp.getheader("X-Frame-Options") == "DENY", path
            assert resp.getheader("Content-Security-Policy") == "frame-ancestors 'none'", path
            assert resp.getheader("X-Content-Type-Options") == "nosniff", path
            assert resp.getheader("Access-Control-Allow-Origin") is None

    with_server(check)


def test_plan_returns_numbers_only():
    def check(s):
        status, out = request(
            s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "90m", "from": "now+2h", "plan": True}
        )
        assert status == 200 and sorted(out) == ["begin_s", "gb", "minutes"]
        assert out["gb"] == 10 and out["minutes"] == 90 and 7190 <= out["begin_s"] <= 7200
        status, out = request(s.unix(), "POST", "/api/v1/claims", {"gb": 3, "for": "1h", "plan": True})
        assert status == 200 and out == {"gb": 3, "minutes": 60, "begin_s": None}
        start = time.time() + 26 * H
        iso = dt.datetime.fromtimestamp(start, dt.timezone(dt.timedelta(hours=-3))).isoformat()
        status, out = request(
            s.unix(),
            "POST",
            "/api/v1/bookings",
            {
                "gb": 40,
                "for": "3h",
                "from": iso,
                "note": "thesis",
                "plan": True,
                "command": ["python", "train.py"],
                "cwd": "/tmp",
            },
        )
        assert status == 200 and out["gb"] == 40 and out["minutes"] == 180
        assert abs(out["begin_s"] - 26 * H) <= 10
        status, err = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "1h", "plan": "yes"})
        assert status == 400 and "plan" in err["error"]

    with_server(check)


def test_claims_over_the_cap_are_cut_to_it():
    def check(s):
        status, out = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "1d", "plan": True})
        assert status == 200 and out["minutes"] == 180
        s.app.claim_caps = {ME: 9900}
        s.app.waste = {ME: 0.02}
        status, out = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "3h", "plan": True})
        assert status == 200 and out["minutes"] == 165
        status, out = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "2h", "plan": True})
        assert status == 200 and out["minutes"] == 120
        assert request(s.unix(), "GET", "/api/v1/me") == (200, dict(YOU, claim_waste=0.02, claim_max_s=9900))
        s.app.claim_caps = {ME: 6 * H}
        status, out = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "6h", "plan": True})
        assert status == 200 and out["minutes"] == 360

    with_server(check)


def test_admin_without_plan_is_told_to_use_the_shell():
    def check(s):
        status, err = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "1h"})
        assert status == 403 and "admins submit from a shell on the box" in err["error"]
        status, out = request(s.unix(), "POST", "/api/v1/claims", {"gb": 10, "for": "1h", "plan": True})
        assert status == 200 and out["minutes"] == 60

    with_server(check, groups={"users": [MY_GROUP], "mesh": [], "admins": [MY_GROUP]})


def test_registration_validates_before_looking_up_the_job():
    def check(s):
        status, err = request(s.unix(), "POST", "/api/v1/registrations", {"id": 5, "kind": "job"})
        assert status == 400 and '"claim" or "booking"' in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/registrations", {"id": "5", "kind": "claim"})
        assert status == 400 and '"id"' in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/registrations", {"id": 5, "kind": "booking", "note": "a\x1bb"})
        assert status == 400 and "control characters" in err["error"]
        status, err = request(
            s.unix(), "POST", "/api/v1/registrations", {"id": 5, "kind": "claim", "command": ["echo", "'" * 3000]}
        )
        assert status == 400 and "8000 characters" in err["error"]
        status, err = request(s.unix(), "POST", "/api/v1/registrations", {"id": 5, "kind": "claim"})
        assert status == 404 and "register right after sbatch" in err["error"]

    with_server(check)


def test_note_and_reason_refuse_control_characters():
    def check(s):
        base = {"gb": 8, "for": "1h", "from": "tomorrow 10:00", "plan": True}
        for note in ("line\nbreak", "bell\x07", "c1\x85", "x" * 501):
            status, err = request(s.unix(), "POST", "/api/v1/bookings", dict(base, note=note))
            assert status == 400 and "note" in err["error"], repr(note)
        assert request(s.unix(), "POST", "/api/v1/bookings", dict(base, note="x" * 500))[0] == 200
        for reason in ("no\r\nBcc: x", "x" * 501):
            status, err = request(s.unix(), "POST", "/api/v1/admin/bookings/125/deny", {"reason": reason})
            assert status == 400 and "reason" in err["error"], repr(reason)
        status, err = request(s.unix(), "POST", "/api/v1/admin/bookings/125/approve", {"reason": "ok\x00"})
        assert status == 400 and "reason" in err["error"]
        status, err = request(
            s.unix(), "POST", "/api/v1/admin/bookings/125/deny", {"reason": "no", "expect": "running"}
        )
        assert status == 400 and '"expect"' in err["error"]

    with_server(check, admin_users=[ME])


def test_protect_is_validated_like_note_and_only_for_bookings():
    def check(s):
        base = {"gb": 8, "for": "1h", "from": "tomorrow 10:00", "note": "sweep", "plan": True}
        for protect in ("line\nbreak", "bell\x07", "x" * 501, 5, ["x"]):
            status, err = request(s.unix(), "POST", "/api/v1/bookings", dict(base, protect=protect))
            assert status == 400 and '"protect"' in err["error"], repr(protect)
        for protect in (None, "", "  ", "loads data for 2 h", "x" * 500):
            assert request(s.unix(), "POST", "/api/v1/bookings", dict(base, protect=protect))[0] == 200, protect
        claim = {"gb": 8, "for": "1h", "plan": True}
        status, err = request(s.unix(), "POST", "/api/v1/claims", dict(claim, protect="ramps up"))
        assert status == 400 and "for bookings only" in err["error"]
        for protect in (None, "", " "):
            assert request(s.unix(), "POST", "/api/v1/claims", dict(claim, protect=protect))[0] == 200
        status, err = request(s.unix(), "POST", "/api/v1/registrations", {"id": 5, "kind": "claim", "protect": "x"})
        assert status == 400 and "for bookings only" in err["error"]
        status, err = request(
            s.unix(), "POST", "/api/v1/registrations", {"id": 5, "kind": "booking", "protect": "a\x1bb"}
        )
        assert status == 400 and "control characters" in err["error"]
        status, err = request(
            s.unix(), "POST", "/api/v1/registrations", {"id": 5, "kind": "booking", "protect": "ramps up"}
        )
        assert status == 404 and "register right after sbatch" in err["error"]
        assert request(s.unix(), "POST", "/api/v1/registrations", {"id": 5, "kind": "claim", "protect": ""})[0] == 404

    with_server(check)


def test_approve_takes_protected_as_a_boolean():
    def check(s):
        for value in ("yes", 1, 0, "true"):
            status, err = request(s.unix(), "POST", "/api/v1/admin/bookings/125/approve", {"protected": value})
            assert status == 400 and '"protected" must be true or false' in err["error"], value
        for value in (True, False, None):
            status, err = request(s.unix(), "POST", "/api/v1/admin/bookings/125/approve", {"protected": value})
            assert status == 404 and "no booking 125" in err["error"], value

    with_server(check, admin_users=[ME])


def test_from_and_since_caps():
    def check(s):
        status, err = request(
            s.unix(), "POST", "/api/v1/claims", {"gb": 8, "for": "1h", "from": "now+91d", "plan": True}
        )
        assert status == 400 and "90 days" in err["error"]
        assert (
            request(s.unix(), "POST", "/api/v1/claims", {"gb": 8, "for": "1h", "from": "now+89d", "plan": True})[0]
            == 200
        )
        for path in ("/api/v1/history?since=401d", "/api/v1/usage?since=401d", "/api/v1/admin/decisions?since=401d"):
            status, err = request(s.unix(), "GET", path)
            assert status == 400 and "since is at most" in err["error"], path
        assert request(s.unix(), "GET", "/api/v1/usage?since=31d") == (200, {"items": []})
        status, err = request(s.unix(), "GET", "/api/v1/usage?since=32d")
        assert status == 400 and "at most 31d" in err["error"]

    with_server(check, admin_users=[ME])


def raw(path, data, timeout=5):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect(path)
    sock.sendall(data)
    sock.shutdown(socket.SHUT_WR)
    out = b""
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        out += chunk
    sock.close()
    return out


def test_negative_content_length_is_refused():
    def check(s):
        body = b'{"gb": 1, "for": "1h", "plan": true}'
        reply = raw(
            s.sock,
            b"POST /api/v1/claims HTTP/1.0\r\nHost: localhost\r\n"
            b"Content-Type: application/json\r\nContent-Length: -1\r\n\r\n" + body,
        )
        head, _, payload = reply.partition(b"\r\n\r\n")
        assert head.startswith(b"HTTP/1.0 400"), head
        assert "Content-Length" in json.loads(payload)["error"]

    with_server(check)


def test_idle_connection_is_closed():
    assert gd.Handler.timeout == 15

    def check(s):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(5)
        sock.connect(s.sock)
        sock.sendall(b"GET /api/v1/me HTTP/1.0\r\n")
        began = time.monotonic()
        assert sock.recv(1024) == b""
        assert time.monotonic() - began < 4
        sock.close()

    with_server(check, request_timeout_s=1)


def test_requests_over_the_cap_get_503_at_once():
    def check(s):
        idle = []
        for _ in range(2):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.connect(s.sock)
            idle.append(sock)
        time.sleep(0.2)
        began = time.monotonic()
        status, err = request(s.unix(), "GET", "/api/v1/me")
        assert status == 503 and "too many requests" in err["error"]
        assert time.monotonic() - began < 0.5
        time.sleep(1.5)
        assert request(s.unix(), "GET", "/api/v1/me")[0] == 200
        for sock in idle:
            sock.close()

    with_server(check, request_timeout_s=1, max_requests=2)
    with_server(check, request_timeout_s=1, max_per_peer=2)


def test_inherited_dual_stack_listener_names_loopback_callers():
    listener = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    listener.bind(("::", 0))
    listener.listen()
    port = listener.getsockname()[1]

    def check(s):
        assert s.port == port
        for host in ("127.0.0.1", "::1"):
            conn = http.client.HTTPConnection(host, port, timeout=10)
            assert request(conn, "GET", "/api/v1/me") == (200, YOU), host

    with_server(check, listener=listener, allowed_hosts=["127.0.0.1", "[::1]"])


def test_trickled_request_is_cut_at_the_deadline():
    def check(s):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(5)
        sock.connect(s.sock)
        began = time.monotonic()
        cut = None
        for ch in b"GET /api/v1/me HTTP/1.0\r\nX-Slow: " + b"a" * 40:
            try:
                sock.sendall(bytes([ch]))
            except OSError:
                cut = time.monotonic() - began
                break
            time.sleep(0.1)
        if cut is None:
            assert sock.recv(1024) == b""
            cut = time.monotonic() - began
        assert cut < 3
        sock.close()

    with_server(check, request_timeout_s=1)


def test_announcement_batches_and_waits_for_registration():
    def item(i, note):
        return {"id": i, "user": "carol", "note": note, "protect": None}

    def describe(i):
        return f"job {i['id']}"

    text, memo = gd.announcement([item(1, "thesis"), item(2, None)], {}, 1000.0, "http://x/", describe)
    assert "carol asks for job 1: thesis" in text and "job 2" not in text
    assert memo["done"] == [1] and memo["last"] == 1000.0
    text, memo = gd.announcement([item(1, "thesis"), item(2, None)], memo, 1200.0, "http://x/", describe)
    assert text is None
    text, memo = gd.announcement([item(1, "thesis"), item(2, None)], memo, 1300.0, "http://x/", describe)
    assert "job 2: (no note)" in text and "job 1:" not in text
    flood = [item(i, "spam") for i in range(10, 40)]
    text, memo = gd.announcement(flood, memo, 1400.0, "http://x/", describe)
    assert text is None
    text, memo = gd.announcement(flood, memo, 1600.0, "http://x/", describe)
    assert text.count("asks for") == gd.ANNOUNCE_MAX and "and 20 more" in text
    assert gd.announcement(flood, memo, 2000.0, "http://x/", describe)[0] is None
    assert memo["seen"].keys() == {str(i) for i in range(10, 40)}


def test_announcement_tells_chat_readers_how_to_reply():
    pending = [{"id": 7, "user": "carol", "note": "thesis", "protect": None}]
    text = gd.announcement(pending, {}, 1000.0, "http://x/", lambda i: "20 GB", chat=True)[0]
    assert 'Reply "approve 7" or "deny 7 <reason>"' in text and "dibs" not in text
    assert "Approve: dibs approve 7" in gd.announcement(pending, {}, 1000.0, "http://x/", lambda i: "")[0]


def test_announcement_offers_protection_only_when_asked():
    pending = [
        {"id": 7, "user": "carol", "note": "thesis", "protect": None},
        {"id": 8, "user": "dave", "note": "sweep", "protect": "loads data for 2 h"},
    ]
    text = gd.announcement(pending, {}, 1000.0, "http://x/", lambda i: "20 GB", chat=True)[0]
    assert text == (
        'carol asks for 20 GB: thesis. Reply "approve 7" or "deny 7 <reason>"\n'
        "dave asks for 20 GB: sweep. Protection asked: loads data for 2 h. "
        'Reply "approve 8", "protected 8" or "deny 8 <reason>"\n'
        "Pending bookings: http://x/"
    )
    text = gd.announcement(pending, {}, 1000.0, "http://x/", lambda i: "20 GB")[0]
    assert text == (
        "carol asks for 20 GB: thesis. Approve: dibs approve 7\n"
        "dave asks for 20 GB: sweep. Protection asked: loads data for 2 h. "
        "Approve: dibs approve 8 or dibs protected 8\n"
        "Pending bookings: http://x/"
    )


def test_chat_space_comes_from_the_webhook_url():
    assert (
        chat.space_of("https://chat.googleapis.com/v1/spaces/AAQA1b2-c_d/messages?key=k&token=t")
        == "spaces/AAQA1b2-c_d"
    )
    assert chat.space_of("https://hooks.slack.com/services/T/B/x") is None
    assert chat.space_of("http://chat.googleapis.com/v1/spaces/A/messages") is None
    assert chat.space_of("https://chat.googleapis.com/v1/spaces/A/members") is None
    assert chat.space_of("") is None and chat.space_of(None) is None


def cmd(action, job_id, reason=""):
    return {"action": action, "id": job_id, "reason": reason}


def test_chat_commands_parse_approve_protected_and_deny():
    assert chat.parse_command("approve 42") == cmd("approve", 42)
    assert chat.parse_command("protected 42") == cmd("protect", 42)
    assert chat.parse_command(" Protected #42  ramps up\n later ") == cmd("protect", 42, "ramps up later")
    assert chat.parse_command("protect 42") is None and chat.parse_command("protected") is None
    assert chat.parse_command("protected42") is None
    assert chat.parse_command("  Approve #42  fine by me\n") == cmd("approve", 42, "fine by me")
    assert chat.parse_command("deny 42 too big,\n book 20 GB") == cmd("deny", 42, "too big, book 20 GB")
    assert chat.parse_command("Decline 9 no") == cmd("deny", 9, "no")
    assert chat.parse_command("deny 42x") is None
    assert chat.parse_command("I approve 42") is None
    assert chat.parse_command("approve") is None and chat.parse_command(None) is None
    assert len(chat.parse_command("deny 1 " + "x" * 900)["reason"]) == chat.REASON_MAX


def maint_cmd(when, dur, reason, overlapping=False):
    return {"action": "maint", "from": when, "for": dur, "reason": reason, "cancel_overlapping": overlapping}


def test_chat_commands_parse_maintenance_forms():
    assert chat.parse_command("maint tomorrow 09:30 for 4h kernel update") == maint_cmd(
        "tomorrow 09:30", "4h", "kernel update"
    )
    assert chat.parse_command("Maintenance 22:00 for 1d12h  driver\n swap") == maint_cmd(
        "22:00", "1d12h", "driver swap"
    )
    assert chat.parse_command("MAINT now + 2h for 90m disk check cancel overlapping") == maint_cmd(
        "now + 2h", "90m", "disk check", True
    )
    assert chat.parse_command("maint 2026-10-06T14:00+02:00 for 02:00:00 psu Cancel  Overlapping") == maint_cmd(
        "2026-10-06T14:00+02:00", "02:00:00", "psu", True
    )
    assert chat.parse_command("maint now for 1h") == maint_cmd("now", "1h", "")
    assert chat.parse_command("maint 14:00 for 1h cancel overlapping") == maint_cmd("14:00", "1h", "", True)
    assert chat.parse_command("maint 14:00 for 1h do not cancel overlapping work") == maint_cmd(
        "14:00", "1h", "do not cancel overlapping work"
    )
    assert len(chat.parse_command("maint now for 1h " + "x" * 900)["reason"]) == chat.REASON_MAX
    assert chat.parse_command("maint cancel 3") == cmd("maint_cancel", 3)
    assert chat.parse_command(" Maintenance END #12 ") == cmd("maint_end", 12)
    assert chat.parse_command("maint end 7x") is None


def test_chat_commands_ignore_junk_maintenance_lines():
    for junk in (
        "maint",
        "maint now",
        "maint for 2h reason",
        "maint cancel",
        "maint end soon",
        "maintenance",
        "maintain 14:00 for 1h x",
        "please maint 14:00 for 1h x",
        "maint" + "x" * 150 + " for 1h y",
        "main 14:00 for 1h x",
        "",
    ):
        assert chat.parse_command(junk) is None, junk


def test_chat_stamps_take_nanoseconds_and_offsets():
    assert chat.parse_stamp("2026-10-16T08:00:00.123456789Z") == chat.parse_stamp("2026-10-16T10:00:00.123456+02:00")
    assert chat.parse_stamp("2026-10-16T08:00:00Z") == dt.datetime(2026, 10, 16, 8, tzinfo=dt.timezone.utc).timestamp()
    assert chat.parse_stamp("yesterday") is None
    ts = chat.parse_stamp("2026-10-16T08:00:00.5Z")
    assert chat.parse_stamp(chat.format_stamp(ts)) == ts


def test_chat_commands_skip_bots_seen_and_chatter():
    def msg(name, sec, text, kind="HUMAN", sender="users/111"):
        return {
            "name": f"spaces/S/messages/{name}",
            "createTime": f"2026-10-16T08:00:{sec:02d}Z",
            "text": text,
            "sender": {"name": sender, "type": kind},
        }

    messages = [
        msg("b", 5, "deny 3 nope"),
        msg("a", 1, "approve 2"),
        msg("bot", 2, "approve 4", kind="BOT"),
        msg("talk", 3, "lunch?"),
        msg("old", 4, "approve 5"),
        msg("app", 6, "approve 6", sender="apps/x"),
        msg("p", 7, "protected 9 ramps"),
        {"name": "spaces/S/messages/x", "text": "approve 8", "sender": {"name": "users/1", "type": "HUMAN"}},
    ]
    found = chat.commands(messages, {"spaces/S/messages/old": 0})
    assert [(c[0].rsplit("/", 1)[1], c[2], c[3]) for c in found] == [
        ("a", "111", cmd("approve", 2)),
        ("b", "111", cmd("deny", 3, "nope")),
        ("p", "111", cmd("protect", 9, "ramps")),
    ]


def test_chat_state_moves_forward_and_forgets_past_the_overlap():
    t = chat.parse_stamp("2026-10-16T08:00:00Z")
    state = {"since": t - 1000, "seen": {"spaces/S/messages/old": t - 1000}, "error": "x"}
    messages = [
        {"name": "spaces/S/messages/new", "createTime": "2026-10-16T08:00:00Z"},
        {"name": "spaces/S/messages/near", "createTime": "2026-10-16T07:59:00Z"},
    ]
    new = chat.advance(state, messages, t + 5)
    assert new["since"] == t and set(new["seen"]) == {"spaces/S/messages/new", "spaces/S/messages/near"}
    assert chat.advance({"since": t}, [], t + 99)["since"] == t


def test_chat_read_failure_alerts_once_after_it_persists():
    state = {"since": 1.0, "seen": {}, "error": None}
    state, notice = chat.failed(state, "ConnectionError: dns", 1000.0)
    assert notice is None and state["failing_since"] == 1000.0 and not state["alerted"]
    state, notice = chat.failed(state, "RuntimeError: Chat API 503", 1000.0 + chat.ALERT_AFTER_S - 1)
    assert notice is None and state["failing_since"] == 1000.0
    state, notice = chat.failed(state, "RuntimeError: Chat API 503", 1000.0 + chat.ALERT_AFTER_S)
    assert notice.endswith(f"for {chat.ALERT_AFTER_S // 60} min: RuntimeError: Chat API 503") and state["alerted"]
    state, notice = chat.failed(state, "ConnectionError: dns", 9999.0)
    assert notice is None and state["alerted"] and state["since"] == 1.0
    recovered = chat.advance(state, [], 10000.0)
    assert "failing_since" not in recovered and "alerted" not in recovered


def test_chat_state_file_round_trips_and_refuses_junk():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.json"
        assert chat.load_state(str(path)) is None
        chat.save_state(str(path), {"since": 5.0, "seen": {}, "error": None})
        assert chat.load_state(str(path)) == {"since": 5.0, "seen": {}, "error": None}
        path.write_text('{"since": "now"}')
        assert chat.load_state(str(path)) is None


def inbox_app(tmp, **overrides):
    for d in ("inbox", "outbox"):
        (tmp / d).mkdir()
    cfg = gd.load_config(None)
    cfg.update(
        outbox=str(tmp / "outbox"),
        outbox_tmp=str(tmp / "outbox"),
        inbox=str(tmp / "inbox"),
        maintenance=str(tmp / "maintenance"),
        maintenance_store=str(tmp / "maintenance.json"),
        inbox_uid=os.getuid(),
        slurm=False,
        db=None,
        tailscale=False,
        groups={"users": [MY_GROUP], "mesh": [MY_GROUP], "admins": ["dibs-test-no-such-group"]},
    )
    cfg.update(overrides)
    return gd.App(cfg)


def replies(tmp):
    out = [json.loads(p.read_text()) for p in sorted((tmp / "outbox").iterdir())]
    assert all(m["to"] == "admins" for m in out)
    return [m["text"] for m in out]


def test_inbox_entry_checks_owner_type_and_shape():
    with tempfile.TemporaryDirectory() as tmp:
        box = Path(tmp)
        good = {"user": ME, "action": "approve", "id": 4, "reason": ""}
        (box / "ok.json").write_text(json.dumps(good))
        (box / "protect.json").write_text(json.dumps(dict(good, action="protect", reason="ramps up")))
        (box / "link.json").symlink_to(box / "ok.json")
        (box / "big.json").write_text(json.dumps(dict(good, reason="x" * 5000)))
        for name, entry in {
            "verb": dict(good, action="cancel"),
            "flag": dict(good, id=True),
            "text_id": dict(good, id="4"),
            "no_reason": {"user": ME, "action": "deny", "id": 4},
            "list": [good],
        }.items():
            (box / f"{name}.json").write_text(json.dumps(entry))
        fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
        try:
            assert gd.read_inbox_entry(fd, "ok.json", os.getuid()) == good
            assert gd.read_inbox_entry(fd, "protect.json", os.getuid())["action"] == "protect"
            assert "owned by uid" in raises(gd.read_inbox_entry, fd, "ok.json", os.getuid() + 1)
            assert "larger than" in raises(gd.read_inbox_entry, fd, "big.json", os.getuid())
            for name in ("verb", "flag", "text_id", "no_reason", "list"):
                assert "not an approve, protected, deny or maintenance" in raises(
                    gd.read_inbox_entry, fd, f"{name}.json", os.getuid()
                )
            try:
                gd.read_inbox_entry(fd, "link.json", os.getuid())
                raise AssertionError("a symlink was followed")
            except OSError:
                pass
        finally:
            os.close(fd)


def test_inbox_commands_run_as_their_sender_and_answer_in_chat():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        app = inbox_app(tmp)
        inbox = str(tmp / "inbox")
        chat.write_entry(inbox, {"user": ME, "action": "approve", "id": 125, "reason": ""})
        app.take_commands()
        assert replies(tmp) == [f"{ME} is no GPU admin on {app.host}, booking 125 left as it was"]
        assert os.listdir(inbox) == []


def test_inbox_commands_from_an_admin_reach_approve_and_deny():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        app = inbox_app(tmp, admin_users=[ME])
        inbox = str(tmp / "inbox")
        for entry in (
            {"user": ME, "action": "approve", "id": 125, "reason": "ok"},
            {"user": ME, "action": "protect", "id": 129, "reason": "ramps up"},
            {"user": ME, "action": "deny", "id": 126, "reason": ""},
            {"user": ME, "action": "deny", "id": 127, "reason": "too big"},
            {"user": "dibs-test-nobody", "action": "approve", "id": 128, "reason": ""},
        ):
            chat.write_entry(inbox, entry)
        (tmp / "inbox" / "junk.json").write_text("{")
        (tmp / "inbox" / ".half-written.json").write_text("{")
        app.take_commands()
        assert replies(tmp) == [
            "booking 125 not approved: no booking 125 in the queue, GET /api/v1/bookings lists them",
            "booking 129 not approved protected: no booking 129 in the queue, GET /api/v1/bookings lists them",
            "booking 126 not denied, the requester is mailed a reason: deny 126 <reason>",
            "booking 127 not denied: no booking 127 in the queue, GET /api/v1/bookings lists them",
            f"dibs-test-nobody has no account on {app.host}, booking 128 left as it was",
        ]
        assert os.listdir(inbox) == [".half-written.json"]


def test_approval_with_protection_needs_the_request():
    asked = {"id": 125, "user": "amy", "protect": "loads data for 2 h", "protected": False}
    plain_item = dict(asked, id=126, protect=None)
    status, msg = api_error(gd.check_protection, plain_item, True)
    assert status == 409 and msg == (
        'booking 126 did not ask for protection from VRAM slashing, approve it without "protected"'
    )
    assert gd.check_protection(asked, True) is None
    assert gd.check_protection(plain_item, False) is None and gd.check_protection(asked, False) is None


def test_approval_mail_says_whether_protection_was_granted():
    what = "20 GB from Mon 2026-10-05 14:00 for 3h on box"
    item = {"id": 125, "protect": "loads data for 2 h", "protected": True}
    assert gd.approval_mail(item, what, "zoe", "fits") == (
        "GPU booking 125 approved with protection",
        f"Your booking 125 of {what} was approved by zoe with protection from VRAM slashing, "
        "it keeps the full booking even while it uses less. Reason: fits",
    )
    assert gd.approval_mail(dict(item, protected=False), what, "zoe", None) == (
        "GPU booking 125 approved",
        f"Your booking 125 of {what} was approved by zoe. Protection from VRAM slashing was not granted, "
        "it may be cut while it uses much less than booked.",
    )
    assert gd.approval_mail(dict(item, protect=None, protected=False), what, "zoe", None) == (
        "GPU booking 125 approved",
        f"Your booking 125 of {what} was approved by zoe.",
    )


def test_guarantees_query_selects_approved_running_and_queued_bookings():
    sql, args = gd.guarantees_query(set())
    assert sql == (
        "SELECT job_id, protected, limit_mib FROM bookings WHERE (protected = 1 OR limit_mib IS NOT NULL) "
        "AND (state IN ('approved', 'running'))"
    )
    assert args == []
    sql, args = gd.guarantees_query({12, 3})
    assert sql.endswith("AND (state IN ('approved', 'running') OR job_id IN (%s,%s))") and args == [3, 12]


def test_guarantees_doc_lists_protected_ids_and_user_limits():
    rows = [
        {"job_id": 12, "protected": 1, "limit_mib": None},
        {"job_id": 3, "protected": 0, "limit_mib": 8192},
        {"job_id": 5, "protected": 1, "limit_mib": 4096},
    ]
    assert gd.guarantees_doc(rows) == {"protected": [5, 12], "limits": {"3": 8192, "5": 4096}}


def test_guarantees_file_is_replaced_atomically_and_world_readable():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "guarantees.json"
        path.write_text('{"ids": [1, 2, 3, 4, 5, 6, 7, 8, 9]}')
        os.chmod(path, 0o600)
        before = path.stat().st_ino
        held = open(path)
        try:
            gd.publish_json(str(path), {"ids": [5, 12]})
            assert held.read() == '{"ids": [1, 2, 3, 4, 5, 6, 7, 8, 9]}'
        finally:
            held.close()
        assert json.loads(path.read_text()) == {"ids": [5, 12]}
        assert path.stat().st_ino != before and path.stat().st_mode & 0o777 == 0o644
        assert os.listdir(tmp) == ["guarantees.json"]


def test_guarantees_file_is_left_alone_without_a_database():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "guarantees.json"
        path.write_text('{"protected": [7], "limits": {}}')
        cfg = gd.load_config(None)
        cfg.update(guarantees=str(path), db="gpu_dashboard_test_no_such_db", slurm=False, tailscale=False)
        gd.App(cfg).refresh_guarantees({7, 8})
        assert path.read_text() == '{"protected": [7], "limits": {}}' and os.listdir(tmp) == ["guarantees.json"]
        cfg["db"] = None
        gd.App(cfg).refresh_guarantees()
        assert path.read_text() == '{"protected": [7], "limits": {}}'


def test_inbox_absent_is_quiet():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        app = inbox_app(tmp, inbox=str(tmp / "missing"))
        app.take_commands()
        assert replies(tmp) == []


def test_outbox_runs_the_notify_command_once_per_notice_with_json_on_stdin():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        box = tmp / "outbox"
        box.mkdir()
        (box / "1.json").write_text(json.dumps({"to": ME, "subject": "[box GPU] approved", "text": "ok"}))
        (box / "2.json").write_text(json.dumps({"to": "admins", "text": "carol asks for 20 GB"}))
        (box / "3.json").write_text(json.dumps({"to": "ghost", "subject": "[box GPU] approved", "text": "ok"}))
        notify, calls = notify_script(tmp)
        argv = [
            "dibs-outbox",
            pwd.getpwuid(os.getuid()).pw_name,
            MY_GROUP,
            "--notify-command",
            notify,
            "--outbox",
            str(box),
            "--sent",
            str(tmp / "sent.json"),
        ]
        saved, sys.argv = sys.argv, argv
        try:
            outbox.main()
        finally:
            sys.argv = saved
        host = socket.gethostname().split(".")[0]
        assert [json.loads(line) for line in calls.read_text().splitlines()] == [
            [0, {"to": ME, "subject": "[box GPU] approved", "text": "ok", "host": host}],
            [0, {"to": "admins", "subject": "", "text": "carol asks for 20 GB", "host": host}],
        ]
        assert list(box.iterdir()) == []
        assert sorted(json.loads((tmp / "sent.json").read_text())) == sorted([ME, "admins"])


def test_outbox_failing_notify_command_counts_the_notice_and_keeps_its_stderr_short():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        box = tmp / "outbox"
        box.mkdir()
        (box / "1.json").write_text(json.dumps({"to": "admins", "text": "hi"}))
        notify, calls = notify_script(tmp, code=3, stderr="x" * 300)
        try:
            outbox.deliver("admins", "", "hi", notify)
            raise AssertionError("a failing notify command was taken as delivered")
        except RuntimeError as e:
            assert str(e) == "notify command failed for admins: " + "x" * 200
        assert outbox.drain(str(box), os.getuid(), set(), notify, str(tmp / "sent.json")) == (0, 1)
        assert list(box.iterdir()) == []


def test_outbox_without_a_notify_command_only_logs_the_notice():
    with tempfile.TemporaryDirectory() as tmp:
        box = Path(tmp) / "outbox"
        box.mkdir()
        (box / "1.json").write_text(json.dumps({"to": "admins", "subject": "s", "text": "hello"}))
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            assert outbox.drain(str(box), os.getuid(), set(), "", str(Path(tmp) / "sent.json")) == (1, 0)
        assert "hello" in log.getvalue() and list(box.iterdir()) == []


def test_outbox_caps_notices_per_recipient_per_hour():
    sent = {}
    assert all(outbox.take(sent, "carol", 1000.0 + i) for i in range(outbox.PER_HOUR))
    assert not outbox.take(sent, "carol", 1100.0)
    assert outbox.take(sent, "admins", 1100.0)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sent.json"
        outbox.save_sent(str(path), sent, 1100.0)
        again = outbox.load_sent(str(path))
        assert not outbox.take(again, "carol", 1200.0)
        assert outbox.take(again, "carol", 4601.0)
        path.write_text("[1, 2]")
        assert outbox.load_sent(str(path)) == {}


def placed(job_id, user, kind, gb, card, start, end, state="running"):
    return {
        "id": job_id,
        "user": user,
        "kind": kind,
        "request_gb": gb,
        "state": state,
        "start": start,
        "end": end,
        "card": card,
    }


def test_placement_worst_fit_picks_the_emptier_card():
    items = [placed(1, "bob", "claim", 30, 0, NOW, NOW + 3 * H), placed(2, "carol", "booking", 20, 1, NOW, NOW + 3 * H)]
    assert gd.place("claim", 10, NOW, NOW + H, items, [88, 88], NOW) == (1, [58, 68])
    assert gd.place("booking", 10, NOW, NOW + H, items, [88, 88], NOW) == (0, [88, 68])
    assert gd.place("claim", 10, NOW, NOW + H, items, [88, 40], NOW) == (0, [58, 20])


def test_placement_ties_go_to_fewer_users_then_the_lower_index():
    items = [
        placed(1, "bob", "claim", 10, 0, NOW, NOW + H),
        placed(2, "carol", "claim", 10, 0, NOW, NOW + H),
        placed(3, "dave", "claim", 20, 1, NOW, NOW + H),
        placed(4, "erin", "claim", 10, 2, NOW, NOW + H),
        placed(5, "erin", "claim", 10, 2, NOW, NOW + H),
    ]
    assert gd.place("claim", 5, NOW, NOW + H, items, [40, 40, 40], NOW) == (1, [20, 20, 20])
    assert gd.place("claim", 5, NOW, NOW + H, items[:2] + items[3:], [40, 20, 40], NOW) == (1, [20, 20, 20])
    assert gd.place("claim", 5, NOW, NOW + H, [], [40, 40, 40], NOW) == (0, [40, 40, 40])
    claims = [placed(1, "bob", "claim", 10, 0, NOW, NOW + H)]
    assert gd.place("booking", 5, NOW, NOW + H, claims, [40, 40], NOW) == (1, [40, 40])
    later = [placed(1, "bob", "claim", 10, 0, NOW + 2 * H, NOW + 3 * H)]
    assert gd.place("booking", 5, NOW, NOW + H, later, [40, 40], NOW) == (0, [40, 40])


def test_a_later_booking_on_a_card_counts_against_a_claims_headroom_there():
    items = [
        placed(1, "amy", "booking", 60, 0, NOW + 2 * H, NOW + 6 * H, "approved"),
        placed(2, "bob", "claim", 30, 1, NOW, NOW + 3 * H),
        placed(3, "carol", "booking", 80, 1, NOW + H, NOW + 3 * H, "pending"),
    ]
    assert gd.place("claim", 10, NOW, NOW + 3 * H, items, [88, 88], NOW) == (1, [28, 58])
    assert gd.place("claim", 10, NOW, NOW + H, items, [88, 88], NOW) == (0, [88, 58])


def test_a_booking_that_fits_on_no_card_is_refused_with_each_cards_free_memory():
    items = [
        placed(1, "amy", "booking", 80, 0, NOW, NOW + 6 * H, "approved"),
        placed(2, "carol", "booking", 4, 1, NOW, NOW + 6 * H),
    ]
    card, free = gd.place("booking", 20, NOW + H, NOW + 4 * H, items, [88, 10], NOW)
    assert (card, free) == (None, [8, 6])
    msg = gd.no_fit(20, NOW + H, NOW + 4 * H, free, [88, 10])
    assert msg == (
        f"20 GB fits on no card beside the approved bookings from {gd.format_time(NOW + H)} for 3h: "
        "GPU 0 has 8 of 88 GB free, GPU 1 has 6 of 10 GB free. Book at most 8 GB then, or pick "
        "another time, dibs bookings shows what is booked"
    )
    assert "0 of the 88 GB pool free. Pick another time," in gd.no_fit(20, NOW, NOW + H, [-4], [88])
    assert gd.approve_refusal(5, 20, [8, 6], [88, 10]) == (
        "booking 5 of 20 GB fits on no card beside the approved bookings, so it cannot be approved: "
        "GPU 0 has 8 of 88 GB free, GPU 1 has 6 of 10 GB free. Deny it, or cancel an overlapping booking first"
    )
    assert gd.approve_refusal(5, 20, [8], [88]) == (
        "approving booking 5 puts 100 GB of bookings on the card at once, the pool is 88 GB. Deny it, or cancel "
        "an overlapping booking first"
    )


def test_back_to_back_bookings_overlapping_by_seconds_are_not_summed():
    first = placed(1, "amy", "booking", 42, 0, NOW, NOW + 6 * H + 3, "active")
    second = placed(2, "amy", "booking", 42, 0, NOW + 6 * H, NOW + 12 * H, "approved")
    assert gd.place("booking", 20, NOW + H, NOW + 48 * H, [first, second], [88], NOW) == (0, [46])
    assert gd.place("booking", 60, NOW + 12 * H - 3, NOW + 14 * H, [first, second], [88], NOW) == (0, [88])
    assert gd.place("booking", 60, NOW - H, NOW + 3, [first, second], [88], NOW) == (0, [88])
    longer = dict(first, end=NOW + 6 * H + 120)
    assert gd.place("booking", 20, NOW + H, NOW + 48 * H, [longer, second], [88], NOW) == (None, [4])
    minute = placed(3, "bob", "booking", 80, 0, NOW, NOW + 60, "approved")
    assert gd.place("booking", 20, NOW, NOW + H, [minute], [88], NOW) == (None, [8])


def test_approval_moves_a_booking_whose_proposed_card_no_longer_fits():
    pending = placed(9, "dave", "booking", 20, 1, NOW + H, NOW + 4 * H, "pending")
    full = [
        pending,
        placed(1, "amy", "booking", 80, 1, NOW, NOW + 6 * H, "approved"),
        placed(2, "bob", "booking", 50, 0, NOW, NOW + 6 * H, "running"),
    ]
    assert gd.place("booking", 20, NOW + H, NOW + 4 * H, full, [88, 88], NOW, skip=9, keep=1) == (0, [38, 8])
    roomy = [
        pending,
        placed(1, "amy", "booking", 10, 1, NOW, NOW + 6 * H, "approved"),
        placed(2, "bob", "booking", 50, 0, NOW, NOW + 6 * H, "running"),
    ]
    assert gd.place("booking", 20, NOW + H, NOW + 4 * H, roomy, [88, 88], NOW, skip=9, keep=0) == (0, [38, 78])
    assert gd.place("booking", 20, NOW + H, NOW + 4 * H, roomy, [88, 88], NOW, skip=9) == (1, [38, 78])


def test_size_limit_is_the_largest_cards_pool():
    assert gd.check_size(88, [88, 10]) is None and gd.check_size(1, [88]) is None
    assert api_error(gd.check_size, 89, [88, 10]) == (
        409,
        "89 GB is more than any card holds, claims and bookings get at most 88 GB per card, ask for 88 GB or less",
    )
    assert api_error(gd.check_size, 89, [88]) == (409, "89 GB is more than the 88 GB pool for claims and bookings")
    cfg = gd.load_config(None)
    assert gd.App(dict(cfg, tailscale=False)).pools == [88]
    cfg["cards"] = [{"device": "/dev/nvidia0", "pool_mib": 90112}, {"device": "/dev/nvidia1", "pool_mib": 10240}]
    assert gd.App(dict(cfg, tailscale=False)).pools == [88, 10]


def test_one_card_box_binds_every_claim_and_booking_to_card_0():
    assert gd.place("claim", 4, NOW, NOW + H, [], [88], NOW) == (0, [88])
    assert gd.place("booking", 4, NOW + H, NOW + 2 * H, [], [88], NOW) == (0, [88])
    assert gd.bind_field("claim", 4, 0) == "Comment=gpu:4@0"
    assert gd.bind_field("booking", 4, 0) == "TresPerNode=gres/shard:c0:4"
    rows = gd.parse_squeue_json(
        json.dumps(
            {
                "jobs": [
                    job(1, "bob", "commons", "RUNNING", NOW, NOW + H, comment="gpu:4"),
                    job(2, "bob", "reserved", "RUNNING", NOW, NOW + H, tres="gres/shard:4"),
                    job(
                        3,
                        "bob",
                        "reserved",
                        "PENDING",
                        eligible=NOW + H,
                        tres="gres/shard:4",
                        hold=True,
                        reason="JobHeldUser",
                    ),
                    job(
                        4,
                        "bob",
                        "reserved",
                        "PENDING",
                        eligible=NOW + H,
                        tres="gres/shard:4",
                        hold=True,
                        reason="JobHeldUser",
                    ),
                    job(5, "bob", "commons", "RUNNING", NOW, NOW + H, comment="gpu:4@1"),
                ]
            }
        )
    )
    notes = {3: {"card": 1}}
    assert {i["id"]: i["card"] for i in gd.build_items(rows, {}, notes, None)} == {1: 0, 2: 0, 3: 1, 4: 0, 5: 1}
    assert {i["id"]: i["card"] for i in gd.build_items(rows, {}, notes, None, 2)} == {
        1: None,
        2: 0,
        3: 1,
        4: None,
        5: 1,
    }


def test_classify_reads_typed_and_untyped_cards():
    rows = gd.parse_squeue_json(
        json.dumps(
            {
                "jobs": [
                    job(1, "bob", "commons", "RUNNING", NOW, comment="gpu:4@1"),
                    job(2, "bob", "commons", "RUNNING", NOW, comment="gpu:4"),
                    job(3, "bob", "reserved", "RUNNING", NOW, tres="gres/shard:c0:4"),
                    job(4, "bob", "reserved", "RUNNING", NOW, tres="gres/shard:4"),
                    job(5, "bob", "commons", "RUNNING", NOW, comment="gpu:4@"),
                    job(6, "bob", "commons", "RUNNING", NOW, comment="gpu:4@01"),
                    job(7, "bob", "commons", "RUNNING", NOW, comment="gpu:4@1@2"),
                    job(8, "bob", "reserved", "RUNNING", NOW, tres="gres/shard:c:4"),
                    job(9, "bob", "reserved", "RUNNING", NOW, tres="gres/shard:c01:4"),
                    job(10, "bob", "reserved", "RUNNING", NOW, tres="gres/shard:c1:0"),
                    job(11, "bob", "reserved", "RUNNING", NOW, tres="gres/shard:c12:30"),
                    job(12, "bob", "commons", "RUNNING", NOW, tres="gres/shard:c1:4"),
                ]
            }
        )
    )
    assert [gd.classify(r) for r in rows] == [
        ("claim", 4),
        ("claim", 4),
        ("booking", 4),
        ("booking", 4),
        None,
        None,
        None,
        None,
        None,
        None,
        ("booking", 30),
        None,
    ]
    assert [gd.row_card(r) for r in rows] == [1, None, 0, None, None, None, None, None, None, None, 12, None]


def test_modify_keeps_the_card():
    rows = {
        r["id"]: r
        for r in gd.parse_squeue_json(
            json.dumps(
                {
                    "jobs": [
                        job(1, "bob", "commons", "RUNNING", NOW - H, NOW + H, 120, comment="gpu:40@1"),
                        job(
                            2,
                            "bob",
                            "reserved",
                            "PENDING",
                            eligible=NOW + H,
                            limit_min=240,
                            tres="gres/shard:c1:20",
                            hold=True,
                            reason="JobHeldUser",
                        ),
                    ]
                }
            )
        )
    }
    items = {i["id"]: i for i in gd.build_items(list(rows.values()), {}, {}, None, 2)}
    assert gd.modify_plan(items[1], rows[1], 60, None, 3 * H, [88, 88], NOW)[0] == ["Comment=gpu:60@1"]
    assert gd.modify_plan(items[2], rows[2], 8, None, 3 * H, [88, 88], NOW)[0] == ["TresPerNode=gres/shard:c1:8"]


def test_modify_refuses_a_claim_above_its_own_cards_pool():
    rows = {
        r["id"]: r
        for r in gd.parse_squeue_json(
            json.dumps({"jobs": [job(1, "bob", "commons", "RUNNING", NOW - H, NOW + H, 120, comment="gpu:8@1")]})
        )
    }
    items = {i["id"]: i for i in gd.build_items(list(rows.values()), {}, {}, None, 2)}
    status, msg = api_error(gd.modify_plan, items[1], rows[1], 20, None, 3 * H, [88, 10], NOW)
    assert status == 409 and "GPU 1" in msg and "10 GB or less" in msg
    assert gd.modify_plan(items[1], rows[1], 10, None, 3 * H, [88, 10], NOW)[0] == ["Comment=gpu:10@1"]


def test_placement_keeps_a_claim_off_a_card_smaller_than_it():
    items = [placed(1, "bob", "claim", 70, 0, NOW, NOW + H)]
    assert gd.place("claim", 20, NOW, NOW + H, items, [88, 10], NOW) == (0, [18, 10])
    assert gd.place("claim", 8, NOW, NOW + H, items, [88, 24], NOW) == (1, [18, 24])


def test_device_is_the_cards_uuid_from_the_state():
    state = {"cards": [{"index": 0, "uuid": "GPU-aaa"}, {"index": 1, "uuid": None}]}
    assert gd.device_of(state, 0) == "GPU-aaa"
    assert gd.device_of(state, 1) is None and gd.device_of(state, 2) is None and gd.device_of(state, None) is None
    assert gd.device_of({}, 0) is None


def test_samples_are_summed_over_cards():
    cols = [c.strip().rsplit(" AS ", 1)[1] for c in gd.SUMMED_SAMPLES.split(", ")]
    assert cols == ["grant_mib", "used_avg_mib", "used_max_mib", "sm_avg_pct", "idle_pct", "sm_idle_pct"]
    for c in ("grant_mib", "used_avg_mib", "used_max_mib"):
        assert f"SUM({c})" in gd.SUMMED_SAMPLES


def test_schema_moves_the_samples_key_to_the_card_once():
    text = (ROOT / "sql/schema.sql").read_text()
    statements = [t.strip() for t in text.split(";\n") if t.strip()]
    safe = (
        "CREATE TABLE IF NOT EXISTS ",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS ",
        "ALTER TABLE samples ADD COLUMN IF NOT EXISTS ",
        "ALTER TABLE user_usage ADD COLUMN IF NOT EXISTS ",
        "ALTER TABLE server_events MODIFY kind ENUM(",
        "SET @samples_key = (SELECT IF(COUNT(*) = 0, ",
        "PREPARE samples_key FROM @samples_key",
        "EXECUTE samples_key",
        "DEALLOCATE PREPARE samples_key",
    )
    assert all(t.startswith(safe) for t in statements), [t for t in statements if not t.startswith(safe)]
    create = next(t for t in statements if t.startswith("CREATE TABLE IF NOT EXISTS samples"))
    assert "card TINYINT UNSIGNED NOT NULL DEFAULT 0," in create and "PRIMARY KEY (ts, user, job_id, card)" in create
    assert "ALTER TABLE samples ADD COLUMN IF NOT EXISTS card TINYINT UNSIGNED NOT NULL DEFAULT 0" in statements
    assert "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS card TINYINT UNSIGNED NULL" in statements
    key = next(t for t in statements if t.startswith("SET @samples_key"))
    assert text.count("DROP PRIMARY KEY") == 1 and "DROP PRIMARY KEY" in key
    assert (
        "'ALTER TABLE samples DROP PRIMARY KEY, ADD PRIMARY KEY (ts, user, job_id, card)', 'DO 0')" in key
        and "CONSTRAINT_NAME = 'PRIMARY' AND COLUMN_NAME = 'card'" in key
        and "TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'samples'" in key
    )
    order = [
        statements.index(t)
        for t in (
            "ALTER TABLE samples ADD COLUMN IF NOT EXISTS card TINYINT UNSIGNED NOT NULL DEFAULT 0",
            key,
            "PREPARE samples_key FROM @samples_key",
            "EXECUTE samples_key",
            "DEALLOCATE PREPARE samples_key",
        )
    ]
    assert order == sorted(order)


MIN0 = int(dt.datetime(2026, 10, 5, 19, 0, tzinfo=dt.timezone.utc).timestamp()) // 60
HOUR = list(range(MIN0, MIN0 + 60))
OK_CHECKS = [("ssh", 1, 20), ("web", 1, 40)]


def runs(states):
    out = []
    for state in states:
        if not out or out[-1][0] != state:
            out.append([state, 0])
        out[-1][1] += 1
    return [tuple(v) for v in out]


def hour_of_samples(gap=(), psi=0.0):
    return {m: psi for m in HOUR if not gap or not gap[0] <= m <= gap[1]}


def test_series_bucket_cuts_any_span_below_the_point_cap():
    for span in (3600, 86400, 7 * 86400, 30 * 86400, 90 * 86400):
        bucket = gd.series_bucket_s(span)
        assert bucket % 60 == 0 and bucket >= 60 and span // bucket < gd.SERIES_POINTS, (span, bucket)
    assert gd.series_bucket_s(86400) == 300


def test_bucket_rows_turn_indexes_into_bucket_starts():
    rows = [{"b": 0, "x": 1}, {"b": 3, "x": 2}]
    assert gd.bucket_rows(rows, 1000, 300) == [{"x": 1, "ts": 1000}, {"x": 2, "ts": 1900}]


def test_server_doc_flags_stale_samples_and_empty_tables():
    assert gd.server_doc([], [], 1000) == {"stale": True, "series": []}
    fresh = gd.server_doc([{"ts": 900, "load1": 1.0}], [{"ts": 1}], 1000)
    assert fresh == {"ts": 900, "load1": 1.0, "stale": False, "series": [{"ts": 1}]}
    assert gd.server_doc([{"ts": 819}], [], 1000)["stale"] is True
    assert gd.server_doc([{"ts": 820}], [], 1000)["stale"] is False


def test_check_flaw_names_the_failed_checks_then_slowness():
    assert gd.check_flaw(OK_CHECKS, 3000) == ""
    assert gd.check_flaw([("ssh", 0, 0), ("web", 1, 40)], 3000) == "ssh not answering"
    assert gd.check_flaw([("ssh", 1, 20), ("web", 0, 0)], 3000) == "dashboard not answering"
    assert gd.check_flaw([("ssh", 0, 0), ("web", 0, 0)], 3000) == "ssh and dashboard not answering"
    assert gd.check_flaw([("ssh", 1, 3000), ("web", 1, 40)], 3000) == "slow"


def test_dead_gaps_are_maximal_runs():
    assert gd.dead_gaps([True, False, False, True, False]) == [(1, 2), (4, 4)]
    assert gd.dead_gaps([True, True]) == []
    assert gd.dead_gaps([False, False]) == [(0, 1)]


def test_remote_host_minutes_are_unknown_up_degraded_or_down():
    checks = {
        HOUR[1]: OK_CHECKS,
        HOUR[2]: [("ssh", 0, 0), ("web", 1, 40)],
        HOUR[3]: [("ssh", 0, 0), ("web", 0, 0)],
        HOUR[4]: [("ssh", 1, 5000), ("web", 1, 40)],
        HOUR[6]: OK_CHECKS,
    }
    out = gd.classify_minutes("box2", HOUR[:7], checks, set(), {}, [], False)
    assert out == [
        ("unknown", ""),
        ("up", ""),
        ("degraded", "ssh not answering"),
        ("down", "ssh and dashboard not answering"),
        ("degraded", "slow"),
        ("unknown", ""),
        ("up", ""),
    ]


def test_primary_stall_without_reboot_is_degraded_and_with_reboot_is_down():
    samples = hour_of_samples(gap=(MIN0 + 30, MIN0 + 33))
    stall = gd.classify_minutes("box1", HOUR, {}, set(), samples, [], True)
    assert runs(s for s, _ in stall) == [("up", 30), ("degraded", 4), ("up", 26)]
    assert {r for s, r in stall if s == "degraded"} == {"no heartbeat, no reboot"}
    boot = (MIN0 + 34) * 60 + 12
    rebooted = gd.classify_minutes("box1", HOUR, {}, set(), samples, [boot], True)
    assert runs(s for s, _ in rebooted) == [("up", 30), ("down", 4), ("up", 26)]
    assert {r for s, r in rebooted if s == "down"} == {"no heartbeat, rebooted"}
    late = (MIN0 + 34) * 60 + 301
    assert gd.classify_minutes("box1", HOUR, {}, set(), samples, [late], True)[31][0] == "degraded"


def test_primary_is_alive_on_any_of_beat_sample_or_check():
    beats, samples, checks = {HOUR[1]}, {HOUR[2]: 0.0}, {HOUR[3]: OK_CHECKS}
    out = gd.classify_minutes("h", HOUR[:5], checks, beats, samples, [], True)
    assert [s for s, _ in out] == ["unknown", "up", "up", "up", "degraded"]
    assert out[4] == ("degraded", "no heartbeat, no reboot")


def test_primary_missing_beat_with_samples_is_not_an_outage():
    out = gd.classify_minutes("h", HOUR, {}, {HOUR[0]}, hour_of_samples(), [], True)
    assert {s for s, _ in out} == {"up"}


def test_primary_memory_pressure_and_failed_checks_degrade_live_minutes():
    samples = {m: 0.0 for m in HOUR[:4]}
    samples[HOUR[1]] = 10.0
    checks = {m: OK_CHECKS for m in HOUR[:4]}
    checks[HOUR[2]] = [("ssh", 0, 0), ("web", 1, 40)]
    checks[HOUR[3]] = [("ssh", 1, 3000), ("web", 1, 40)]
    out = gd.classify_minutes("h", HOUR[:4], checks, set(), samples, [], True)
    assert out == [("up", ""), ("degraded", "memory pressure"), ("degraded", "ssh not answering"), ("degraded", "slow")]
    quiet = gd.classify_minutes("h", HOUR[:2], checks, set(), samples, [], True, psi_limit=11.0)
    assert quiet == [("up", ""), ("up", "")]


def test_classify_without_any_record_is_all_unknown():
    assert gd.classify_minutes("h", HOUR[:3], {}, set(), {}, [], True) == [("unknown", "")] * 3
    assert gd.classify_minutes("h", HOUR[:3], {}, set(), {}, [], False) == [("unknown", "")] * 3


def test_uptime_summary_counts_degraded_as_up_and_merges_incidents_newest_first():
    states = [
        ("unknown", ""),
        ("up", ""),
        ("degraded", "slow"),
        ("degraded", "slow"),
        ("up", ""),
        ("down", "x"),
        ("degraded", "slow"),
        ("up", ""),
    ]
    doc = gd.uptime_summary("h", list(range(MIN0, MIN0 + 8)), states)
    assert doc["up_pct"] == round(6 * 100 / 7, 2) and doc["degraded_pct"] == round(3 * 100 / 7, 2)
    assert doc["down_pct"] == round(100 / 7, 2) and doc["unknown_pct"] == 12.5
    assert doc["days"] == [{"day": "2026-10-05", "up": 3, "degraded": 3, "down": 1, "unknown": 1}]
    assert doc["incidents"] == [
        {"start": (MIN0 + 5) * 60, "end": (MIN0 + 7) * 60, "state": "down", "reason": "x + slow"},
        {"start": (MIN0 + 2) * 60, "end": (MIN0 + 4) * 60, "state": "degraded", "reason": "slow"},
    ]


def test_uptime_summary_merges_touching_incidents_across_reasons():
    stall = "no heartbeat, no reboot"
    states = [
        ("up", ""),
        ("degraded", stall),
        ("degraded", "memory pressure"),
        ("degraded", stall),
        ("degraded", "memory pressure"),
        ("up", ""),
    ]
    doc = gd.uptime_summary("h", list(range(MIN0, MIN0 + 6)), states)
    assert doc["incidents"] == [
        {
            "start": (MIN0 + 1) * 60,
            "end": (MIN0 + 5) * 60,
            "state": "degraded",
            "reason": "no heartbeat, no reboot + memory pressure",
        }
    ]


def test_uptime_summary_keeps_down_on_an_incident_that_ends_degraded():
    states = [("degraded", "slow"), ("down", "x"), ("degraded", "slow")]
    doc = gd.uptime_summary("h", list(range(MIN0, MIN0 + 3)), states)
    assert doc["incidents"] == [{"start": MIN0 * 60, "end": (MIN0 + 3) * 60, "state": "down", "reason": "slow + x"}]


def test_uptime_summary_keeps_incidents_split_by_a_clean_minute_apart():
    states = [("degraded", "slow"), ("up", ""), ("degraded", "slow")]
    doc = gd.uptime_summary("h", list(range(MIN0, MIN0 + 3)), states)
    assert [(i["start"], i["end"]) for i in doc["incidents"]] == [
        ((MIN0 + 2) * 60, (MIN0 + 3) * 60),
        (MIN0 * 60, (MIN0 + 1) * 60),
    ]


def test_uptime_summary_splits_days_at_utc_midnight_and_caps_incidents():
    start = int(dt.datetime(2026, 10, 5, 23, 59, tzinfo=dt.timezone.utc).timestamp()) // 60
    doc = gd.uptime_summary("h", [start, start + 1], [("up", ""), ("up", "")])
    assert [d["day"] for d in doc["days"]] == ["2026-10-05", "2026-10-06"]
    flapping = [("down", "x") if i % 2 else ("up", "") for i in range(200)]
    assert len(gd.uptime_summary("h", list(range(200)), flapping)["incidents"]) == gd.INCIDENTS_MAX
    empty = gd.uptime_summary("h", [], [])
    assert empty["up_pct"] is None and empty["unknown_pct"] is None and empty["days"] == []


def test_uptime_never_carries_user_names_or_oom_events():
    doc = gd.uptime_summary(
        "h", HOUR[:2], [("degraded", "no heartbeat, no reboot"), ("down", "no heartbeat, rebooted")]
    )
    assert "oom" not in json.dumps(doc).lower()
    assert set(doc) == {"host", "up_pct", "degraded_pct", "down_pct", "unknown_pct", "days", "incidents"}


def test_checks_by_host_groups_rows_by_minute():
    rows = [
        {"ts": 120.5, "host": "a", "check_name": "ssh", "ok": 1, "ms": 3},
        {"ts": 150.0, "host": "a", "check_name": "web", "ok": 0, "ms": 0},
        {"ts": 180.0, "host": "b", "check_name": "ssh", "ok": 1, "ms": 9},
    ]
    assert gd.checks_by_host(rows) == {"a": {2: [("ssh", 1, 3), ("web", 0, 0)]}, "b": {3: [("ssh", 1, 9)]}}


def test_http_server_routes_need_a_user_of_the_box_and_answer_empty_without_a_database():
    def check(s):
        assert request(s.unix(), "GET", "/api/v1/server") == (200, {"stale": True, "series": []})
        assert request(s.unix(), "GET", "/api/v1/server?since=90d")[0] == 200
        assert request(s.unix(), "GET", "/api/v1/uptime") == (200, {"hosts": []})
        status, err = request(s.unix(), "GET", "/api/v1/server?since=91d")
        assert status == 400 and "since is at most" in err["error"]
        status, err = request(s.unix(), "GET", "/api/v1/uptime?since=91d")
        assert status == 400 and "since is at most" in err["error"]
        status, err = request(s.unix(), "GET", "/api/v1/admin/usage")
        assert status == 403 and "admins only" in err["error"]

    with_server(check)

    def stranger(s):
        for path in ("/api/v1/server", "/api/v1/uptime", "/api/v1/admin/usage"):
            status, err = request(s.unix(), "GET", path)
            assert status == 403 and "not a user of this box" in err["error"], path

    with_server(
        stranger, groups={"users": ["dibs-test-no-such-group"], "mesh": [], "admins": ["dibs-test-no-such-group"]}
    )


def test_events_get_the_snapshot_of_the_stall_they_fall_in():
    snaps = [{"ts": 1000.0, "end_ts": 1300.0}]
    events = [{"ts": 950.0, "kind": "oom_kill"}, {"ts": 1200.0, "kind": "stall"}, {"ts": 1361.0, "kind": "oom_kill"}]
    assert [e["snapshot"] for e in gd.attach_snapshots(events, snaps)] == [1000, 1000, None]
    assert gd.attach_snapshots(events[:1], []) == [dict(events[0], snapshot=None)]


def test_rollup_doc_marks_a_listed_kill_and_adds_an_unlisted_one_by_size():
    top = [
        {"user": "bob", "pid": 5, "name": "python3", "rss_mib": 12000, "age_s": 9, "cpu_milli": 1000},
        {"user": "amy", "pid": 6, "name": "ruby", "rss_mib": 6000, "age_s": 8, "cpu_milli": 100},
    ]
    kills = [{"user": "bob", "detail": "python3 12.0 GB"}, {"user": "amy", "detail": "code 512.0 MB"}]
    doc = gd.rollup_doc(top, kills, 77)
    assert doc["source"] == "rollup" and doc["taken"] == 77
    assert [(r["name"], r["killed"], r["absent"]) for r in doc["processes"]] == [
        ("python3", True, False),
        ("ruby", False, False),
        ("code", True, True),
    ]
    assert doc["processes"][-1]["rss_mib"] == 512 and doc["processes"][-1]["pid"] is None


def test_rollup_doc_sorts_by_rss_and_reads_gigabyte_kills():
    doc = gd.rollup_doc(
        [{"user": "a", "pid": 1, "name": "x", "rss_mib": 900, "age_s": 1, "cpu_milli": 0}],
        [{"user": "b", "detail": "(systemd-cored) 1.5 GB"}],
        None,
    )
    assert [r["name"] for r in doc["processes"]] == ["(systemd-cored)", "x"] and doc["processes"][0]["rss_mib"] == 1536


def test_http_admin_event_is_for_admins_and_answers_404_without_data():
    def as_user(s):
        assert request(s.unix(), "GET", "/api/v1/admin/events/1791200000")[0] == 403

    with_server(as_user)

    def as_admin(s):
        status, err = request(s.unix(), "GET", "/api/v1/admin/events/1791200000")
        assert status == 404 and "no snapshot or rollup" in err["error"]
        assert request(s.unix(), "GET", "/api/v1/admin/events/99999999999999999999")[0] == 404

    with_server(as_admin, admin_users=[ME])


def test_disk_summary_totals_users_over_filesystems_largest_first():
    rows = [
        {"user": "bob", "fs": "/home", "own_mib": 100, "container_mib": 0, "soft_mib": 0},
        {"user": "amy", "fs": "/home", "own_mib": 300, "container_mib": 50, "soft_mib": 400},
        {"user": "amy", "fs": "/", "own_mib": 40, "container_mib": 10, "soft_mib": 0},
    ]
    assert gd.disk_summary(rows) == [
        {
            "user": "amy",
            "total_mib": 400,
            "own_mib": 340,
            "container_mib": 60,
            "fs": {"/home": 350, "/": 50},
            "quota": {"used_mib": 340, "soft_mib": 440},
        },
        {"user": "bob", "total_mib": 100, "own_mib": 100, "container_mib": 0, "fs": {"/home": 100}, "quota": None},
    ]


def test_disk_summary_quota_ignores_a_filesystem_clamped_to_one_kib():
    rows = [
        {"user": "bob", "fs": "/home", "own_mib": 300, "container_mib": 0, "soft_mib": 180},
        {"user": "bob", "fs": "/", "own_mib": 20, "container_mib": 0, "soft_mib": 1},
    ]
    assert gd.disk_summary(rows)[0]["quota"] == {"used_mib": 320, "soft_mib": 200}


def test_http_admin_usage_answers_every_section_and_checks_its_arguments():
    def check(s):
        assert request(s.unix(), "GET", "/api/v1/admin/usage?since=90d&user=bob") == (
            200,
            {
                "users": [],
                "series": [],
                "top": [],
                "events": [],
                "host": {},
                "host_series": [],
                "disk": {"ts": None, "users": [], "series": []},
            },
        )
        status, err = request(s.unix(), "GET", "/api/v1/admin/usage?since=91d")
        assert status == 400 and "since is at most" in err["error"]
        status, err = request(s.unix(), "GET", "/api/v1/admin/usage?ts=soon")
        assert status == 400 and "epoch seconds" in err["error"]
        assert request(s.unix(), "GET", "/api/v1/admin/usage?ts=1791200000")[0] == 200

    with_server(check, admin_users=[ME])


MAINT = "/api/v1/admin/maintenance"


def win(window_id, start, end, reason="kernel update", cancelled=False, ended_by=None, actor="zoe"):
    return {
        "id": window_id,
        "start": start,
        "end": end,
        "reason": reason,
        "actor": actor,
        "created": start - H,
        "cancelled": cancelled,
        "ended_by": ended_by,
    }


def squeue_items():
    return gd.build_items(gd.parse_squeue_json(SQUEUE_ITEMS), STATE, NOTES, "zoe")


def conflict_actions(items, start, end, now=NOW):
    return {c["id"]: c["action"] for c in gd.classify_conflicts(items, start, end, now)}


def published(s):
    return Path(s.app.cfg["maintenance"]).read_text()


def admin_notices(s):
    out = [json.loads(p.read_text()) for p in sorted(Path(s.app.cfg["outbox"]).iterdir())]
    return [m["text"] for m in out if m["to"] == "admins"]


def test_window_state_is_derived_from_the_clock():
    w = win(1, 1000, 2000)
    assert [gd.window_state(w, t) for t in (999, 1000, 1999, 2000, 5000)] == [
        "scheduled",
        "active",
        "active",
        "done",
        "done",
    ]
    assert gd.window_state(dict(w, cancelled=True), 1500) == "cancelled"
    assert gd.window_state(dict(w, end=1200, ended_by="zoe"), 1500) == "done"
    assert gd.window_doc(w, 1500) == {
        "id": 1,
        "start": 1000,
        "end": 2000,
        "reason": "kernel update",
        "actor": "zoe",
        "created": 1000 - H,
        "state": "active",
        "ended_by": None,
    }


def test_maintenance_store_drops_junk_and_keeps_ids_ahead():
    assert gd.clean_store(None) == gd.new_store() == {"next_id": 1, "windows": []}
    assert gd.clean_store({"windows": "x"}) == gd.new_store()
    store = gd.clean_store({"next_id": 2, "windows": [win(5, 10, 20), {"id": 6}, "x", dict(win(7, 1, 2), start="1")]})
    assert [w["id"] for w in store["windows"]] == [5] and store["next_id"] == 6
    assert gd.clean_store({"next_id": 9, "windows": [win(5, 10, 20)]})["next_id"] == 9
    assert (
        gd.clean_store({"windows": [{k: v for k, v in win(5, 1, 2).items() if k != "ended_by"}]})["windows"][0][
            "ended_by"
        ]
        is None
    )


def test_maintenance_store_prunes_old_done_and_cancelled_windows():
    day = 86400
    store = {
        "next_id": 9,
        "windows": [
            win(1, NOW - 100 * day, NOW - 99 * day),
            win(2, NOW - 10 * day, NOW - 9 * day),
            win(3, NOW - 100 * day, NOW - 99 * day, cancelled=True),
            win(4, NOW + day, NOW + 2 * day),
            win(5, NOW - 100 * day, NOW + day),
            win(6, NOW + day, NOW + 2 * day, cancelled=True),
        ],
    }
    assert [w["id"] for w in gd.prune_store(store, NOW)["windows"]] == [2, 4, 5, 6]
    assert store["next_id"] == 9


def test_windows_file_has_one_line_per_live_window_by_start():
    windows = [
        win(3, NOW + 3 * H, NOW + 4 * H, "late"),
        win(1, NOW - H, NOW + H, "active now"),
        win(
            2,
            NOW + H,
            NOW + 2 * H,
            "tab\tand\nnewline" + "x" * 600,
        ),
        win(4, NOW + 5 * H, NOW + 6 * H, "gone", cancelled=True, ended_by="zoe"),
        win(5, NOW - 3 * H, NOW - 2 * H, "over"),
        win(6, NOW - 2 * H, NOW - H, "ended early", ended_by="a"),
    ]
    lines = gd.windows_text(windows, NOW).splitlines()
    assert gd.windows_text(windows, NOW).endswith("\n")
    assert lines[0] == f"1 {NOW - H} {NOW + H} active now"
    assert lines[2] == f"3 {NOW + 3 * H} {NOW + 4 * H} late"
    assert len(lines) == 3
    assert lines[1].startswith(f"2 {NOW + H} {NOW + 2 * H} tab and newline") and len(lines[1].split(" ", 3)[3]) == 500
    assert gd.windows_text([], NOW) == ""
    assert gd.windows_text([win(1, NOW, NOW + 1, "ends one second ahead")], NOW + 1) == ""


def test_overlap_counts_live_windows_only_and_end_is_exclusive():
    windows = [
        win(1, NOW + H, NOW + 2 * H),
        win(2, NOW + 5 * H, NOW + 6 * H, cancelled=True),
        win(3, NOW - 5 * H, NOW - 4 * H),
    ]
    assert gd.overlapping_window(windows, NOW + 2 * H - 1, NOW + 3 * H, NOW)["id"] == 1
    assert gd.overlapping_window(windows, NOW + 2 * H, NOW + 3 * H, NOW) is None
    assert gd.overlapping_window(windows, NOW, NOW + H, NOW) is None
    assert gd.overlapping_window(windows, NOW, NOW + H + 1, NOW)["id"] == 1
    assert gd.overlapping_window(windows, NOW + 5 * H, NOW + 6 * H, NOW) is None
    assert gd.overlapping_window(windows, NOW - 5 * H, NOW - 4 * H, NOW) is None
    assert gd.overlapping_window(windows, NOW, NOW + 3 * H, NOW, skip=1) is None


def test_conflicts_trim_what_runs_across_the_start_and_deny_pending_bookings():
    items = squeue_items()
    assert conflict_actions(items, local(2026, 10, 7, 8, 0), local(2026, 10, 7, 10, 0)) == {
        124: "trim",
        125: "deny",
        126: "trim",
        127: "trim",
    }
    assert conflict_actions(items, local(2026, 10, 9, 0, 0), local(2026, 10, 9, 23, 0)) == {128: "deny", 127: "trim"}
    assert conflict_actions(items, local(2026, 10, 12, 0, 0), local(2026, 10, 12, 1, 0)) == {127: "trim"}


def test_conflicts_cancel_approved_bookings_and_claims_starting_inside():
    items = squeue_items()
    assert conflict_actions(items, local(2026, 10, 6, 8, 0), local(2026, 10, 6, 10, 0)) == {
        123: "trim",
        124: "trim",
        126: "cancel",
        127: "trim",
    }
    pending_claim = dict(items[0], id=300, kind="claim", state="pending", start=NOW + 2 * H, end=NOW + 4 * H)
    found = gd.classify_conflicts([pending_claim], NOW + H, NOW + 3 * H, NOW)
    assert found == [
        {
            "id": 300,
            "user": "amy",
            "kind": "claim",
            "state": "pending",
            "start": NOW + 2 * H,
            "end": NOW + 4 * H,
            "request_gb": pending_claim["request_gb"],
            "cores": None,
            "action": "cancel",
        }
    ]
    assert gd.classify_conflicts([pending_claim], NOW + 4 * H + gd.MAINT_MARGIN_S, NOW + 5 * H, NOW) == []
    assert gd.classify_conflicts([pending_claim], NOW, NOW + 2 * H, NOW) == []


def test_conflicts_cancel_whatever_runs_when_the_window_starts_now():
    items = squeue_items()
    assert conflict_actions(items, NOW, NOW + 2 * H) == {
        123: "cancel",
        124: "cancel",
        127: "cancel",
        129: "cancel",
        131: "cancel",
    }


def test_conflicts_include_what_ends_inside_the_margin_before_a_window():
    start = NOW + H
    item = dict(squeue_items()[0], start=NOW - H)
    found = gd.classify_conflicts([dict(item, end=start - 60)], start, start + H, NOW)
    assert [c["action"] for c in found] == ["trim"]
    assert gd.classify_conflicts([dict(item, end=start - gd.MAINT_MARGIN_S)], start, start + H, NOW) == []


def test_a_trim_leaving_under_a_minute_becomes_a_cancel():
    item = dict(squeue_items()[0], start=NOW - H, end=NOW + 5 * H)
    start = NOW + 30
    for began, action in ((start - 179, "cancel"), (start - 180, "trim"), (start - 3 * H, "trim")):
        found = gd.classify_conflicts([dict(item, start=began)], start, start + H, NOW)
        assert [c["action"] for c in found] == [action], began
    assert gd.trim_minutes(1000 + gd.MAINT_MARGIN_S + 3 * 60 + 59, 1000) == 3
    assert gd.trim_minutes(1000 + gd.MAINT_MARGIN_S + 60, 1000) == 1


def test_conflict_refusal_lists_every_conflict_and_how_to_confirm():
    w = win(None, local(2026, 10, 6, 8, 0), local(2026, 10, 6, 10, 0))
    found = gd.classify_conflicts(squeue_items(), w["start"], w["end"], NOW)
    text = gd.conflict_refusal(w, found)
    assert text.startswith(
        "maintenance from Tue 2026-10-06 08:00 to Tue 2026-10-06 10:00 overlaps 4 claims and bookings:"
    )
    assert (
        "- claim 123 of zoe (40 GB, waiting, Mon 2026-10-05 11:00 to Tue 2026-10-06 11:00): cut to end by Tue 2026-10-06 07:58"
        in text
    )
    assert "- booking 126 of zoe (30 GB, approved, Tue 2026-10-06 09:00 to Wed 2026-10-07 09:00): cancel" in text
    assert "- claim 127 of zoe (10 GB, pending, now to an unknown end): cut to end by Tue 2026-10-06 07:58" in text
    assert text.count("\n- ") == 4
    assert text.endswith(
        '"cancel_overlapping": true to resolve them (dibs maint: --cancel-overlapping, '
        'inbox command: end it with "cancel overlapping")'
    )
    done = gd.conflict_line(found[2], w["start"], True)
    assert done.endswith(": cancelled")
    assert gd.conflict_line(dict(found[0], action="deny"), w["start"], True).endswith(": denied")


def test_plan_window_reports_conflicts_and_changes_nothing():
    ident = {"user": "zoe"}
    store = {"next_id": 2, "windows": [win(1, local(2026, 10, 8, 0, 0), local(2026, 10, 8, 4, 0))]}
    before = json.dumps(store)
    body = {"from": "2026-10-06T08:00", "for": "2h", "reason": "psu swap"}
    current, proposed, found = gd.plan_window(store, squeue_items(), ident, body, None, NOW)
    assert current is None and proposed["id"] is None and proposed["actor"] == "zoe"
    assert (proposed["start"], proposed["end"]) == (local(2026, 10, 6, 8, 0), local(2026, 10, 6, 10, 0))
    assert {c["id"]: c["action"] for c in found} == {123: "trim", 124: "trim", 126: "cancel", 127: "trim"}
    assert json.dumps(store) == before
    code, msg = api_error(
        gd.plan_window, store, [], ident, {"from": "2026-10-08T03:00", "for": "2h", "reason": "x"}, None, NOW
    )
    assert code == 409 and "overlaps maintenance 1 from Thu 2026-10-08 00:00" in msg
    moved = gd.plan_window(store, squeue_items(), ident, {"from": "2026-10-07T08:00"}, 1, NOW)
    assert moved[1]["id"] == 1 and moved[1]["end"] - moved[1]["start"] == 4 * H
    assert {c["id"] for c in moved[2]} == {124, 125, 126, 127}


def test_window_changes_keep_length_and_only_stretch_active_windows():
    scheduled = win(1, NOW + 2 * H, NOW + 5 * H)
    active = win(2, NOW - H, NOW + H)
    assert gd.window_request({"from": "now+4h"}, NOW, scheduled) == (NOW + 4 * H, NOW + 7 * H, "kernel update")
    assert gd.window_request({"for": "1h", "reason": "other"}, NOW, scheduled) == (NOW + 2 * H, NOW + 3 * H, "other")
    assert gd.window_request({"for": "6h"}, NOW, active) == (NOW - H, NOW + 5 * H, "kernel update")
    assert gd.window_request({"reason": "psu"}, NOW, active) == (NOW - H, NOW + H, "psu")
    code, msg = api_error(gd.window_request, {"from": "now+1h"}, NOW, active)
    assert code == 409 and "has started" in msg
    code, msg = api_error(gd.window_request, {"for": "30m"}, NOW, active)
    assert code == 409 and "in the past" in msg and "dibs maint end 2" in msg
    code, msg = api_error(gd.window_request, {}, NOW, scheduled)
    assert code == 400 and '"from", "for", "reason"' in msg
    code, msg = api_error(gd.window_request, {"for": "8d"}, NOW, scheduled)
    assert code == 400 and "at most 7d" in msg


def test_claims_are_cut_to_the_next_window_or_refused():
    windows = [win(1, NOW + H, NOW + 3 * H, "psu"), win(2, NOW + 10 * H, NOW + 11 * H, cancelled=True)]
    host = "gpu1"
    assert gd.claim_clamp(windows, NOW, 30 * 60, NOW, host) == 30 * 60
    last = H - gd.MAINT_MARGIN_S
    assert gd.claim_clamp(windows, NOW, last, NOW, host) == last
    assert gd.claim_clamp(windows, NOW, H, NOW, host) == last
    assert gd.claim_clamp(windows, NOW, 3 * H, NOW, host) == last
    assert gd.claim_clamp(windows, NOW + 0.5, 3 * H, NOW, host) == last - 60
    assert gd.claim_clamp(windows, NOW + 3 * H, 3 * H, NOW, host) == 3 * H
    assert gd.claim_clamp(windows, NOW + last - 300, 3 * H, NOW, host) == 300
    code, msg = api_error(gd.claim_clamp, windows, NOW + last - 299, 3 * H, NOW, host)
    assert code == 409 and "leave under 5m" in msg and "maintenance 1 from Mon 2026-10-05 13:00" in msg
    code, msg = api_error(gd.claim_clamp, windows, NOW + 2 * H, H, NOW, host)
    assert code == 409 and "would start inside maintenance 1" in msg and "claim again after Mon 2026-10-05 15:00" in msg
    active = [win(1, NOW - H, NOW + H, "psu swap")]
    assert api_error(gd.claim_clamp, active, NOW, H, NOW, host) == (
        409,
        "gpu1 is down for maintenance until Mon 2026-10-05 13:00: psu swap",
    )
    assert gd.claim_clamp(active, NOW + H, H, NOW, host) == H


def test_bookings_and_extensions_into_a_window_name_it():
    windows = [win(1, NOW + 2 * H, NOW + 4 * H, "psu")]
    gd.booking_clash(windows, NOW, NOW + 2 * H - gd.MAINT_MARGIN_S, NOW, "a booking")
    assert api_error(gd.booking_clash, windows, NOW, NOW + 2 * H - gd.MAINT_MARGIN_S + 1, NOW, "a booking")[0] == 409
    gd.booking_clash(windows, NOW + 4 * H, NOW + 5 * H, NOW, "a booking")
    code, msg = api_error(gd.booking_clash, windows, NOW + H, NOW + 3 * H, NOW, "booking 126")
    assert code == 409
    assert msg == (
        "booking 126 would run into maintenance 1 from Mon 2026-10-05 14:00 to Mon 2026-10-05 16:00: psu, "
        "it has to end by Mon 2026-10-05 13:58 or start after Mon 2026-10-05 16:00"
    )
    assert api_error(gd.booking_clash, windows, NOW + 3 * H, NOW + 9 * H, NOW, "claim 3 with 6h")[0] == 409
    assert gd.booking_clash([], NOW, NOW + 9 * H, NOW, "booking 1") is None


def test_window_mail_and_notice_say_when_why_what_and_who():
    w = win(4, local(2026, 10, 6, 8, 0), local(2026, 10, 6, 12, 0), "psu swap", actor="amy")
    first, body = gd.window_mail("gpu1", w, "scheduled", "amy", "https://gpu.example/")
    assert first == "gpu1 maintenance scheduled: from Tue 2026-10-06 08:00 to Tue 2026-10-06 12:00"
    lines = body.splitlines()
    assert lines[0] == "When: from Tue 2026-10-06 08:00 to Tue 2026-10-06 12:00 (4h)" and lines[1] == "Why: psu swap"
    assert "new logins" in lines[2] and "logged out" in lines[2] and "cancelled" in lines[2] and "refused" in lines[2]
    assert lines[3:] == ["Scheduled by: amy", "Dashboard: https://gpu.example/"]
    before = win(4, local(2026, 10, 6, 6, 0), local(2026, 10, 6, 7, 0), "old")
    first, body = gd.window_mail("gpu1", w, "changed", "zoe", "", before)
    assert first.startswith("gpu1 maintenance changed:") and "Changed by: zoe" in body
    assert "It was from Tue 2026-10-06 06:00 to Tue 2026-10-06 07:00: old" in body and "Dashboard" not in body
    first, body = gd.window_mail("gpu1", w, "cancelled", "zoe", "https://gpu.example/")
    assert first.endswith("12:00 cancelled") and "cancelled by zoe, nothing changes" in body
    found = gd.classify_conflicts(squeue_items(), w["start"], w["end"], NOW)
    failed = [{"id": 9, "kind": "claim", "user": "bob", "error": "scancel refused: busy"}]
    notice = gd.window_notice(w, "scheduled", "amy", found[:1], failed).splitlines()
    assert (
        notice[0] == "maintenance 4 scheduled by amy: from Tue 2026-10-06 08:00 to Tue 2026-10-06 12:00 (4h), psu swap"
    )
    assert notice[1].startswith("- claim 123 of zoe") and notice[1].endswith("cut to end by Tue 2026-10-06 07:58")
    assert notice[2] == "- claim 9 of bob NOT resolved: scancel refused: busy"


def test_box_users_are_listed_members_and_primary_members_of_the_user_groups_once():
    group = grp.getgrnam(MY_GROUP)
    app = gd.App(
        dict(
            gd.load_config(None),
            tailscale=False,
            groups={"users": [MY_GROUP, "dibs-test-no-such-group", MY_GROUP], "mesh": [], "admins": []},
        )
    )
    primary = {p.pw_name for p in pwd.getpwall() if p.pw_gid == group.gr_gid}
    assert ME in primary
    assert app.box_users() == sorted(set(group.gr_mem) | primary)


def test_resolving_collects_every_failure_and_stops_at_none():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        app = inbox_app(tmp, admin_users=[ME])
        w = win(1, local(2026, 10, 6, 8, 0), local(2026, 10, 6, 10, 0), "psu")
        found = gd.classify_conflicts(squeue_items(), w["start"], w["end"], NOW)
        resolved, failed = gd.resolve_conflicts(app, {"user": ME, "admin": True}, w, found)
        assert resolved == [] and [f["id"] for f in failed] == [123, 124, 126, 127]
        assert failed[0]["error"] == "claim 123 is no longer in the queue"
        assert failed[2]["error"] == "no booking 126 in the queue, GET /api/v1/bookings lists them"
        assert os.listdir(tmp / "outbox") == []


def test_http_maintenance_create_change_cancel_and_end():
    def check(s):
        now = time.time()
        status, out = request(s.unix(), "POST", MAINT, {"from": "now+2h", "for": "3h", "reason": " kernel update "})
        assert status == 201 and out["conflicts"] == [], out
        w1 = out["window"]
        assert sorted(w1) == ["actor", "created", "end", "ended_by", "id", "reason", "start", "state"]
        assert (w1["id"], w1["state"], w1["actor"], w1["ended_by"], w1["reason"]) == (
            1,
            "scheduled",
            ME,
            None,
            "kernel update",
        )
        assert w1["end"] - w1["start"] == 3 * H and 2 * H - 5 <= w1["start"] - now <= 2 * H + 5
        assert published(s) == f"1 {w1['start']} {w1['end']} kernel update\n"
        assert oct(os.stat(s.app.cfg["maintenance"]).st_mode & 0o777) == "0o644"
        store = json.loads(Path(s.app.cfg["maintenance_store"]).read_text())
        assert store["next_id"] == 2 and store["windows"][0]["cancelled"] is False
        assert request(s.unix(), "GET", "/api/v1/maintenance") == (200, {"windows": [w1]})
        assert request(s.unix(), "GET", "/api/v1/state")[1]["maintenance"] == [w1]

        status, out = request(s.unix(), "POST", f"{MAINT}/1", {"for": "4h", "reason": "kernel and psu"})
        assert status == 200 and out["conflicts"] == []
        w1 = out["window"]
        assert w1["end"] - w1["start"] == 4 * H and w1["reason"] == "kernel and psu" and w1["id"] == 1
        assert published(s) == f"1 {w1['start']} {w1['end']} kernel and psu\n"
        status, out = request(s.unix(), "POST", f"{MAINT}/1", {"from": "now+5h"})
        assert status == 200 and out["window"]["end"] - out["window"]["start"] == 4 * H
        w1 = out["window"]
        assert 5 * H - 5 <= w1["start"] - now <= 5 * H + 5
        status, out = request(s.unix(), "POST", f"{MAINT}/1", {"for": "2h", "plan": True})
        assert status == 200 and out["window"]["end"] - out["window"]["start"] == 2 * H and out["conflicts"] == []
        assert request(s.unix(), "GET", "/api/v1/maintenance")[1]["windows"] == [w1]
        status, out = request(s.unix(), "POST", f"{MAINT}/1", {"reason": "kernel and psu"})
        assert status == 200 and out["window"] == w1

        status, out = request(s.unix(), "POST", MAINT, {"from": "now+3h", "for": "30m", "reason": "first"})
        assert status == 201 and out["window"]["id"] == 2
        w2 = out["window"]
        assert published(s) == (f"2 {w2['start']} {w2['end']} first\n1 {w1['start']} {w1['end']} kernel and psu\n")
        assert [w["id"] for w in request(s.unix(), "GET", "/api/v1/maintenance")[1]["windows"]] == [2, 1]

        status, err = request(s.unix(), "DELETE", f"{MAINT}/1?expect=active")
        assert status == 409 and "maintenance 1 is scheduled, not active" in err["error"]
        status, out = request(s.unix(), "DELETE", f"{MAINT}/1?expect=scheduled")
        assert status == 200 and out["window"]["state"] == "cancelled" and out["window"]["ended_by"] == ME
        assert published(s) == f"2 {w2['start']} {w2['end']} first\n"
        assert request(s.unix(), "GET", "/api/v1/maintenance")[1]["windows"] == [w2]
        status, err = request(s.unix(), "DELETE", f"{MAINT}/1")
        assert status == 409 and "maintenance 1 is cancelled" in err["error"]
        status, err = request(s.unix(), "POST", f"{MAINT}/1", {"for": "1h"})
        assert status == 409 and "maintenance 1 is cancelled" in err["error"]
        assert request(s.unix(), "DELETE", f"{MAINT}/99")[0] == 404
        assert request(s.unix(), "DELETE", f"{MAINT}/2?expect=soon")[0] == 400

        status, out = request(s.unix(), "POST", MAINT, {"from": "now", "for": "1h", "reason": "emergency"})
        assert status == 201 and out["window"]["state"] == "active" and out["window"]["id"] == 3
        w3 = out["window"]
        assert published(s).splitlines()[0] == f"3 {w3['start']} {w3['end']} emergency"
        status, err = request(s.unix(), "POST", f"{MAINT}/3", {"from": "now+1h"})
        assert status == 409 and "has started" in err["error"]
        status, out = request(s.unix(), "POST", f"{MAINT}/3", {"for": "2h", "reason": "emergency and more"})
        assert status == 200 and out["window"]["end"] == w3["start"] + 2 * H and out["window"]["state"] == "active"
        status, err = request(s.unix(), "DELETE", f"{MAINT}/3?expect=scheduled")
        assert status == 409 and "maintenance 3 is active, not scheduled" in err["error"]
        status, out = request(s.unix(), "DELETE", f"{MAINT}/3?expect=active")
        assert status == 200 and out["window"]["state"] == "done" and out["window"]["ended_by"] == ME
        assert out["window"]["end"] <= time.time() and out["window"]["start"] == w3["start"]
        assert published(s) == f"2 {w2['start']} {w2['end']} first\n"
        status, err = request(s.unix(), "DELETE", f"{MAINT}/3")
        assert status == 409 and "maintenance 3 is done" in err["error"]

        notices = admin_notices(s)
        assert [n.split(" by ")[0] for n in notices] == [
            "maintenance 1 scheduled",
            "maintenance 1 changed",
            "maintenance 1 changed",
            "maintenance 2 scheduled",
            "maintenance 1 cancelled",
            "maintenance 3 scheduled",
            "maintenance 3 changed",
            "maintenance 3 ended",
        ]

    with_server(check, admin_users=[ME], groups={"users": ["dibs-test-no-such-group"], "mesh": [], "admins": []})


def test_http_maintenance_mails_every_user_for_scheduled_windows_only():
    group = next((g for g in grp.getgrall() if g.gr_mem), None)
    if group is None:
        return

    def check(s):
        def mails():
            out = [json.loads(p.read_text()) for p in sorted(Path(s.app.cfg["outbox"]).iterdir())]
            return [(m["to"], m["text"]) for m in out if m["to"] != "admins"]

        status, out = request(s.unix(), "POST", MAINT, {"from": "now+2h", "for": "3h", "reason": "psu swap"})
        assert status == 201
        got = mails()
        assert sorted(to for to, _ in got) == sorted(set(group.gr_mem))
        text = got[0][1]
        assert text.startswith(f"{s.app.host} maintenance scheduled: from ") and "Why: psu swap" in text
        assert f"Scheduled by: {ME}" in text and "Dashboard: https://gpu.example/" in text and "logged out" in text
        request(s.unix(), "POST", f"{MAINT}/1", {"reason": "psu swap and fan"})
        assert len(mails()) == 2 * len(set(group.gr_mem))
        request(s.unix(), "POST", f"{MAINT}/1", {"reason": "psu swap and fan"})
        assert len(mails()) == 2 * len(set(group.gr_mem))
        request(s.unix(), "DELETE", f"{MAINT}/1")
        assert len(mails()) == 3 * len(set(group.gr_mem)) and "was cancelled by" in mails()[-1][1]
        request(s.unix(), "POST", MAINT, {"from": "now", "for": "1h", "reason": "emergency"})
        before = len(mails())
        assert before == 4 * len(set(group.gr_mem))
        request(s.unix(), "POST", f"{MAINT}/2", {"for": "2h"})
        request(s.unix(), "DELETE", f"{MAINT}/2")
        assert len(mails()) == before

    with_server(
        check,
        admin_users=[ME],
        dashboard_url="https://gpu.example/",
        groups={"users": [group.gr_name, "dibs-test-no-such-group", group.gr_name], "mesh": [], "admins": []},
    )


def test_http_maintenance_validates_its_body():
    def check(s):
        good = {"from": "now+1h", "for": "1h", "reason": "x"}
        for bad, needle in (
            (dict(good, **{"from": None}), '"from" is required'),
            ({"for": "1h", "reason": "x"}, '"from"'),
            ({"from": "now+1h", "reason": "x"}, '"for" is required'),
            ({"from": "now+1h", "for": "1h"}, '"reason" is required'),
            (dict(good, reason="  "), '"reason" is required'),
            (dict(good, reason="a\nb"), "control characters"),
            (dict(good, reason="x" * 501), "at most 500"),
            (dict(good, **{"from": "yesterday"}), "tomorrow HH:MM"),
            (dict(good, **{"from": "2020-01-01T10:00"}), "in the past"),
            (dict(good, **{"from": "now+91d"}), "at most 90 days ahead"),
            (dict(good, **{"from": 5}), '"from" must be a string'),
            (dict(good, **{"for": "0m"}), "more than 0"),
            (dict(good, **{"for": "8d"}), "at most 7d"),
            (dict(good, **{"for": "soon"}), "D-HH:MM:SS"),
            (dict(good, **{"for": 3}), '"for" must be a duration'),
            (dict(good, plan="yes"), '"plan" must be true or false'),
            (dict(good, cancel_overlapping=1), '"cancel_overlapping" must be true or false'),
        ):
            status, err = request(s.unix(), "POST", MAINT, bad)
            assert status == 400 and needle in err["error"], (bad, status, err)
        assert request(s.unix(), "GET", "/api/v1/maintenance") == (200, {"windows": []})
        assert not Path(s.app.cfg["maintenance_store"]).exists()
        status, out = request(s.unix(), "POST", MAINT, dict(good, **{"from": "now+167h", "for": "7d"}))
        assert status == 201 and out["window"]["end"] - out["window"]["start"] == 7 * 86400
        status, err = request(s.unix(), "POST", f"{MAINT}/1", {})
        assert status == 400 and "give" in err["error"]
        assert request(s.unix(), "POST", f"{MAINT}/7", {"for": "1h"})[0] == 404

    with_server(check, admin_users=[ME])


def test_http_maintenance_plan_changes_nothing():
    def check(s):
        status, out = request(s.unix(), "POST", MAINT, {"from": "now+2h", "for": "3h", "reason": "psu", "plan": True})
        assert status == 200 and out["conflicts"] == []
        assert out["window"]["id"] is None and out["window"]["state"] == "scheduled" and out["window"]["actor"] == ME
        assert out["window"]["end"] - out["window"]["start"] == 3 * H and out["window"]["ended_by"] is None
        assert not Path(s.app.cfg["maintenance_store"]).exists() and not Path(s.app.cfg["maintenance"]).exists()
        assert admin_notices(s) == []
        status, out = request(s.unix(), "POST", MAINT, {"from": "now", "for": "1h", "reason": "psu", "plan": True})
        assert status == 200 and out["window"]["state"] == "scheduled"
        assert request(s.unix(), "GET", "/api/v1/maintenance") == (200, {"windows": []})

    with_server(check, admin_users=[ME])


def test_http_overlapping_maintenance_windows_are_refused():
    def check(s):
        status, out = request(s.unix(), "POST", MAINT, {"from": "now+1h", "for": "3h", "reason": "first"})
        assert status == 201
        first = out["window"]
        status, err = request(s.unix(), "POST", MAINT, {"from": "now+2h", "for": "1h", "reason": "second"})
        assert status == 409 and "overlaps maintenance 1 from" in err["error"] and "first" in err["error"]
        status, err = request(
            s.unix(), "POST", MAINT, {"from": "now+30m", "for": "2h", "reason": "second", "plan": True}
        )
        assert status == 409 and "overlaps maintenance 1" in err["error"]
        status, out = request(s.unix(), "POST", MAINT, {"from": "now+4h", "for": "1h", "reason": "second"})
        assert status == 201, out
        second = out["window"]
        assert abs(second["start"] - first["end"]) <= 2
        status, err = request(s.unix(), "POST", f"{MAINT}/2", {"from": "now+3h"})
        assert status == 409 and "overlaps maintenance 1" in err["error"]
        status, err = request(s.unix(), "POST", f"{MAINT}/1", {"for": "5h"})
        assert status == 409 and "overlaps maintenance 2" in err["error"]
        assert request(s.unix(), "DELETE", f"{MAINT}/1")[0] == 200
        status, out = request(s.unix(), "POST", MAINT, {"from": "now+2h", "for": "1h", "reason": "third"})
        assert status == 201 and out["window"]["id"] == 3

    with_server(check, admin_users=[ME])


def test_http_maintenance_needs_an_admin():
    def check(s):
        body = {"from": "now+1h", "for": "1h", "reason": "x"}
        for method, path in (("POST", MAINT), ("POST", f"{MAINT}/1"), ("DELETE", f"{MAINT}/1")):
            status, err = request(s.unix(), method, path, body if method == "POST" else None)
            assert status == 403 and "admins only" in err["error"], (path, status, err)
        assert request(s.tcp(), "POST", MAINT, body)[0] == 403
        assert request(s.unix(), "GET", "/api/v1/maintenance") == (200, {"windows": []})
        assert not Path(s.app.cfg["maintenance_store"]).exists()

    with_server(check)


def test_http_maintenance_is_off_without_a_store():
    def check(s):
        status, err = request(s.unix(), "POST", MAINT, {"from": "now+1h", "for": "1h", "reason": "x"})
        assert status == 409 and "maintenance_store" in err["error"]
        assert request(s.unix(), "GET", "/api/v1/maintenance") == (200, {"windows": []})

    with_server(check, admin_users=[ME], maintenance_store="")


def test_http_claims_follow_the_windows():
    def check(s):
        status, out = request(s.unix(), "POST", MAINT, {"from": "now+1h", "for": "2h", "reason": "psu"})
        assert status == 201
        w = out["window"]
        claim = {"gb": 10, "plan": True}
        status, out = request(s.unix(), "POST", "/api/v1/claims", dict(claim, **{"for": "3h"}))
        assert status == 200 and out["minutes"] in (57, 58), out
        status, out = request(s.unix(), "POST", "/api/v1/claims", dict(claim, **{"for": "20m"}))
        assert status == 200 and out["minutes"] == 20
        status, err = request(s.unix(), "POST", "/api/v1/claims", dict(claim, **{"for": "1h", "from": "now+90m"}))
        assert status == 409 and "would start inside maintenance 1" in err["error"] and "psu" in err["error"]
        status, out = request(s.unix(), "POST", "/api/v1/claims", dict(claim, **{"for": "1h", "from": "now+3h"}))
        assert status == 200 and out["minutes"] == 60
        stamp_in = dt.datetime.fromtimestamp(w["start"] - 2 * 60).isoformat()
        status, err = request(s.unix(), "POST", "/api/v1/claims", dict(claim, **{"for": "1h", "from": stamp_in}))
        assert status == 409 and "leave under 5m" in err["error"]
        status, err = request(
            s.unix(), "POST", "/api/v1/bookings", {"gb": 10, "for": "2h", "from": "now+30m", "note": "n", "plan": True}
        )
        assert status == 409 and "would run into maintenance 1" in err["error"] and "it has to end by" in err["error"]
        status, out = request(
            s.unix(), "POST", "/api/v1/bookings", {"gb": 10, "for": "20m", "from": "now+30m", "note": "n", "plan": True}
        )
        assert status == 200 and out["minutes"] == 20
        status, out = request(
            s.unix(), "POST", "/api/v1/bookings", {"gb": 10, "for": "2h", "from": "now+4h", "note": "n", "plan": True}
        )
        assert status == 200 and out["minutes"] == 120
        assert request(s.unix(), "DELETE", f"{MAINT}/1")[0] == 200
        status, out = request(s.unix(), "POST", "/api/v1/claims", dict(claim, **{"for": "3h"}))
        assert status == 200 and out["minutes"] == 180

        status, out = request(s.unix(), "POST", MAINT, {"from": "now", "for": "1h", "reason": "emergency fix"})
        assert status == 201
        until = gd.format_time(out["window"]["end"])
        status, err = request(s.unix(), "POST", "/api/v1/claims", dict(claim, **{"for": "1h"}))
        assert status == 409 and err["error"] == f"{s.app.host} is down for maintenance until {until}: emergency fix"
        status, err = request(
            s.unix(), "POST", "/api/v1/bookings", {"gb": 10, "for": "1h", "from": "now+10m", "note": "n", "plan": True}
        )
        assert status == 409 and "would run into maintenance 2" in err["error"]
        status, out = request(s.unix(), "POST", "/api/v1/claims", dict(claim, **{"for": "1h", "from": "now+2h"}))
        assert status == 200 and out["minutes"] == 60

    with_server(check, admin_users=[ME])


def test_approval_and_extension_run_into_a_window_only_through_the_helper():
    windows = [win(1, NOW + 5 * H, NOW + 7 * H, "psu")]
    for start, end in ((NOW + 4 * H, NOW + 6 * H), (NOW + 6 * H, NOW + 9 * H), (NOW + 4 * H, float("inf"))):
        assert api_error(gd.booking_clash, windows, start, end, NOW, "booking 125")[0] == 409
    for start, end in ((NOW, NOW + 5 * H - gd.MAINT_MARGIN_S), (NOW + 7 * H, float("inf"))):
        gd.booking_clash(windows, start, end, NOW, "booking 125")


def test_windows_file_is_rewritten_only_when_it_changes():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "maintenance"
        app = gd.App(dict(gd.load_config(None), tailscale=False, maintenance=str(path), maintenance_store=""))
        start = int(NOW) + H
        store = {"next_id": 3, "windows": [win(1, start, start + H, "psu")]}
        app.publish_maintenance(store, NOW)
        assert path.read_text() == f"1 {start} {start + H} psu\n"
        os.utime(path, (1000, 1000))
        app.publish_maintenance(store, NOW)
        assert path.stat().st_mtime == 1000
        store["windows"].append(win(2, start + 2 * H, start + 3 * H, "disk"))
        app.publish_maintenance(store, NOW)
        assert path.stat().st_mtime != 1000 and len(path.read_text().splitlines()) == 2


def test_inbox_entry_takes_the_maintenance_shapes():
    with tempfile.TemporaryDirectory() as tmp:
        box = Path(tmp)
        maint = {
            "user": ME,
            "action": "maint",
            "from": "14:00",
            "for": "2h",
            "reason": "psu",
            "cancel_overlapping": False,
        }
        entries = {
            "maint": maint,
            "cancel": {"user": ME, "action": "maint_cancel", "id": 3, "reason": ""},
            "end": {"user": ME, "action": "maint_end", "id": 3, "reason": ""},
            "no_flag": {k: v for k, v in maint.items() if k != "cancel_overlapping"},
            "text_flag": dict(maint, cancel_overlapping="yes"),
            "no_from": {k: v for k, v in maint.items() if k != "from"},
            "number_for": dict(maint, **{"for": 2}),
            "text_id": {"user": ME, "action": "maint_end", "id": "3", "reason": ""},
            "no_reason": {"user": ME, "action": "maint_cancel", "id": 3},
            "no_user": dict(maint, user=1),
            "verb": dict(maint, action="maintenance"),
        }
        for name, entry in entries.items():
            (box / f"{name}.json").write_text(json.dumps(entry))
        fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for name in ("maint", "cancel", "end"):
                assert gd.read_inbox_entry(fd, f"{name}.json", os.getuid()) == entries[name]
            for name in ("no_flag", "text_flag", "no_from", "number_for", "text_id", "no_reason", "no_user", "verb"):
                assert "maintenance command" in raises(gd.read_inbox_entry, fd, f"{name}.json", os.getuid()), name
        finally:
            os.close(fd)


def test_inbox_maintenance_commands_run_as_an_admin_and_answer_in_chat():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        none = "dibs-test-no-such-group"
        app = inbox_app(tmp, admin_users=[ME], groups={"users": [none], "mesh": [none], "admins": [none]})
        inbox = str(tmp / "inbox")
        for entry in (
            {
                "user": ME,
                "action": "maint",
                "from": "now+2h",
                "for": "3h",
                "reason": "psu swap",
                "cancel_overlapping": False,
            },
            {
                "user": ME,
                "action": "maint",
                "from": "now+3h",
                "for": "1h",
                "reason": "overlaps",
                "cancel_overlapping": True,
            },
            {"user": ME, "action": "maint", "from": "now+9h", "for": "1h", "reason": "", "cancel_overlapping": False},
            {"user": ME, "action": "maint_end", "id": 1, "reason": ""},
            {"user": ME, "action": "maint_cancel", "id": 1, "reason": ""},
            {"user": ME, "action": "maint_cancel", "id": 1, "reason": ""},
            {"user": ME, "action": "maint_end", "id": 8, "reason": ""},
            {"user": "dibs-test-nobody", "action": "maint_cancel", "id": 1, "reason": ""},
        ):
            chat.write_entry(inbox, entry)
        app.take_commands()
        got = replies(tmp)
        assert got[0].startswith(f"maintenance 1 scheduled by {ME}: from ") and got[0].endswith("(3h), psu swap")
        assert got[1].startswith("maintenance not scheduled: maintenance from ") and "overlaps maintenance 1" in got[1]
        assert got[2] == 'maintenance not scheduled: "reason" is required, every user is mailed it'
        assert got[3] == "maintenance 1 not ended: maintenance 1 is scheduled, not active, reload and review it again"
        assert got[4].startswith(f"maintenance 1 cancelled by {ME}: from ")
        assert got[5].startswith("maintenance 1 not cancelled: maintenance 1 is cancelled, only scheduled or active")
        assert got[6] == "maintenance 8 not ended: no maintenance window 8, GET /api/v1/maintenance lists them"
        assert got[7] == f"dibs-test-nobody has no account on {app.host}, maintenance left as it was"
        assert len(got) == 8 and os.listdir(inbox) == []
        assert app.maintenance_docs(time.time()) == []
        assert (tmp / "maintenance").read_text() == ""
        (tmp / "plain").mkdir()
        plain_app = inbox_app(tmp / "plain")
        chat.write_entry(str(tmp / "plain" / "inbox"), {"user": ME, "action": "maint_end", "id": 1, "reason": ""})
        plain_app.take_commands()
        assert replies(tmp / "plain") == [f"{ME} is no GPU admin on {plain_app.host}, maintenance left as it was"]


def test_tick_republishes_the_windows_file():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        app = inbox_app(
            tmp,
            state=str(tmp / "state.json"),
            guarantees="",
            claim_caps="",
            push=[],
            announced=str(tmp / "announced.json"),
        )
        now = time.time()
        store = {
            "next_id": 4,
            "windows": [
                win(1, int(now) - 7200, int(now) - 3600),
                win(2, int(now) + 600, int(now) + 1200),
                win(3, int(now) + 2400, int(now) + 3000, cancelled=True),
            ],
        }
        gd.write_json(str(tmp / "maintenance.json"), store)
        (tmp / "maintenance").write_text("1 1 2 stale\n")
        app.tick(now)
        assert (tmp / "maintenance").read_text() == f"2 {int(now) + 600} {int(now) + 1200} kernel update\n"
        assert oct(os.stat(tmp / "maintenance").st_mode & 0o777) == "0o644"
        app.cfg["maintenance"] = ""
        (tmp / "maintenance").write_text("untouched")
        app.tick(now)
        assert (tmp / "maintenance").read_text() == "untouched"


def submitter(tmp, sudo, timeout):
    """An App whose sudo is the given shell script, and the environment it runs in."""
    (tmp / "sudo").write_text("#!/bin/sh\n" + sudo)
    (tmp / "sudo").chmod(0o755)
    cfg = gd.load_config(None)
    cfg.update(outbox=str(tmp), outbox_tmp=str(tmp), db=None, proxy_users=[])
    return gd.App(cfg), submit_env(tmp, timeout)


@contextlib.contextmanager
def submit_env(directory, timeout):
    path, limit = os.environ["PATH"], gd.SUBMIT_TIMEOUT_S
    os.environ["PATH"], gd.SUBMIT_TIMEOUT_S = f"{directory}:{path}", timeout
    try:
        yield
    finally:
        os.environ["PATH"], gd.SUBMIT_TIMEOUT_S = path, limit


def test_a_user_who_stops_their_own_sbatch_holds_up_nobody_else():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        app, env = submitter(tmp, f'echo $$ >> {tmp}/pids\n[ "$3" = amy ] && exec sleep 60\necho "77;lab"\n', 1)
        with env:
            errors = []

            def stuck():
                try:
                    app.submit_as("amy", ["/usr/bin/sbatch"])
                except gd.ApiError as e:
                    errors.append(e.status)

            t = threading.Thread(target=stuck)
            t.start()
            deadline = time.time() + 5
            while not (tmp / "pids").exists() and time.time() < deadline:
                time.sleep(0.01)
            assert app.lock.acquire(timeout=0.2)
            app.lock.release()
            assert app.submit_as("zoe", ["/usr/bin/sbatch"]) == 77
            t.join(5)
            assert errors == [504] and not t.is_alive()
            try:
                app.submit_as("amy", ["/usr/bin/sbatch"])
                raise AssertionError("a second submission started beside the stuck one")
            except gd.ApiError as e:
                assert e.status == 409
            os.kill(int((tmp / "pids").read_text().split()[0]), signal.SIGKILL)
            app.submitting["amy"].wait(5)


def test_a_refused_sbatch_passes_its_reason_on():
    with tempfile.TemporaryDirectory() as tmp:
        app, env = submitter(Path(tmp), "echo 'Invalid account' >&2\nexit 1\n", 5)
        with env:
            try:
                app.submit_as("amy", ["/usr/bin/sbatch"])
                raise AssertionError("not refused")
            except gd.ApiError as e:
                assert e.status == 409 and "Invalid account" in str(e)


def test_odd_input_is_the_callers_error():
    def check(s):
        for query in ("from=nan", "from=1e30", "to=-1"):
            assert request(s.unix(), "GET", f"/api/v1/bookings?{query}")[0] == 400, query
        for extra in ({"command": ["a\0b"]}, {"cwd": "/tmp/a\0b"}):
            body = {"gb": 1, "for": "1h", "plan": True, **extra}
            assert request(s.unix(), "POST", "/api/v1/claims", body)[0] == 400, extra
        conn = s.unix()
        conn.request("POST", "/api/v1/claims", b"[" * 60000, {"Content-Type": "application/json"})
        assert conn.getresponse().status == 400

    with_server(check)


def test_outbox_clears_a_directory_with_files_in_it():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "keep").mkdir()
        (tmp / "keep" / "file").write_text("x")
        (tmp / "box" / "sub" / "deep").mkdir(parents=True)
        (tmp / "box" / "sub" / "link").symlink_to(tmp / "keep")
        fd = os.open(tmp / "box", os.O_RDONLY)
        try:
            outbox.remove(fd, "sub")
        finally:
            os.close(fd)
        assert not list((tmp / "box").iterdir()) and (tmp / "keep" / "file").exists()


def test_groups_without_every_key_stop_the_start():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "dashboard.json"
        for groups in ({"users": ["lab"]}, {"users": ["lab"], "mesh": [], "admins": "staff"}, ["lab"]):
            path.write_text(json.dumps({"groups": groups}))
            try:
                gd.load_config(str(path))
                raise AssertionError(f"started with {groups}")
            except SystemExit as e:
                assert "admins, mesh, users" in str(e), groups
        path.write_text(json.dumps({"groups": {"users": ["lab"], "mesh": [], "admins": ["staff"]}}))
        assert gd.load_config(str(path))["groups"]["admins"] == ["staff"]


def number(n):
    return {"set": True, "infinite": False, "number": int(n)}


def queue_job(job_id, comment, user=ME, state="RUNNING", began=0, cpus=1, mem=100, hold=False, node="box1", **extra):
    """One job of squeue --json in commons that started or became eligible began seconds ago."""
    at = number(time.time() - began)
    return {
        "job_id": job_id,
        "user_name": user,
        "partition": "commons",
        "comment": comment,
        "tres_per_node": "",
        "job_state": [state],
        "state_reason": "JobHeldUser" if hold else "None",
        "hold": hold,
        "eligible_time": {"set": False} if hold else at,
        "start_time": at if state == "RUNNING" else {"set": False},
        "end_time": number(time.time() + H),
        "submit_time": at,
        "time_limit": number(60),
        "cpus": number(cpus),
        "memory_per_node": number(mem),
        "nodes": node if state == "RUNNING" else "",
        "excluded_nodes": "box1-claims" if comment.startswith("cpu:") else "",
        **extra,
    }


@contextlib.contextmanager
def slurm_box(*jobs, unused=None, **overrides):
    """A dashboard over a made-up Slurm: squeue shows jobs, scancel and scontrol only write down their arguments."""
    path = os.environ["PATH"]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "bin").mkdir()
        for name, script in {
            "squeue": f"exec cat {tmp}/queue.json",
            "scancel": f'echo "scancel $*" >> {tmp}/calls',
            "scontrol": f'echo "scontrol $*" >> {tmp}/calls',
        }.items():
            (tmp / "bin" / name).write_text(f"#!/bin/sh\n{script}\n")
            (tmp / "bin" / name).chmod(0o755)
        cg = tmp / "cg/system.slice/box1_slurmstepd.scope/job_8"
        cg.mkdir(parents=True)
        (cg / "cpuset.cpus.effective").write_text("2-5,18-21\n")
        ram = {"ts": time.time(), "cores": [{"job": 8, "idle_since": unused}]}
        (tmp / "ram.json").write_text(json.dumps(ram))
        os.environ["PATH"] = f"{tmp}/bin:{path}"
        settings = {
            "slurm": True,
            "ram_state": str(tmp / "ram.json"),
            "cgroup_root": str(tmp / "cg"),
            "active_users": str(tmp / "active"),
            "claim_caps": "",
            "guarantees": "",
        }
        server = Server(tmp, **{**settings, **overrides})
        server.tmp = tmp
        server.queue = lambda *now: (tmp / "queue.json").write_text(json.dumps({"jobs": now}))
        server.queue(*jobs)

        def calls():
            log = tmp / "calls"
            text = log.read_text() if log.exists() else ""
            log.unlink(missing_ok=True)
            return text.splitlines()

        server.calls = calls
        server.mails = lambda: [json.loads(p.read_text())["text"] for p in sorted((tmp / "outbox").iterdir())]
        try:
            yield server
        finally:
            server.close()
            os.environ["PATH"] = path


CARD = queue_job(7, "gpu:16@0", node="box1-claims", began=100)
CORES = queue_job(8, "cpu:8 mem:20 of:7", cpus=8, mem=20480, began=100)


def test_cores_belong_to_their_claim():
    with slurm_box(CARD, CORES, queue_job(9, "cpu:4", user="bob", cpus=4, began=100)) as s:
        status, answer = request(s.unix(), "GET", "/api/v1/bookings")
        items = {i["id"]: i for i in answer["items"]}
        assert status == 200 and sorted(items) == [7, 9]
        cores = items[7]["cores"]
        assert (cores["job"], cores["cpus"], cores["cpu_list"], cores["mem_gb"]) == (8, 8, "2-5,18-21", 20)
        assert (items[9]["request_gb"], items[9]["card"], items[9]["state"]) == (0, None, "active")
        assert items[9]["cores"]["cpu_list"] is None
        state = request(s.unix(), "GET", "/api/v1/state")[1]
        assert [(c["id"], c["user"], c["card"]) for c in state["cores"]] == [(7, ME, True), (9, "bob", False)]


@contextlib.contextmanager
def long_cores_cache():
    """A dashboard that reads the claimed cores again only when it knows of a change."""
    fresh, gd.CORES_FRESH_S = gd.CORES_FRESH_S, H
    try:
        yield
    finally:
        gd.CORES_FRESH_S = fresh


def claimed_cores(s):
    return [(c["id"], c["cpus"]) for c in request(s.unix(), "GET", "/api/v1/state")[1]["cores"]]


def test_the_state_has_the_cores_of_a_claim_registered_just_now():
    alone = queue_job(8, "cpu:8", cpus=8, began=10)
    with long_cores_cache(), slurm_box() as s:
        assert claimed_cores(s) == []
        s.queue(alone)
        assert request(s.unix(), "POST", "/api/v1/registrations", {"id": 8, "kind": "claim"})[0] == 201
        assert claimed_cores(s) == [(8, 8)]


def test_the_state_follows_a_change_and_a_cancel():
    with long_cores_cache(), slurm_box(CARD, CORES) as s:
        [before] = request(s.unix(), "GET", "/api/v1/state")[1]["cores"]
        assert request(s.unix(), "POST", "/api/v1/claims/7", {"for": "2h"})[0] == 200
        s.queue(CARD, dict(CORES, end_time=number(before["end"] + H)))
        [after] = request(s.unix(), "GET", "/api/v1/state")[1]["cores"]
        assert after["end"] == before["end"] + H
        assert request(s.unix(), "DELETE", "/api/v1/claims/7")[0] == 200
        s.queue()
        assert claimed_cores(s) == []


def test_a_read_under_way_while_a_claim_registers_is_not_kept():
    with long_cores_cache(), slurm_box() as s:
        squeue = s.tmp / "bin/squeue"
        slow = s.tmp / "bin/slow"
        slow.write_text(
            f"#!/bin/sh\ncat {s.tmp}/queue.json > {s.tmp}/old\ntouch {s.tmp}/reading\n"
            f"while [ ! -e {s.tmp}/go ]; do sleep 0.05; done\ncat {s.tmp}/old\n"
        )
        slow.chmod(0o755)
        quick = s.tmp / "bin/quick"
        shutil.copy(squeue, quick)
        slow.rename(squeue)
        reader = threading.Thread(target=s.app.cores, args=(time.time(),))
        reader.start()
        until = time.monotonic() + 60
        while not (s.tmp / "reading").exists() and time.monotonic() < until:
            time.sleep(0.05)
        quick.rename(squeue)
        s.queue(queue_job(8, "cpu:8", cpus=8, began=10))
        try:
            assert request(s.unix(), "POST", "/api/v1/registrations", {"id": 8, "kind": "claim"})[0] == 201
        finally:
            (s.tmp / "go").touch()
            reader.join()
        assert claimed_cores(s) == [(8, 8)]


def test_a_claim_ends_and_changes_as_a_whole():
    with slurm_box(CARD, CORES) as s:
        assert request(s.unix(), "POST", "/api/v1/claims/7", {"for": "2h"})[0] == 200
        assert s.calls() == ["scontrol update JobId=7 TimeLimit=120", "scontrol update JobId=8 TimeLimit=120"]
        assert request(s.unix(), "DELETE", "/api/v1/claims/7")[0] == 200
        assert s.calls() == ["scancel 7 8"]
    with slurm_box(queue_job(8, "cpu:8", cpus=8)) as s:
        status, err = request(s.unix(), "POST", "/api/v1/claims/8", {"gb": 4})
        assert status == 409 and "holds no card memory" in err["error"]


def test_cores_end_with_their_card_part():
    with slurm_box(CORES, queue_job(9, "cpu:4", began=900), queue_job(7, "gpu:4@0", user="bob")) as s:
        s.app.tick(time.time())
        assert s.calls() == ["scancel 8"]


def test_the_card_part_starts_once_the_cores_have():
    card = queue_job(7, "gpu:16@0", state="PENDING", hold=True)
    waiting = queue_job(8, "cpu:8 mem:20 of:7", state="PENDING", cpus=8)
    with slurm_box(card, waiting) as s:
        s.app.tick(time.time())
        assert s.calls() == []
        s.queue(card, CORES)
        s.app.tick(time.time())
        assert s.calls() == ["scontrol release 7"]


def test_a_claim_that_does_not_start_as_a_whole_goes_as_a_whole():
    card = queue_job(7, "gpu:16@0", state="PENDING", hold=True)
    waiting = queue_job(8, "cpu:8 mem:20 of:7", state="PENDING", cpus=8, mem=20480, began=301)
    bob = queue_job(5, "", user="bob", cpus=30, mem=40960)
    elsewhere = queue_job(6, "gpu:4@0", user="zoe", node="box1-claims")
    with slurm_box(card, waiting, bob, elsewhere) as s:
        s.app.tick(time.time())
        assert s.calls() == ["scancel 7 8"]
        [mail] = s.mails()
        assert "cancelled as a whole" in mail and "and 20 GB RAM were not free" in mail
        assert "they are with bob 30 CPUs and 40 GB RAM (job 5)." in mail
    pending = queue_job(7, "gpu:16@0", state="PENDING", state_reason="ReqNodeNotAvail")
    with slurm_box(pending, queue_job(8, "cpu:8 of:7", cpus=8, began=301)) as s:
        s.app.tick(time.time())
        assert s.calls() == ["scancel 7 8"] and "card part did not start" in s.mails()[0]


def test_a_card_part_without_its_cores_does_not_wait_for_ever():
    lone = {"state": "PENDING", "hold": True, "name": gd.CARD_PART}
    with slurm_box(
        queue_job(7, "gpu:16@0", began=301, **lone),
        queue_job(9, "gpu:16@0", began=200, **lone),
        queue_job(10, "gpu:16@0", began=301, **dict(lone, name="gpu-claim")),
    ) as s:
        s.app.tick(time.time())
        assert s.calls() == ["scancel 7"] and len(s.mails()) == 1


def test_a_forged_comment_reaches_nobody_else():
    old = {"user": "bob", "state": "PENDING", "began": 900}
    alice = [
        queue_job(555, "", user="alice", state="PENDING"),
        queue_job(556, "gpu:16@0", user="alice", state="PENDING", hold=True),
        queue_job(557, "gpu:16@0", user="alice", node="box1-claims"),
    ]
    forged = [queue_job(900 + i, f"cpu:2 of:{i}", **old) for i in (555, 556, 557)]
    with slurm_box(*alice, *forged, queue_job(8, "cpu:8 of:557", user="bob", cpus=8)) as s:
        assert s.app.cores(time.time()) == []
        assert [i["cores"] for i in s.app.items() if i["user"] == "alice"] == [None, None]
        s.app.tick(time.time())
        assert sorted(s.calls()) == ["scancel 1455", "scancel 1456", "scancel 1457", "scancel 8"]


def test_only_the_first_job_holds_the_cores_of_a_claim():
    with slurm_box(CARD, CORES, queue_job(9, "cpu:4 of:7", cpus=4), queue_job(10, "cpu:4 of:8", cpus=4)) as s:
        assert [(c["id"], c["job"]) for c in s.app.cores(time.time())] == [(7, 8)]
        s.app.tick(time.time())
        assert sorted(s.calls()) == ["scancel 10", "scancel 9"]


def test_a_card_part_released_late_gets_its_full_wait():
    card = queue_job(7, "gpu:16@0", state="PENDING", hold=True)
    with slurm_box(card, queue_job(8, "cpu:8 of:7", cpus=8, began=900)) as s:
        now = time.time()
        s.app.tick(now)
        s.queue(dict(card, hold=False), queue_job(8, "cpu:8 of:7", cpus=8, began=900))
        s.app.tick(now + 290)
        assert s.calls() == ["scontrol release 7"]
        s.app.tick(now + 400)
        assert s.calls() == ["scancel 7 8"]


def test_a_suspended_card_part_keeps_its_cores():
    with slurm_box(queue_job(7, "gpu:16@0", state="SUSPENDED"), CORES) as s:
        s.app.tick(time.time())
        assert s.calls() == []


def test_a_window_cuts_and_cancels_both_jobs_of_a_claim():
    with slurm_box(CARD, CORES) as s:
        ident = {"user": ME, "admin": True}
        now = time.time()
        w = {"id": 1, "start": now + 1800, "end": now + 5400, "reason": "driver"}
        [cut] = gd.classify_conflicts(s.app.items(), w["start"], w["end"], now)
        gd.resolve_conflict(s.app, ident, w, cut)
        calls = s.calls()
        assert [c.split("TimeLimit")[0] for c in calls] == [f"scontrol update JobId={j} " for j in (7, 8)]
        [gone] = gd.classify_conflicts(s.app.items(), now, now + H, now)
        gd.resolve_conflict(s.app, ident, dict(w, start=now), gone)
        assert s.calls() == ["scancel 7 8"]
        assert "16 GB, 8 CPUs" in s.mails()[1]


def test_unused_cores_go_back_after_a_mail():
    now = time.time()
    with slurm_box(CARD, CORES, unused=now - 26 * 60) as s:
        s.app.tick(now)
        s.app.tick(now + 10)
        assert s.calls() == []
        [mail] = s.mails()
        assert "holds 8 CPUs" in mail and "taskset -c 2-5,18-21 CMD" in mail
    with slurm_box(CARD, CORES, unused=now - 90 * 60) as s:
        s.app.tick(now)
        assert s.calls() == [] and len(s.mails()) == 1
        later = now + 301
        (s.tmp / "ram.json").write_text(json.dumps({"ts": later, "cores": [{"job": 8, "idle_since": now - 5400}]}))
        s.app.tick(later)
        assert s.calls() == ["scancel 8"]
        assert "The card memory of the claim stays yours." in s.mails()[1]


def test_cores_stay_when_nobody_knows_their_use():
    now = time.time()
    for doc in (
        None,
        {"ts": now - 31, "cores": [{"job": 8, "idle_since": now - 9000}]},
        {"ts": now},
        {"ts": now, "cores": [{"job": 8}]},
        {"ts": now, "cores": [{"job": 8, "idle_since": None}]},
        {"ts": now, "cores": [{"job": 99, "idle_since": now - 9000}]},
    ):
        with slurm_box(CARD, CORES, cores_warn_min=0) as s:
            (s.tmp / "ram.json").write_text(json.dumps(doc))
            for _ in range(3):
                s.app.tick(now)
            assert (s.calls(), s.mails()) == ([], []), doc


def test_active_users_are_those_who_used_the_cpus():
    with slurm_box() as s:
        for elapsed, used in ((0, {1001: 5, 1002: 50, 999: 0}), (60, {1001: 5.5, 1002: 80, 999: 60, 1003: 30})):
            for uid, seconds in used.items():
                d = s.tmp / f"cg/user.slice/user-{uid}.slice"
                d.mkdir(parents=True, exist_ok=True)
                (d / "cpu.stat").write_text(f"usage_usec {int(seconds * 1e6)}\n")
            s.app.publish_active_users(NOW + elapsed)
            assert (s.tmp / "active").exists() == bool(elapsed)
        assert (s.tmp / "active").read_text() == f"{int(NOW + 60)}\n1002\n1003\n"


def test_plan_of_a_claim_with_cores():
    with slurm_box() as s:
        ask = {"gb": 0, "for": "1h", "plan": True}
        status, plan = request(s.unix(), "POST", "/api/v1/claims", dict(ask, cpus=1, mem_gb=4))
        assert status == 200 and plan["cpus"] == gd.CORE_THREADS and (plan["gb"], plan["mem_gb"]) == (0, 4)
        assert request(s.unix(), "POST", "/api/v1/claims", ask)[0] == 400
        assert request(s.unix(), "POST", "/api/v1/claims", dict(ask, cpus=2, command=["x"]))[0] == 400
    assert [gd.whole_cores(n, 2) for n in (None, 1, 2, 3, 8)] == [2, 2, 2, 4, 8]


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
