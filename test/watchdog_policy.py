"""Policy, metrics and parsing tests for sbin/dibs-watchdog."""

import importlib.machinery
import importlib.util
import inspect
import json
import os
import pwd
import random
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import types
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "sbin" / "dibs-watchdog"
LOADER = importlib.machinery.SourceFileLoader("gpu_watchdog", str(PATH))
gw = importlib.util.module_from_spec(importlib.util.spec_from_loader("gpu_watchdog", LOADER))
LOADER.exec_module(gw)

G = 1024
TOTAL = 97887
CFG = gw.Config(
    pool_mib=88 * G,
    shard_mib=G,
    active_window_s=600,
    claim_wait_s=300,
    booking_warn_s=900,
    kill_grace_s=15,
    room_mib=2048,
    host="testhost",
)
T0 = 1759650000.0
UIDS = {"a": 1001, "b": 1002, "c": 1003, "d": 1004, "u": 1005, "x": 1006, "y": 1007, "z": 1008}


def proc(pid, gib, owner, where="outside", job=None, sm=0, kind="C", start=None):
    return gw.Proc(
        pid,
        int(gib * G),
        sm,
        owner,
        job,
        where,
        "python",
        kind,
        pid * 10 if start is None else start,
        UIDS.get(owner, 0),
    )


class Box:
    """Carries the policy state from poll to poll through JSON like persist.json."""

    def __init__(self):
        self.mem = gw.new_mem()
        self.presence = {}
        self.slash = {}

    def poll(
        self,
        now,
        procs,
        claims=(),
        bookings=(),
        upcoming=(),
        stale=False,
        card=None,
        sent=True,
        protected=frozenset(),
        limits=None,
    ):
        card = card or (TOTAL, sum(p.mib for p in procs), True)
        d = gw.decide(
            card,
            list(procs),
            list(claims),
            list(bookings),
            list(upcoming),
            self.presence,
            self.mem,
            CFG,
            now,
            stale,
            self.slash,
            protected,
            limits,
        )
        if sent:
            gw.mark_signaled(d.mem, set(d.term), set(d.kill), now, CFG)
        self.mem, self.presence, self.slash = json.loads(json.dumps([d.mem, d.presence, d.slash]))
        assert gw.valid_mem(self.mem) and gw.valid_slash(self.slash)
        json.dumps(d.state_json)
        return d


def newcomer_box():
    """a holds 80 GiB alone, then b grows to 14 GiB and creates pressure at T0 + 20."""
    box = Box()
    a = [proc(101, 50, "a"), proc(102, 30, "a")]
    box.poll(T0, a)
    box.poll(T0 + 10, a + [proc(201, 6, "b")])
    return box, a + [proc(201, 14, "b")]


def test_claims_60_60_20_share_pool_88_as_34_34_20():
    assert gw.fair_grants([(1, 60 * G), (2, 60 * G), (3, 20 * G)], 88 * G) == {1: 34 * G, 2: 34 * G, 3: 20 * G}
    claims = [gw.Claim(1, "a", 60 * G), gw.Claim(2, "b", 60 * G), gw.Claim(3, "c", 20 * G)]
    d = Box().poll(T0, [], claims)
    assert d.grants == {1: 34 * G, 2: 34 * G, 3: 20 * G}
    assert d.unreserved_mib == TOTAL - 88 * G
    assert [c["grant_mib"] for c in d.state_json["claims"]] == [34 * G, 34 * G, 20 * G]
    assert d.claim_states == {1: "active", 2: "active", 3: "active"}


def test_two_claims_of_one_user_share_that_users_fair_split():
    claims = [gw.Claim(1, "a", 60 * G), gw.Claim(2, "a", 60 * G), gw.Claim(3, "b", 60 * G)]
    assert gw.claim_grants(claims, 88 * G, {}) == {1: 22 * G, 2: 22 * G, 3: 44 * G}
    d = Box().poll(T0, [], claims)
    assert d.grants == {1: 22 * G, 2: 22 * G, 3: 44 * G}
    assert gw.claim_grants(
        [gw.Claim(1, "a", 10 * G), gw.Claim(2, "a", 70 * G), gw.Claim(3, "b", 20 * G)], 88 * G, {}
    ) == {1: 10 * G, 2: 58 * G, 3: 20 * G}


def test_claims_top_up_a_booking_only_to_the_level_the_others_reach():
    booking = [gw.Booking(9, "a", 20, T0 - 100)]
    claims = [gw.Claim(1, "a", 88 * G), gw.Claim(2, "b", 88 * G), gw.Claim(3, "c", 88 * G)]
    d = Box().poll(T0, [], claims, booking)
    totals = {"a": 20 * G + d.grants[1], "b": d.grants[2], "c": d.grants[3]}
    assert sum(totals.values()) == 88 * G and max(totals.values()) - min(totals.values()) <= 1
    d = Box().poll(T0, [], [gw.Claim(1, "a", 10 * G), gw.Claim(2, "a", 60 * G), gw.Claim(3, "b", 88 * G)], booking)
    assert d.grants == {1: 10 * G, 2: 14 * G, 3: 44 * G}


def test_booking_above_the_fair_share_stays_whole_and_its_owners_claims_get_nothing():
    booking = [gw.Booking(9, "a", 50, T0 - 100)]
    d = Box().poll(T0, [], [gw.Claim(1, "a", 10 * G), gw.Claim(2, "b", 30 * G), gw.Claim(3, "c", 30 * G)], booking)
    assert d.users["a"]["booked"] == 50 * G
    assert d.grants == {1: 0, 2: 19 * G, 3: 19 * G}


def test_claims_beside_a_booking_are_granted_in_full_while_the_pool_has_room():
    booking = [gw.Booking(9, "a", 20, T0 - 100)]
    claims = [gw.Claim(1, "a", 38 * G), gw.Claim(2, "b", 20 * G), gw.Claim(3, "c", 10 * G)]
    assert Box().poll(T0, [], claims, booking).grants == {1: 38 * G, 2: 20 * G, 3: 10 * G}


def test_users_without_a_booking_never_get_less_than_in_a_split_of_the_rest():
    rng = random.Random(7)
    for _ in range(2000):
        booked = {u: rng.randrange(0, 30 * G) for u in "ab"}
        requests = [(u, rng.randrange(1, 88 * G)) for u in "abcd"]
        cap = 88 * G - sum(booked.values())
        rest, level = gw.fair_grants(requests, cap), gw.fair_grants(requests, cap, booked)
        assert sum(level.values()) == sum(rest.values()) == min(cap, sum(r for _, r in requests))
        assert all(level[u] >= rest[u] - 1 for u in "cd")
        assert all(0 <= level[u] <= r for u, r in requests)


def test_unreserved_split_counts_bookings_but_not_claims():
    booking = [gw.Booking(9, "a", 20, T0 - 1000)]
    claims = [gw.Claim(1, "b", 10 * G)]
    procs = [
        proc(101, 20, "a", "booking", 9),
        proc(102, 30, "a"),
        proc(201, 10, "b", "claim", 1),
        proc(202, 15, "b"),
        proc(301, 20, "c"),
    ]
    box = Box()
    box.poll(T0 - 1000, [], claims, booking)
    d = box.poll(T0, procs, claims, booking)
    assert d.pressure and d.unreserved_mib == TOTAL - 30 * G
    level = (TOTAL - 10 * G) // 3
    assert [d.users[u]["fair"] for u in "abc"] == [level - 20 * G, level, level]
    assert [d.users[u]["allowance"] for u in "abc"] == [level, level + 10 * G, level]
    assert d.fair_mib == level and d.state_json["users"]["a"]["fair_share_mib"] == level - 20 * G
    assert set(d.victims) == {"a"} and d.term == [102]
    assert f"your fair share of that is {gw.gb(level - 20 * G)} GB" in d.notices[0]["msg"]


def test_grants_shrink_by_running_bookings_and_split_remainder():
    grants = gw.fair_grants([(1, 60 * G), (2, 60 * G), (3, 60 * G)], 88 * G - 40 * G + 2)
    assert sorted(grants.values()) == [16 * G, 16 * G + 1, 16 * G + 1]
    assert gw.fair_grants([(1, 10 * G)], -5) == {1: 0}


def test_unreserved_user_alone_at_80_gib_keeps_everything():
    d = Box().poll(T0, [proc(101, 50, "a"), proc(102, 30, "a")])
    assert not d.pressure
    assert d.fair_mib == TOTAL
    assert d.term == [] and d.kill == [] and d.victims == {} and d.notices == []
    assert d.state_json["users"]["a"]["unreserved_mib"] == 80 * G
    assert d.state_json["users"]["a"]["allowance_mib"] == TOTAL


def test_newcomer_pressure_terms_largest_process_now_and_kills_after_grace():
    box, procs = newcomer_box()
    d = box.poll(T0 + 20, procs)
    assert d.pressure
    assert d.fair_mib == TOTAL // 2
    assert d.victims == {"a": {"deadline": T0 + 20, "reason": "fair share"}}
    assert d.term == [101]
    assert [(n["user"], n["mail"]) for n in d.notices] == [("a", True)]
    assert "Stopping now: pid 101 python (50.0 GB)" in d.notices[0]["msg"]
    assert d.state_json["users"]["b"]["victim"] is None
    assert d.state_json["pending_kills"] == [
        {"user": "a", "pid": 101, "mib": 50 * G, "term_at": T0 + 20, "kill_at": T0 + 35, "reason": "fair share"}
    ]
    d = box.poll(T0 + 21, procs)
    assert d.term == [] and d.kill == [] and d.notices == []
    assert box.poll(T0 + 34, procs).kill == []
    d = box.poll(T0 + 35, procs)
    assert d.kill == [101] and d.term == []
    assert box.poll(T0 + 36, procs).kill == []
    d = box.poll(T0 + 37, procs[1:])
    assert d.victims == {} and d.mem["pending"] == [] and not d.pressure


def test_newcomer_pressure_skips_sigkill_when_process_exits_in_grace():
    box, procs = newcomer_box()
    assert box.poll(T0 + 20, procs).term == [101]
    d = box.poll(T0 + 30, procs[1:])
    assert d.kill == [] and d.victims == {}
    d = box.poll(T0 + 35, procs[1:])
    assert d.kill == [] and d.term == []


def test_claim_that_does_not_fit_waits_for_victims_then_turns_active():
    box = Box()
    a = [proc(101, 50, "a"), proc(102, 30, "a")]
    box.poll(T0 - 60, a)
    claim = gw.Claim(123, "c", 40 * G, T0 + 3600)
    d = box.poll(T0, a, [claim])
    assert d.grants == {123: 40 * G}
    assert d.unreserved_mib == TOTAL - 40 * G
    assert d.victims == {"a": {"deadline": T0 + 300, "reason": "claim 123"}}
    assert d.term == []
    assert [(n["user"], n["mail"]) for n in d.notices] == [("a", True)]
    assert "Free 50.0 GB by" in d.notices[0]["msg"]
    assert d.claim_states == {123: "waiting"}
    assert d.state_json["claims"][0]["state"] == "waiting"
    assert d.state_json["claims"][0]["first_seen"] == T0
    assert d.state_json["claims"][0]["active_at"] == T0 + 315
    d = box.poll(T0 + 299, a, [claim])
    assert d.term == [] and d.notices == [] and d.claim_states == {123: "waiting"}
    d = box.poll(T0 + 300, a, [claim])
    assert d.term == [101]
    assert [(n["user"], n["mail"]) for n in d.notices] == [("a", False)]
    assert d.claim_states == {123: "waiting"}
    d = box.poll(T0 + 314, a, [claim])
    assert d.kill == [] and d.claim_states == {123: "waiting"}
    d = box.poll(T0 + 315, a, [claim])
    assert d.kill == [101]
    assert d.claim_states == {123: "active"}
    assert d.state_json["claims"][0]["active_at"] == T0 + 315
    d = box.poll(T0 + 316, a[1:], [claim])
    assert d.victims == {} and d.claim_states == {123: "active"} and not d.pressure


def test_claim_turns_active_as_soon_as_its_victims_are_gone():
    box = Box()
    a = [proc(101, 50, "a"), proc(102, 30, "a")]
    claim = gw.Claim(123, "c", 40 * G)
    assert box.poll(T0, a, [claim]).claim_states == {123: "waiting"}
    d = box.poll(T0 + 120, a[1:], [claim])
    assert d.victims == {} and d.term == [] and d.claim_states == {123: "active"}
    assert d.state_json["claims"][0]["active_at"] == T0 + 120


def test_claim_that_fits_is_active_at_once():
    d = Box().poll(T0, [proc(101, 20, "a")], [gw.Claim(123, "c", 40 * G)])
    assert d.victims == {} and d.claim_states == {123: "active"}


def test_young_claim_sets_the_deadline_even_after_it_turned_active():
    box = Box()
    claim = gw.Claim(123, "c", 40 * G)
    assert box.poll(T0, [proc(101, 30, "a")], [claim]).claim_states == {123: "active"}
    d = box.poll(T0 + 100, [proc(101, 30, "a"), proc(102, 26, "a")], [claim])
    assert d.victims == {"a": {"deadline": T0 + 400, "reason": "claim 123"}}
    assert d.term == []
    assert d.claim_states == {123: "waiting"}


def test_grant_growth_of_an_active_claim_gives_squeezed_users_a_fresh_wait():
    box = Box()
    x, y = gw.Claim(1, "x", 60 * G), gw.Claim(2, "y", 60 * G)
    d = box.poll(T0 - 1000, [proc(301, 40, "y", "claim", 2), proc(401, 4, "a")], [x, y])
    assert d.grants == {1: 44 * G, 2: 44 * G} and not d.pressure
    d = box.poll(T0, [proc(301, 40, "y", "outside", 2), proc(401, 4, "a")], [x])
    assert d.grants == {1: 60 * G}
    assert d.victims == {"y": {"deadline": T0 + 300, "reason": "claim 1"}}
    assert d.term == []


def test_first_seen_is_first_sight_and_request_change_restarts_wait():
    box = Box()
    a = [proc(101, 50, "a"), proc(102, 30, "a")]
    d = box.poll(T0, a, [gw.Claim(123, "c", 40 * G, T0 + 3600)])
    assert d.state_json["claims"][0]["first_seen"] == T0
    bigger = gw.Claim(123, "c", 50 * G, T0 + 3600)
    d = box.poll(T0 + 200, a, [bigger])
    assert d.state_json["claims"][0]["first_seen"] == T0 + 200
    assert d.state_json["claims"][0]["active_at"] == T0 + 515
    assert list(d.mem["claims"]) == [f"123:{50 * G}"]
    assert box.poll(T0 + 300, a, [bigger]).term == [101]
    assert box.poll(T0 + 315, a, [bigger]).kill == [101]
    assert box.poll(T0 + 316, a, [bigger]).claim_states == {123: "waiting"}
    assert box.poll(T0 + 320, a[1:], [bigger]).claim_states == {123: "active"}


def test_booking_start_warns_once_ahead_then_kills_at_start_with_grace():
    box = Box()
    start = T0 + 3600
    a = [proc(101, 50, "a"), proc(102, 30, "a")]
    upcoming = [gw.Booking(124, "d", 40, start)]
    assert box.poll(start - 901, a, upcoming=upcoming).warnings == []
    d = box.poll(start - 900, a, upcoming=upcoming)
    assert [(w["user"], w["booking"], w["mail"]) for w in d.warnings] == [("a", 124, True)]
    assert "pid 101 python (50.0 GB)" in d.warnings[0]["msg"]
    assert d.term == [] and d.victims == {}
    assert d.state_json["warned_bookings"] == [124]
    assert d.state_json["bookings"][0]["state"] == "approved"
    assert box.poll(start - 899, a, upcoming=upcoming).warnings == []
    assert box.poll(start - 1, a, upcoming=upcoming).warnings == []
    running = [gw.Booking(124, "d", 40, start, start + 4 * 3600)]
    d = box.poll(start, a, bookings=running)
    assert d.victims == {"a": {"deadline": start, "reason": "booking 124"}}
    assert d.term == [101]
    assert d.booking_states == {124: "starting"}
    assert d.state_json["bookings"][0]["active"] is False
    assert box.poll(start + 14, a, bookings=running).kill == []
    d = box.poll(start + 15, a, bookings=running)
    assert d.kill == [101] and d.booking_states == {124: "active"}
    assert d.state_json["bookings"][0] == {
        "id": 124,
        "user": "d",
        "shards": 40,
        "state": "running",
        "start": start,
        "end": start + 4 * 3600,
        "active": True,
        "guarantee_mib": 40 * G,
        "protected": False,
        "slash_warned": False,
    }


def test_booking_warning_reaches_users_who_start_late_in_the_window():
    box = Box()
    start = T0 + 3600
    upcoming = [gw.Booking(124, "d", 40, start)]
    assert box.poll(start - 900, [proc(101, 40, "a")], upcoming=upcoming).warnings == []
    d = box.poll(start - 600, [proc(101, 40, "a"), proc(201, 30, "b")], upcoming=upcoming)
    assert [w["user"] for w in d.warnings] == ["a"]
    d = box.poll(start - 300, [proc(101, 40, "a"), proc(201, 45, "b")], upcoming=upcoming)
    assert [w["user"] for w in d.warnings] == ["b"]
    assert box.poll(start - 200, [proc(101, 40, "a"), proc(201, 45, "b")], upcoming=upcoming).warnings == []


def test_booking_owner_hears_15_min_before_the_end():
    box = Box()
    end = T0 + 3600
    running = [gw.Booking(124, "d", 40, T0 - 3600, end)]
    assert box.poll(end - 901, [], bookings=running).warnings == []
    d = box.poll(end - 900, [], bookings=running)
    assert [w["user"] for w in d.warnings] == ["d"]
    assert d.warnings[0]["msg"].startswith("Booking 124 ends at ")
    assert box.poll(end - 899, [], bookings=running).warnings == []


def test_presence_sticks_for_the_active_window_after_processes_vanish():
    box = Box()
    box.poll(T0, [proc(101, 40, "a"), proc(201, 10, "b")])
    d = box.poll(T0 + 60, [proc(101, 40, "a")])
    assert d.fair_mib == TOTAL // 2
    assert d.state_json["users"]["b"]["active"] is True
    assert d.state_json["users"]["b"]["last_seen"] == T0
    assert box.poll(T0 + 600, [proc(101, 40, "a")]).fair_mib == TOTAL // 2
    d = box.poll(T0 + 601, [proc(101, 40, "a")])
    assert d.fair_mib == TOTAL
    assert "b" not in d.state_json["users"]


def test_user_entirely_inside_own_booking_does_not_shrink_fair_share():
    bookings = [gw.Booking(124, "b", 20, T0 - 100)]
    procs = [proc(101, 40, "a"), proc(102, 30, "a"), proc(201, 20, "b", "booking", 124)]
    d = Box().poll(T0, procs, bookings=bookings)
    assert d.unreserved_mib == TOTAL - 20 * G
    assert d.fair_mib == TOTAL - 20 * G
    assert not d.pressure and d.term == [] and d.victims == {}
    assert d.state_json["users"]["a"]["active"] is True
    assert d.state_json["users"]["b"]["active"] is False
    assert d.state_json["users"]["b"]["booking_mib"] == 20 * G
    assert d.state_json["users"]["b"]["unreserved_mib"] == 0


def test_user_covered_by_own_claim_leaves_presence_at_once():
    box = Box()
    assert box.poll(T0, [proc(101, 40, "a"), proc(201, 5, "b")]).fair_mib == TOTAL // 2
    d = box.poll(T0 + 10, [proc(101, 40, "a"), proc(201, 5, "b", "claim", 7)], [gw.Claim(7, "b", 10 * G)])
    assert d.fair_mib == TOTAL - 10 * G
    assert d.state_json["users"]["b"]["active"] is False


def test_presence_from_a_small_unreserved_context_sticks_after_crash():
    box = Box()
    box.poll(T0, [proc(101, 40, "a"), proc(201, 0.5, "b")])
    d = box.poll(T0 + 30, [proc(101, 40, "a")])
    assert d.fair_mib == TOTAL // 2
    assert d.state_json["users"]["b"]["last_seen"] == T0


def test_kill_order_outside_compute_then_outside_graphics_then_claim_then_booking():
    rows = [
        proc(1, 1, "x"),
        proc(2, 30, "x", "claim", 400),
        proc(3, 40, "x", "booking", 300),
        proc(4, 5, "x"),
        proc(5, 20, "x", "claim", 400),
        proc(6, 50, "x", kind="G"),
    ]
    assert [p.pid for p in gw.kill_order(rows)] == [4, 1, 6, 2, 5, 3]


def test_victim_loses_outside_then_claim_processes_and_keeps_booking_process():
    claims = [gw.Claim(400, "x", 2 * G)]
    bookings = [gw.Booking(300, "x", 2, T0 - 1000), gw.Booking(310, "z", 50, T0 - 1000)]
    box = Box()
    box.poll(T0 - 1000, [], claims, bookings)
    procs = [
        proc(1, 4, "x"),
        proc(2, 3, "x"),
        proc(3, 10, "x", "claim", 400),
        proc(4, 25, "x", "booking", 300),
        proc(5, 15, "y"),
    ]
    d = box.poll(T0, procs, claims, bookings)
    assert d.unreserved_mib == TOTAL - 52 * G - 2 * G
    assert d.users["x"]["upart"] == 38 * G
    assert d.pressure and d.users["x"]["fair"] == d.users["y"]["fair"] - 2 * G
    assert d.term == [1, 3]
    assert set(d.victims) == {"x"}
    assert [k["pid"] for k in d.state_json["pending_kills"]] == [1, 3]


def test_plan_unplans_kills_made_unneeded_by_later_ones_and_skips_empty_processes():
    claims = [gw.Claim(100, "a", 2 * G)]
    bookings = [gw.Booking(310, "z", 60, T0 - 1000)]
    box = Box()
    box.poll(T0 - 1000, [], claims, bookings)
    procs = [proc(1, 2, "a"), proc(3, 0, "a"), proc(2, 30, "a", "claim", 100), proc(5, 10, "b")]
    d = box.poll(T0, procs, claims, bookings)
    assert d.pressure
    assert d.term == [2]
    assert [k["pid"] for k in d.state_json["pending_kills"]] == [2]


def test_system_and_unresolved_processes_count_as_system_and_are_never_killed():
    box = Box()
    procs = [
        proc(9, 12, None),
        proc(10, 8, None, "claim", 77),
        proc(101, 60, "a"),
        proc(102, 9, "a"),
        proc(201, 6, "b"),
    ]
    d = box.poll(T0, procs)
    assert d.system_mib == 20 * G
    assert d.state_json["card"]["system_mib"] == 20 * G
    assert d.unreserved_mib == TOTAL - 20 * G
    assert d.pressure
    assert d.term == [101]
    assert set(d.state_json["users"]) == {"a", "b"}
    d = box.poll(T0 + 1, [proc(9, 90, None), proc(10, 5, None)])
    assert d.term == [] and d.kill == [] and d.mem["pending"] == []


def test_pending_kill_dropped_when_pid_start_or_owner_changes():
    box, procs = newcomer_box()
    assert box.poll(T0 + 20, procs).term == [101]
    reused = [proc(101, 50, "a", start=999999)] + procs[1:]
    d = box.poll(T0 + 25, reused)
    assert d.term == [101]
    assert [(e["pid"], e["start"], e["kill_at"]) for e in d.mem["pending"]] == [(101, 999999, T0 + 40)]
    assert box.poll(T0 + 35, reused).kill == []
    assert box.poll(T0 + 40, reused).kill == [101]
    other = [gw.Proc(101, 50 * G, 0, "a", None, "outside", "python", "C", 999999, 1009)] + procs[1:]
    d = box.poll(T0 + 41, other)
    assert all(e["uid"] == 1009 for e in d.mem["pending"])


def test_persisted_kill_entries_expire_after_wait_grace_and_a_minute():
    procs = [proc(101, 50, "a")]
    for since, kills in ((T0 - 376, []), (T0 - 374, [101])):
        box = Box()
        box.mem["victims"] = {"a": {"deadline": T0 - 400, "reason": "fair share"}}
        box.mem["pending"] = [
            {
                "user": "a",
                "pid": 101,
                "start": 1010,
                "uid": 1001,
                "mib": 50 * G,
                "since": since,
                "term_at": T0 - 400,
                "kill_at": T0 - 385,
                "reason": "fair share",
                "stage": "termed",
            }
        ]
        assert box.poll(T0, procs, stale=True).kill == kills


def test_pidfd_signal_reaches_the_real_process():
    child = subprocess.Popen(["sleep", "30"])
    fd = gw.open_pidfd(child.pid)
    try:
        start, uid = gw.proc_identity(child.pid)
        assert uid == os.getuid()
        assert start >= gw.proc_identity(os.getpid())[0]
        assert gw.proc_identity(child.pid) == (start, uid)
        assert gw.send_signal(fd, signal.SIGTERM)
        assert child.wait(timeout=5) == -signal.SIGTERM
        assert not gw.send_signal(fd, signal.SIGTERM)
    finally:
        os.close(fd)
        if child.poll() is None:
            child.kill()
            child.wait()


def test_term_stage_waits_for_a_sent_signal():
    box, procs = newcomer_box()
    d = box.poll(T0 + 20, procs, sent=False)
    assert d.term == [101]
    assert box.mem["pending"][0]["stage"] == "planned"
    d = box.poll(T0 + 21, procs)
    assert d.term == [101]
    assert box.mem["pending"][0]["stage"] == "termed" and box.mem["pending"][0]["kill_at"] == T0 + 36


def test_termed_process_is_spared_when_pressure_is_gone():
    box, procs = newcomer_box()
    assert box.poll(T0 + 20, procs).term == [101]
    d = box.poll(T0 + 25, procs[:2])
    assert not d.pressure and d.mem["pending"] == [] and d.victims == {}
    assert box.poll(T0 + 35, procs[:2]).kill == []


def test_insane_card_holds_enforcement():
    for card in ((TOTAL, TOTAL + 1, True), (80000, 79000, True), (TOTAL, 95 * G, False)):
        box, procs = newcomer_box()
        d = box.poll(T0 + 20, procs, card=card)
        assert d.hold and d.state_json["hold"] == d.hold
        assert d.term == [] and d.kill == [] and d.victims == {} and d.notices == []
    box, procs = newcomer_box()
    box.poll(T0 + 20, procs)
    assert box.poll(T0 + 35, procs, card=(TOTAL, TOTAL + 1, True)).kill == []
    assert box.poll(T0 + 36, procs).kill == [101]


def test_stale_slurm_data_plans_no_victims_but_finishes_termed_kills():
    box, procs = newcomer_box()
    d = box.poll(T0 + 20, procs, stale=True)
    assert d.state_json["stale"] is True
    assert d.term == [] and d.victims == {}
    assert box.poll(T0 + 21, procs).term == [101]
    d = box.poll(T0 + 36, procs, stale=True)
    assert d.kill == [101]


def test_ended_jobs_are_filtered_by_end_time():
    claims = [gw.Claim(1, "a", 10 * G, T0)]
    bookings = [gw.Booking(2, "b", 10, T0 - 600, T0 - 1)]
    d = Box().poll(T0, [], claims, bookings)
    assert d.grants == {} and d.claims == [] and d.bookings == []
    assert d.unreserved_mib == TOTAL
    assert d.state_json["claims"] == [] and d.state_json["bookings"] == []


def test_clock_jump_shifts_deadlines():
    box = Box()
    a = [proc(101, 50, "a"), proc(102, 30, "a")]
    claim = gw.Claim(123, "c", 40 * G)
    box.poll(T0, a, [claim])
    gw.shift_clock(box.mem, box.presence, 100)
    assert box.mem["victims"]["a"]["deadline"] == T0 + 400
    assert box.poll(T0 + 300, a, [claim]).term == []
    assert box.poll(T0 + 400, a, [claim]).term == [101]


def test_mail_goes_out_at_most_every_30_min_per_user():
    box, procs = newcomer_box()
    b = procs[2:]
    mails = []
    for now, start in ((T0 + 20, 1010), (T0 + 600, 2020), (T0 + 1820, 3030)):
        d = box.poll(now, [proc(101, 50, "a", start=start), proc(102, 30, "a")] + b)
        mails.append([n["mail"] for n in d.notices if n["user"] == "a"])
        box.poll(now + 1, [proc(102, 30, "a")] + b)
    assert mails == [[True], [False], [True]]


def test_uid_bounds_and_subuid_owner_resolve_through_passwd(tmp_path):
    assert [gw.system_uid(u) for u in (0, 999, 1000, 59999, 60000, 65534)] == [True, True, False, False, True, True]
    me = pwd.getpwuid(os.getuid()).pw_name
    path = tmp_path / "subuid"
    path.write_text(f"root:100000:65536\n{me}:200000:65536\nno-such-login-x:300000:65536\nnobody:400000:65536\n")
    found = [gw.subuid_owner(u, str(path)) for u in (100005, 200005, 300005, 400005, 500005)]
    regular = me if not gw.system_uid(os.getuid()) else None
    assert found == [None, regular, None, None, None]
    assert gw.owner_of(65534, os.getpid()) is None
    assert gw.owner_of(0, os.getpid()) is None
    assert gw.owner_of(os.getuid(), os.getpid()) == regular


def test_user_of_maps_system_uids_to_none():
    assert gw.user_of(1) is None
    me = pwd.getpwuid(os.getuid()).pw_name if not gw.system_uid(os.getuid()) else None
    assert gw.user_of(os.getpid()) == me
    job = gw.job_of(os.getpid())
    assert job is None or isinstance(job, int)


def persisted_card():
    """A card state with a pending kill, a claim job accumulator and a slashed booking."""
    box, procs = newcomer_box()
    box.poll(T0 + 20, procs)
    acc = gw.new_metrics()
    gw.metrics_poll(
        acc,
        [
            {
                "user": "a",
                "job": 7,
                "kind": "claim",
                "part": 5,
                "grant": 9,
                "sm": 1,
                "request": 9,
                "start": T0,
                "end": None,
            }
        ],
        T0,
        300,
    )
    slash = {"124": {"req": 40 * G, "g": 32 * G, "next": T0 + 3600, "warned": True, "buckets": [[T0, 5, 5, 0]]}}
    return {"policy": box.mem, "presence": box.presence, "metrics": acc, "slash": slash}


def test_load_persist_resets_mismatched_sections_and_other_versions(tmp_path):
    card = persisted_card()
    good = {
        "version": gw.PERSIST_VERSION,
        "cards": {"0": card, "1": json.loads(json.dumps(card))},
        "queue": {"samples": [], "jobs": {}},
    }
    path = tmp_path / "persist.json"
    path.write_text(json.dumps(good))
    assert gw.load_persist(str(path)) == good
    broken = json.loads(json.dumps(good))
    del broken["cards"]["1"]["policy"]["pending"][0]["uid"]
    broken["cards"]["1"]["metrics"]["jobs"]["7"]["polls"] = "1"
    path.write_text(json.dumps(broken))
    loaded = gw.load_persist(str(path))
    assert loaded["cards"]["1"]["policy"] == gw.new_mem() and loaded["cards"]["1"]["metrics"] == gw.new_metrics()
    assert loaded["cards"]["1"]["presence"] == card["presence"] and loaded["cards"]["1"]["slash"] == card["slash"]
    assert loaded["cards"]["0"] == card
    path.write_text(json.dumps(dict(good, cards={"0": {k: v for k, v in card.items() if k != "slash"}})))
    loaded = gw.load_persist(str(path))
    assert loaded["cards"]["0"]["slash"] == {} and loaded["cards"]["0"]["policy"] == card["policy"]
    path.write_text(json.dumps(dict(good, cards=[card])))
    assert gw.load_persist(str(path)) == gw.new_persist()
    path.write_text(json.dumps(dict(good, version=1)))
    assert gw.load_persist(str(path)) == gw.new_persist()
    path.write_text("{not json")
    assert gw.load_persist(str(path)) == gw.new_persist()


def test_load_persist_migrates_a_version_2_document_to_card_0(tmp_path):
    card = persisted_card()
    row = {
        "ts": 1759650000,
        "user": "c",
        "job_id": 500,
        "kind": "claim",
        "grant_mib": 10 * G,
        "used_avg_mib": 4198,
        "used_max_mib": 8 * G,
        "sm_avg_pct": 16,
        "idle_pct": 40,
        "sm_idle_pct": 60,
    }
    old = {"version": 2, **card, "queue": {"samples": [row], "jobs": {}}}
    path = tmp_path / "persist.json"
    path.write_text(json.dumps(old))
    assert gw.load_persist(str(path)) == {
        "version": 3,
        "cards": {"0": card},
        "queue": {"samples": [dict(row, card=0)], "jobs": {}},
    }
    del old["policy"]["pending"][0]["uid"]
    path.write_text(json.dumps({k: v for k, v in old.items() if k != "slash"}))
    loaded = gw.load_persist(str(path))
    assert loaded["cards"]["0"]["policy"] == gw.new_mem() and loaded["cards"]["0"]["slash"] == {}
    assert loaded["cards"]["0"]["metrics"] == card["metrics"]


def test_cli_rejects_non_positive_and_negative_values_and_missing_cards():
    bad = (
        ["--interval", "0"],
        ["--rollup-min", "0"],
        ["--shard-gb", "0"],
        ["--card", "/dev/nvidia0:-1"],
        ["--card", "/dev/nvidia0:0"],
        ["--card", "/dev/nvidia0"],
        ["--card", ":88"],
        [],
        ["--claim-wait-s", "-1"],
        ["--room-mib", "-5"],
        ["--kill-grace-s", "-1"],
    )
    for argv in bad:
        try:
            gw.parse_args(argv)
        except SystemExit as e:
            assert e.code == 2
        else:
            raise AssertionError(f"{argv} accepted")
    a = gw.parse_args(
        ["--claim-wait-s", "0", "--interval", "0.5", "--card", "/dev/nvidia0:88", "--card", "/dev/nvidia1:10"]
    )
    assert a.claim_wait_s == 0 and a.interval == 0.5
    assert a.card == [("/dev/nvidia0", 88), ("/dev/nvidia1", 10)]


def script(path, body):
    path.write_text("#!/usr/bin/env python3\n" + body)
    path.chmod(0o755)
    return str(path)


def login():
    return pwd.getpwuid(os.getuid()).pw_name


def test_notify_command_gets_one_json_notice_on_stdin(tmp_path):
    out = tmp_path / "got.json"
    cmd = script(tmp_path / "notify", f"import sys\nopen({str(out)!r}, 'w').write(sys.stdin.read())\n")
    gw.notify_notice(cmd, "alice", "GPU memory on box1", "freed", "box1")
    assert json.loads(out.read_text()) == {
        "to": "alice",
        "subject": "GPU memory on box1",
        "text": "freed",
        "host": "box1",
    }


def test_failing_notify_command_is_logged_with_its_stderr(tmp_path, caplog):
    cmd = script(tmp_path / "notify", "import sys\nsys.stderr.write('x' * 500)\nsys.exit(3)\n")
    gw.notify_notice(cmd, "alice", "s", "m", "box1")
    warn = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warn) == 1 and warn[0].startswith("notify command for alice failed: x") and len(warn[0]) < 260


def test_send_notice_notifies_only_mail_notices_and_survives_a_slow_command(tmp_path, monkeypatch):
    out = tmp_path / "got.json"
    ok = script(tmp_path / "ok", f"import sys\nopen({str(out)!r}, 'a').write(sys.stdin.read() + '\\n')\n")
    slow = script(tmp_path / "slow", "import time\ntime.sleep(30)\n")
    monkeypatch.setattr(gw, "tty_notice", lambda uid, text: None)
    gw.send_notice({"user": login(), "msg": "quiet", "mail": False}, "box1", ok)
    gw.send_notice({"user": login(), "msg": "loud", "mail": True}, "box1", "")
    assert not out.exists()
    gw.send_notice({"user": login(), "msg": "loud", "mail": True}, "box1", ok)
    assert json.loads(out.read_text())["text"] == "loud"
    monkeypatch.setattr(gw, "NOTIFY_TIMEOUT", 1)
    started = time.monotonic()
    gw.send_notice({"user": login(), "msg": "loud", "mail": True}, "box1", slow)
    assert time.monotonic() - started < 10


def test_poll_notify_runs_the_command_on_its_own_thread(tmp_path, monkeypatch):
    slow = script(tmp_path / "slow", "import time\ntime.sleep(30)\n")
    monkeypatch.setattr(gw, "tty_notice", lambda uid, text: None)
    monkeypatch.setattr(gw, "NOTIFY_TIMEOUT", 1)
    watchdog = types.SimpleNamespace(a=types.SimpleNamespace(notify_command=slow), cfg=CFG)
    ds = [types.SimpleNamespace(notices=[{"user": login(), "msg": "loud", "mail": True}], warnings=[])]
    started = time.monotonic()
    gw.Watchdog.notify(watchdog, ds)
    assert time.monotonic() - started < 0.5


def test_notify_command_is_off_by_default():
    a = gw.parse_args(["--card", "/dev/nvidia0:88"])
    assert a.notify_command == "" and a.db == "dibs"
    assert gw.parse_args(["--card", "/dev/nvidia0:88", "--notify-command", "/bin/true"]).notify_command == "/bin/true"


def test_rollup_5_min_bucket_rows_and_job_row():
    b0 = 1759650000.0
    assert b0 % 300 == 0
    claim = gw.Claim(500, "c", 10 * G, b0 + 3600)
    series = [
        (b0 + 10, 8, 50, 2),
        (b0 + 70, 0.5, 0, 2),
        (b0 + 130, None, 0, 2),
        (b0 + 190, 4, 0, None),
        (b0 + 299, 8, 30, None),
    ]
    box, acc = Box(), gw.new_metrics()
    for now, c_gib, sm, u_gib in series:
        procs = []
        if c_gib is not None:
            procs.append(proc(1, c_gib, "c", "claim", 500, sm))
        if u_gib is not None:
            procs.append(proc(2, u_gib, "u", sm=10))
        d = box.poll(now, procs, [claim])
        assert gw.metrics_poll(acc, gw.poll_parts(d, CFG), now, 300) == []
    running, ended = gw.job_rows(acc, {500}, b0 + 299)
    assert ended == []
    assert running == [
        {
            "job_id": 500,
            "user": "c",
            "kind": "claim",
            "request_mib": 10 * G,
            "start": b0 + 10,
            "end": b0 + 3600,
            "state": "running",
            "grant_min_mib": 10 * G,
            "grant_avg_mib": 10 * G,
            "used_avg_mib": 4198,
            "usage_pct": 41,
            "idle_pct": 40,
            "sm_idle_pct": 60,
            "polls": 5,
        }
    ]
    assert gw.admin_comment(running[0]) == "usage=41 idle=40 sm_idle=60 grant_avg_gb=10"

    d = box.poll(b0 + 300, [proc(1, 8, "c", "claim", 500, 20)], [claim])
    rows = gw.metrics_poll(acc, gw.poll_parts(d, CFG), b0 + 300, 300)
    assert rows == [
        {
            "ts": 1759650000,
            "user": "c",
            "job_id": 500,
            "kind": "claim",
            "grant_mib": 10 * G,
            "used_avg_mib": 4198,
            "used_max_mib": 8 * G,
            "sm_avg_pct": 16,
            "idle_pct": 40,
            "sm_idle_pct": 60,
        },
        {
            "ts": 1759650000,
            "user": "u",
            "job_id": 0,
            "kind": "unreserved",
            "grant_mib": TOTAL - 10 * G,
            "used_avg_mib": 1229,
            "used_max_mib": 2 * G,
            "sm_avg_pct": 6,
            "idle_pct": 40,
            "sm_idle_pct": 40,
        },
    ]
    assert acc["bucket"] == 1759650300 and acc["polls"] == 1
    assert gw.valid_metrics(json.loads(json.dumps(acc)))

    running, ended = gw.job_rows(acc, set(), b0 + 330)
    assert running == [] and acc["jobs"] == {}
    assert ended[0]["state"] == "done" and ended[0]["end"] == b0 + 330 and ended[0]["polls"] == 6


def test_layer_sm_follows_the_memory_each_layer_holds():
    booking = gw.Booking(1, "a", 10, T0 - 100)
    claim = gw.Claim(2, "a", 10 * G, T0 + 3600)
    d = Box().poll(
        T0, [proc(1, 10, "a", "booking", 1, sm=80), proc(2, 10, "a", sm=0), proc(3, 14, "a", sm=40)], [claim], [booking]
    )
    parts = {p["kind"]: p["sm"] for p in gw.poll_parts(d, CFG)}
    assert parts == {"booking": 80, "claim": 0, "unreserved": 40}

    d = Box().poll(T0, [proc(1, 15, "a", sm=60)], [claim])
    parts = {p["kind"]: p["sm"] for p in gw.poll_parts(d, CFG)}
    assert parts == {"claim": 40, "unreserved": 20}
    assert d.users["a"]["sm"] == 60


def run_booking(box, booking, hours, procs_at, step=60, protected=frozenset(), claims=()):
    """Poll a running booking every step seconds for hours, the decisions with notices."""
    out = []
    t = booking.start
    while t < booking.start + hours * 3600:
        d = box.poll(t, procs_at(t), list(claims), [booking], protected=protected)
        if d.notices:
            out.append((t, d))
        t += step
    return out


def test_slash_warns_then_cuts_an_idle_booking_by_a_fifth_each_hour_down_to_4_gb():
    b = gw.Booking(300, "d", 12, T0)
    box = Box()
    events = run_booking(box, b, 9.5, lambda t: [proc(1, 7, "d", "booking", 300, sm=0)])
    assert [round((t - T0) / 3600, 2) for t, _ in events] == [2, 3, 4, 5, 6, 7, 8]
    msgs = [d.notices[0]["msg"] for _, d in events]
    assert "At" in msgs[0] and "drops to 10.0 GB" in msgs[0]
    assert [m.split("cut from ")[1].split(" GB.")[0] for m in msgs[1:]] == [
        "12.0 to 10.0",
        "10.0 to 8.0",
        "8.0 to 7.0",
        "7.0 to 6.0",
        "6.0 to 5.0",
        "5.0 to 4.0",
    ]
    assert all(d.notices[0]["mail"] for _, d in events)
    assert box.slash["300"]["g"] == 4 * G and box.slash["300"]["req"] == 12 * G
    d = box.poll(T0 + 9.6 * 3600, [proc(1, 7, "d", "booking", 300)], bookings=[b])
    assert d.state_json["bookings"][0]["shards"] == 12 and d.state_json["bookings"][0]["guarantee_mib"] == 4 * G
    parts = [p for p in gw.poll_parts(d, CFG) if p["kind"] == "booking"]
    assert parts[0]["grant"] == 4 * G and parts[0]["request"] == 12 * G
    assert d.users["d"]["booked"] == 4 * G


def test_slash_keeps_a_guarantee_that_covers_the_busy_peak():
    b = gw.Booking(301, "d", 12, T0)
    box = Box()
    events = run_booking(box, b, 8, lambda t: [proc(1, 7.4, "d", "booking", 301, sm=5)])
    assert [round((t - T0) / 3600) for t, _ in events] == [2, 3, 4]
    assert box.slash["301"]["g"] == 8 * G


def test_slash_warning_lapses_when_use_comes_back():
    b = gw.Booking(302, "d", 12, T0)
    box = Box()

    def procs_at(t):
        busy = t >= T0 + 2.5 * 3600
        return [proc(1, 11 if busy else 2, "d", "booking", 302, sm=50 if busy else 0)]

    events = run_booking(box, b, 6, procs_at)
    assert [round((t - T0) / 3600) for t, _ in events] == [2]
    assert box.slash["302"]["g"] == 12 * G and box.slash["302"]["warned"] is False


def test_slash_spares_protected_bookings():
    b = gw.Booking(303, "d", 40, T0)
    box = Box()
    events = run_booking(box, b, 6, lambda t: [], protected=frozenset({303}))
    assert events == [] and box.slash["303"]["g"] == 40 * G
    d = box.poll(T0 + 6 * 3600, [], bookings=[b], protected=frozenset({303}))
    assert d.state_json["bookings"][0]["protected"] is True


def test_slash_counts_memory_held_without_gpu_activity_as_unused():
    b = gw.Booking(304, "d", 20, T0)
    box = Box()
    run_booking(box, b, 3.1, lambda t: [proc(1, 19, "d", "booking", 304, sm=0)])
    assert box.slash["304"]["g"] == 16 * G


def test_slash_waits_for_two_hours_of_data_after_a_gap():
    b = gw.Booking(305, "d", 20, T0)
    box = Box()
    run_booking(box, b, 0.5, lambda t: [])
    later = gw.Booking(305, "d", 20, T0)
    t = T0 + 2 * 3600
    while t < T0 + 2.6 * 3600:
        d = box.poll(t, [], bookings=[later])
        assert d.notices == []
        t += 60
    assert box.slash["305"]["warned"] is False and box.slash["305"]["g"] == 20 * G


def test_slash_notices_skip_the_mail_throttle_and_free_memory_for_claims():
    b = gw.Booking(306, "d", 40, T0)
    claim = gw.Claim(500, "c", 60 * G, T0 + 8 * 3600)
    box = Box()
    box.mem["mailed"]["d"] = T0 + 2 * 3600 - 60
    events = run_booking(box, b, 3.1, lambda t: [], claims=[claim])
    assert [d.notices[0]["mail"] for _, d in events] == [True, True]
    d = box.poll(T0 + 3.2 * 3600, [], [claim], [b])
    assert d.grants[500] == 88 * G - 32 * G


def test_user_limit_shrinks_a_running_booking_at_once_and_never_grows_it():
    b = gw.Booking(307, "d", 20, T0)
    box = Box()
    d = box.poll(T0 + 60, [proc(1, 12, "d", "booking", 307, sm=50)], bookings=[b], limits={307: 8 * G})
    assert d.users["d"]["booked"] == 8 * G and d.state_json["bookings"][0]["guarantee_mib"] == 8 * G
    assert d.state_json["bookings"][0]["shards"] == 20 and d.notices == []
    d = box.poll(T0 + 120, [proc(1, 12, "d", "booking", 307, sm=50)], bookings=[b], limits={307: 16 * G})
    assert d.users["d"]["booked"] == 8 * G


def test_bookings_split_bpart_by_shards():
    bookings = [gw.Booking(1, "d", 30, T0 - 100), gw.Booking(2, "d", 10, T0 - 100)]
    d = Box().poll(T0, [proc(1, 20, "d", "booking", 1)], bookings=bookings)
    parts = {p["job"]: (p["part"], p["grant"]) for p in gw.poll_parts(d, CFG)}
    assert parts[1] == (15 * G, 30 * G) and parts[2] == (5 * G, 10 * G)


SMI_XML = """<?xml version="1.0" ?>
<!DOCTYPE nvidia_smi_log SYSTEM "nvsmi_device_v12.dtd">
<nvidia_smi_log>
  <timestamp>Sun Oct  5 14:00:00 2026</timestamp>
  <driver_version>580.95.05</driver_version>
  <attached_gpus>1</attached_gpus>
  <gpu id="00000000:01:00.0">
    <product_name>NVIDIA RTX PRO 6000 Blackwell Workstation Edition</product_name>
    <uuid>GPU-5c7a1f02-8d3e-4b11-9a60-2f4e1c0b7d93</uuid>
    <minor_number>0</minor_number>
    <fb_memory_usage>
      <total>97887 MiB</total>
      <reserved>623 MiB</reserved>
      <used>78299 MiB</used>
      <free>18967 MiB</free>
    </fb_memory_usage>
    <bar1_memory_usage>
      <total>131072 MiB</total>
      <used>45 MiB</used>
      <free>131027 MiB</free>
    </bar1_memory_usage>
    <processes>
      <process_info>
        <gpu_instance_id>N/A</gpu_instance_id>
        <compute_instance_id>N/A</compute_instance_id>
        <pid>3365961</pid>
        <type>C</type>
        <process_name>.venv/bin/python</process_name>
        <used_memory>12320 MiB</used_memory>
      </process_info>
      <process_info>
        <gpu_instance_id>N/A</gpu_instance_id>
        <compute_instance_id>N/A</compute_instance_id>
        <pid>2412</pid>
        <type>G</type>
        <process_name>/usr/lib/xorg/Xorg</process_name>
        <used_memory>652 MiB</used_memory>
      </process_info>
    </processes>
  </gpu>
</nvidia_smi_log>
"""

PMON = """# gpu         pid   type     sm    mem    enc    dec    jpg    ofa    command
# Idx           #    C/G      %      %      %      %      %      %    name
    0    3365958     C      -      -      -      -      -      -    python
    0    3365962     C      6      2      -      -      -      -    python
"""


SECOND_GPU = """  <gpu id="00000000:02:00.0">
    <product_name>NVIDIA GeForce RTX 2080 Ti</product_name>
    <uuid>GPU-0b9e44d1-6c2a-4f7e-8e15-93d0a7c4b2e8</uuid>
    <minor_number>1</minor_number>
    <fb_memory_usage>
      <total>11264 MiB</total>
      <used>4300 MiB</used>
    </fb_memory_usage>
    <processes>
      <process_info>
        <pid>3365961</pid>
        <type>C</type>
        <process_name>.venv/bin/python</process_name>
        <used_memory>4096 MiB</used_memory>
      </process_info>
    </processes>
  </gpu>
"""
TWO_SMI_XML = SMI_XML.replace("</nvidia_smi_log>", SECOND_GPU + "</nvidia_smi_log>")

PMON_TWO = (
    PMON
    + """    1    3365961     C     40      9      -      -      -      -    python
    1    3365962     C      -      -      -      -      -      -    python
"""
)


def test_parse_smi_xml_counts_c_and_g_processes():
    assert gw.parse_smi(SMI_XML) == [
        gw.Gpu(
            0,
            0,
            "GPU-5c7a1f02-8d3e-4b11-9a60-2f4e1c0b7d93",
            "NVIDIA RTX PRO 6000 Blackwell Workstation Edition",
            97887,
            78299,
            [(2412, 652, "/usr/lib/xorg/Xorg", "G"), (3365961, 12320, ".venv/bin/python", "C")],
            True,
        )
    ]


def test_parse_smi_flags_missing_used_memory():
    text = SMI_XML.replace("<used_memory>652 MiB</used_memory>", "<used_memory>N/A</used_memory>")
    (gpu,) = gw.parse_smi(text)
    assert (gpu.total, gpu.used, gpu.complete) == (97887, 78299, False)
    assert (2412, 0, "/usr/lib/xorg/Xorg", "G") in gpu.procs


def test_parse_smi_reads_every_card_with_its_minor_uuid_and_processes():
    one, two = gw.parse_smi(TWO_SMI_XML)
    assert (one.index, one.minor, one.total) == (0, 0, 97887)
    assert two == gw.Gpu(
        1,
        1,
        "GPU-0b9e44d1-6c2a-4f7e-8e15-93d0a7c4b2e8",
        "NVIDIA GeForce RTX 2080 Ti",
        11264,
        4300,
        [(3365961, 4096, ".venv/bin/python", "C")],
        True,
    )
    bare = gw.parse_smi(
        SMI_XML.replace("<minor_number>0</minor_number>", "<minor_number>N/A</minor_number>").replace(
            "<uuid>GPU-5c7a1f02-8d3e-4b11-9a60-2f4e1c0b7d93</uuid>", ""
        )
    )
    assert (bare[0].minor, bare[0].uuid) == (None, None)


def test_parse_pmon_reads_dash_as_zero():
    assert gw.parse_pmon(PMON) == {0: {3365958: 0, 3365962: 6}}


def test_parse_pmon_keys_processes_by_gpu_index():
    assert gw.parse_pmon(PMON_TWO) == {0: {3365958: 0, 3365962: 6}, 1: {3365961: 40, 3365962: 0}}


def test_map_cards_matches_devices_to_gpus_by_minor_number(tmp_path):
    assert gw.device_minor("/dev/null") == os.minor(os.stat("/dev/null").st_rdev)
    assert gw.device_minor(str(tmp_path / "nvidia9")) is None
    (tmp_path / "plain").write_text("")
    assert gw.device_minor(str(tmp_path / "plain")) is None
    swapped = gw.parse_smi(
        TWO_SMI_XML.replace("<minor_number>0<", "<minor_number>7<").replace("<minor_number>1<", "<minor_number>0<")
    )
    assert gw.map_cards(["/dev/nvidia0", "/dev/nvidia7"], [0, 7], swapped) == [1, 0]
    assert gw.map_cards(["/dev/nvidia0"], [0], gw.parse_smi(SMI_XML)) == [0]
    for devices, minors, words in (
        (["/dev/nvidia0", "/dev/nvidia9"], [0, None], "no such character device"),
        (["/dev/nvidia0", "/dev/nvidia1"], [0, 1], "minor numbers 0, 7"),
        (["/dev/nvidia0", "/dev/gpu0"], [0, 0], "are the same card"),
    ):
        try:
            gw.map_cards(devices, minors, swapped)
        except ValueError as e:
            assert words in str(e), e
        else:
            raise AssertionError(f"{devices} mapped")


def slurm_time(n):
    return {"set": True, "infinite": False, "number": n}


SQUEUE_JOBS = [
    {
        "job_id": 1,
        "user_name": "bob",
        "partition": "commons",
        "name": "gpu-claim",
        "comment": "gpu:30",
        "tres_per_node": "",
        "job_state": ["RUNNING"],
        "state_reason": "None",
        "hold": False,
        "priority": slurm_time(1666),
        "eligible_time": slurm_time(1791164336),
        "start_time": slurm_time(1791164336),
        "end_time": slurm_time(1791175136),
        "time_limit": slurm_time(180),
    },
    {
        "job_id": 2,
        "user_name": "carol",
        "partition": "reserved",
        "name": "gpu-booking",
        "comment": "",
        "tres_per_node": "gres/shard:40",
        "job_state": ["RUNNING"],
        "state_reason": "None",
        "hold": False,
        "priority": slurm_time(3335),
        "eligible_time": slurm_time(1791163258),
        "start_time": slurm_time(1791163281),
        "end_time": slurm_time(1791170481),
        "time_limit": slurm_time(120),
    },
    {
        "job_id": 3,
        "user_name": "alice",
        "partition": "reserved",
        "name": "gpu-booking",
        "comment": "",
        "tres_per_node": "gres/shard:80",
        "job_state": ["PENDING"],
        "state_reason": "JobHeldUser",
        "hold": True,
        "priority": slurm_time(0),
        "eligible_time": slurm_time(1791277200),
        "start_time": slurm_time(1791277200),
        "end_time": slurm_time(1791320400),
        "time_limit": slurm_time(720),
    },
    {
        "job_id": 4,
        "user_name": "carol",
        "partition": "reserved",
        "name": "gpu-booking",
        "comment": "",
        "tres_per_node": "gres/shard:30",
        "job_state": ["PENDING"],
        "state_reason": "JobHeldUser",
        "hold": True,
        "priority": slurm_time(0),
        "eligible_time": slurm_time(1791295200),
        "start_time": slurm_time(1791295200),
        "end_time": slurm_time(1791381600),
        "time_limit": slurm_time(1440),
    },
    {
        "job_id": 11,
        "user_name": "bob",
        "partition": "commons",
        "name": "gpu-claim",
        "comment": "gpu:3",
        "tres_per_node": "",
        "job_state": ["RUNNING"],
        "state_reason": "None",
        "hold": False,
        "priority": slurm_time(1667),
        "eligible_time": slurm_time(1791163812),
        "start_time": slurm_time(1791163814),
        "end_time": slurm_time(1791164414),
        "time_limit": slurm_time(10),
    },
    {
        "job_id": 12,
        "user_name": "carol",
        "partition": "reserved",
        "name": "gpu-booking",
        "comment": "",
        "tres_per_node": "gres/shard:4",
        "job_state": ["RUNNING"],
        "state_reason": "None",
        "hold": False,
        "priority": slurm_time(3334),
        "eligible_time": slurm_time(1791163902),
        "start_time": slurm_time(1791163961),
        "end_time": slurm_time(1791164561),
        "time_limit": slurm_time(10),
    },
    {
        "job_id": 16,
        "user_name": "bob",
        "partition": "commons",
        "name": "evil\n55|mallory|reserved",
        "comment": "x\n555|mallory|reserved|gpu-booking|(null)|gres/shard:88",
        "tres_per_node": "",
        "job_state": ["PENDING"],
        "state_reason": "JobHeldUser",
        "hold": True,
        "priority": slurm_time(0),
        "eligible_time": slurm_time(0),
        "start_time": slurm_time(0),
        "end_time": slurm_time(0),
        "time_limit": slurm_time(5),
    },
]


def test_parse_squeue_json_fixture_from_slurm_25_11():
    text = json.dumps({"jobs": SQUEUE_JOBS, "meta": {}, "errors": [], "warnings": []})
    claims, bookings, upcoming, queued = gw.parse_squeue(text, 88)
    assert claims == [gw.Claim(1, "bob", 30 * G, 1791175136), gw.Claim(11, "bob", 3 * G, 1791164414)]
    assert bookings == [
        gw.Booking(2, "carol", 40, 1791163281, 1791170481),
        gw.Booking(12, "carol", 4, 1791163961, 1791164561),
    ]
    assert upcoming == [] and queued == []


def test_parse_squeue_approved_booking_and_rejected_requests():
    released = dict(SQUEUE_JOBS[3], hold=False, state_reason="BeginTime", priority=slurm_time(3000))
    oversized = dict(SQUEUE_JOBS[0], job_id=20, comment="gpu:89")
    zero = dict(SQUEUE_JOBS[0], job_id=21, comment="gpu:0")
    suffixed = dict(SQUEUE_JOBS[0], job_id=22, comment="gpu:30\n")
    mixed = dict(SQUEUE_JOBS[1], job_id=23, tres_per_node="gres/shard:40,gres/gpu:1")
    unset_end = dict(SQUEUE_JOBS[0], job_id=24, end_time={"set": False, "infinite": False, "number": 5})
    text = json.dumps({"jobs": [released, oversized, zero, suffixed, mixed, unset_end]})
    claims, bookings, upcoming, queued = gw.parse_squeue(text, 88)
    assert claims == [gw.Claim(24, "bob", 30 * G, None)]
    assert bookings == []
    assert upcoming == [gw.Booking(4, "carol", 30, 1791295200, 1791295200 + 1440 * 60)]
    assert queued == []
    for broken in ("{", "[]", json.dumps({"jobs": {}})):
        try:
            gw.parse_squeue(broken, 88)
        except (ValueError, KeyError, TypeError):
            continue
        raise AssertionError(f"{broken!r} parsed")


def test_owner_of_maps_rootless_container_subuids_to_their_login(tmp_path):
    me = pwd.getpwuid(os.getuid()).pw_name
    regular = me if not gw.system_uid(os.getuid()) else None
    path = tmp_path / "subuid"
    path.write_text(f"{me}:100000:65536\nnobody:200000:65536\n")
    assert gw.owner_of(100999, os.getpid(), str(path)) == regular
    assert gw.owner_of(200999, os.getpid(), str(path)) is None
    assert gw.owner_of(300999, os.getpid(), str(path)) is None
    assert gw.owner_of(65534, os.getpid(), str(path)) is None
    assert gw.owner_of(0, os.getpid(), str(path)) is None


def test_non_utf8_tool_output_and_unparsable_text_never_raise():
    assert gw.sh(["printf", "/tmp/\\377x"]) == "/tmp/\ufffdx"
    xml = SMI_XML.replace(".venv/bin/python", gw.sh(["printf", "/tmp/\\377x"]))
    assert gw.parsed("nvidia-smi", gw.parse_smi, xml)[0].procs[1] == (3365961, 12320, "/tmp/\ufffdx", "C")
    assert gw.parsed("squeue", gw.parse_squeue, "[" * 100000, 88) is None
    assert gw.parsed("nvidia-smi", gw.parse_smi, "<nvidia_smi_log>") is None


def test_outside_graphics_is_stopped_before_a_claim_job_within_its_grant():
    claims = [gw.Claim(400, "x", 10 * G)]
    bookings = [gw.Booking(500, "z", 77, T0 - 1000)]
    box = Box()
    box.poll(T0 - 1000, [], claims, bookings)
    d = box.poll(T0, [proc(1, 10, "x", "claim", 400), proc(2, 5, "x", kind="G"), proc(3, 4, "y")], claims, bookings)
    assert d.pressure and d.users["x"]["upart"] > d.fair_mib
    assert d.term == [2]


def test_claim_job_within_its_grant_survives_while_the_overrunning_booking_job_is_stopped():
    claims = [gw.Claim(400, "x", 10 * G)]
    bookings = [gw.Booking(300, "x", 20, T0 - 1000), gw.Booking(500, "z", 53, T0 - 1000)]
    box = Box()
    box.poll(T0 - 1000, [], claims, bookings)
    procs = [proc(1, 10, "x", "claim", 400), proc(2, 28, "x", "booking", 300), proc(3, 3, "y"), proc(4, 1, "w")]
    d = box.poll(T0, procs, claims, bookings)
    assert d.pressure and d.users["x"]["upart"] == 8 * G
    assert d.term == [2]


def test_process_of_a_just_started_job_counts_inside_it_before_squeue_catches_up():
    pending = [
        {
            "job_id": 500,
            "user_name": "k",
            "partition": "reserved",
            "comment": "",
            "tres_per_node": "gres/shard:50",
            "job_state": ["PENDING"],
            "hold": False,
            "eligible_time": slurm_time(T0),
            "start_time": slurm_time(T0),
            "time_limit": slurm_time(120),
        },
        {
            "job_id": 600,
            "user_name": "q",
            "partition": "commons",
            "comment": "gpu:2",
            "tres_per_node": "",
            "job_state": ["PENDING"],
            "hold": False,
            "eligible_time": slurm_time(T0 - 9000),
            "start_time": slurm_time(T0 - 9000),
            "time_limit": slurm_time(60),
        },
    ]
    jobs = gw.parse_squeue(json.dumps({"jobs": pending}), 88)
    others = [proc(101, 25, "a"), proc(201, 17, "b")]
    started = [proc(301, 50, "k", job=500), proc(401, 2, "q", job=600)]
    box = Box()
    box.poll(T0 - 60, others, *gw.running_view(jobs, set()))
    claims, bookings, upcoming = gw.running_view(jobs, {p.job for p in started})
    assert [c.id for c in claims] == [600] and [b.id for b in bookings] == [500] and upcoming == []
    d = box.poll(T0 + 2, others + started, claims, bookings, upcoming)
    assert d.users["k"]["bpart"] == 50 * G and d.users["q"]["cpart"] == 2 * G
    assert set(d.victims) == {"a"}
    assert {e["pid"] for e in d.mem["pending"]} == {101}


def test_second_claim_gives_an_already_squeezed_user_a_full_wait_and_a_notice():
    a = [proc(101, 30, "a"), proc(102, 25, "a"), proc(103, 20, "a")]
    b = [proc(201, 1, "b")]
    box = Box()
    box.poll(T0 - 60, a + b)
    one, two = gw.Claim(1, "c", 30 * G), gw.Claim(2, "d", 30 * G)
    d = box.poll(T0, a + b, [one])
    assert [(e["pid"], e["term_at"]) for e in d.mem["pending"]] == [(101, T0 + 300)]
    d = box.poll(T0 + 200, a + b, [one, two])
    assert [(e["pid"], e["term_at"], e["reason"]) for e in d.mem["pending"]] == [
        (101, T0 + 300, "claim 1"),
        (102, T0 + 500, "claim 2"),
    ]
    assert [(n["user"], n["mail"]) for n in d.notices] == [("a", False)]
    assert "pid 102 python (25.0 GB)" in d.notices[0]["msg"]
    assert d.claim_states == {1: "waiting", 2: "waiting"}
    assert box.poll(T0 + 300, a + b, [one, two]).term == [101]
    assert box.poll(T0 + 499, a + b, [one, two]).term == []
    assert box.poll(T0 + 500, a + b, [one, two]).term == [102]


def test_claim_during_fair_share_grace_gives_newly_planned_processes_a_full_wait():
    a = [proc(101, 30, "a"), proc(102, 25, "a"), proc(103, 20, "a")]
    box = Box()
    box.poll(T0 - 60, a)
    assert box.poll(T0, a + [proc(201, 20, "b")]).term == [101]
    d = box.poll(T0 + 5, a + [proc(201, 20, "b")], [gw.Claim(5, "e", 30 * G)])
    assert d.term == []
    assert [(e["pid"], e["stage"], e["term_at"]) for e in d.mem["pending"]] == [
        (101, "termed", T0),
        (102, "planned", T0 + 305),
    ]
    assert [n["user"] for n in d.notices] == ["a"]


def test_card_hold_does_not_count_toward_a_claim_wait():
    a = [proc(101, 50, "a"), proc(102, 30, "a")]
    claim = gw.Claim(7, "c", 40 * G)
    box = Box()
    box.poll(T0 - 60, a)
    for t in (0, 100, 200, 310, 320):
        d = box.poll(T0 + t, a, [claim], card=(TOTAL, 80 * G, False))
        assert d.hold and d.victims == {} and d.claim_states == {7: "waiting"}
    d = box.poll(T0 + 400, a, [claim])
    assert d.term == [] and d.victims == {"a": {"deadline": T0 + 700, "reason": "claim 7"}}
    assert [n["user"] for n in d.notices] == ["a"]
    assert box.poll(T0 + 699, a, [claim]).term == []
    assert box.poll(T0 + 700, a, [claim]).term == [101]


def test_booking_victim_unwarned_through_a_hold_gets_a_notice_and_the_kill_grace():
    a = [proc(101, 50, "a"), proc(102, 30, "a")]
    start = T0 + 600
    upcoming = [gw.Booking(124, "d", 40, start)]
    running = [gw.Booking(124, "d", 40, start, start + 3600)]
    box = Box()
    for t in (-400, 0, 300):
        assert box.poll(T0 + t, a, upcoming=upcoming, card=(TOTAL, 80 * G, False)).warnings == []
    box.poll(start, a, bookings=running, card=(TOTAL, 80 * G, False))
    d = box.poll(start + 100, a, bookings=running)
    assert d.victims == {"a": {"deadline": start + 115, "reason": "booking 124"}}
    assert d.term == [] and [n["user"] for n in d.notices] == ["a"]
    assert d.booking_states == {124: "starting"}
    assert box.poll(start + 115, a, bookings=running).term == [101]


def test_stale_hold_does_not_count_toward_the_fair_share_grace():
    box, procs = newcomer_box()
    assert box.poll(T0 + 20, procs).term == [101]
    box.poll(T0 + 30, procs, stale=True)
    assert box.poll(T0 + 40, procs).kill == []
    assert box.poll(T0 + 45, procs).kill == [101]


def test_clock_jump_shifts_presence_and_mail_timers():
    box, procs = newcomer_box()
    box.poll(T0 + 20, procs)
    mailed, seen = dict(box.mem["mailed"]), dict(box.presence)
    gw.shift_clock(box.mem, box.presence, -3600)
    assert box.mem["mailed"] == {u: t - 3600 for u, t in mailed.items()}
    assert box.presence == {u: t - 3600 for u, t in seen.items()}
    assert "b" not in box.poll(T0 - 2970, procs[:2]).state_json["users"]


CFG1 = CFG._replace(pool_mib=10 * G)
TOTAL1 = 11264


class Cards:
    """Carries every card's state from poll to poll through JSON like persist.json."""

    def __init__(self, cfgs=(CFG, CFG1)):
        self.cfgs = list(cfgs)
        self.states = [gw.new_card_state() for _ in self.cfgs]

    def poll(self, now, procs, claims=(), bookings=(), upcoming=(), totals=(TOTAL, TOTAL1)):
        cards = [((t, sum(p.mib for p in ps), True), list(ps)) for t, ps in zip(totals, procs)]
        ds = gw.decide_cards(cards, list(claims), list(bookings), list(upcoming), self.states, self.cfgs, now)
        termed, killed = {pid for d in ds for pid in d.term}, {pid for d in ds for pid in d.kill}
        for d, cfg in zip(ds, self.cfgs):
            gw.mark_signaled(d.mem, termed, killed, now, cfg)
        self.states = json.loads(
            json.dumps([dict(st, policy=d.mem, presence=d.presence, slash=d.slash) for d, st in zip(ds, self.states)])
        )
        assert all(gw.valid_mem(st["policy"]) for st in self.states)
        return ds


def test_two_cards_with_pressure_on_one_stop_processes_only_there():
    cards = Cards()
    on0 = [proc(101, 50, "a"), proc(102, 30, "a"), proc(201, 14, "b")]
    on1 = [proc(301, 5, "a"), proc(401, 4, "b")]
    d0, d1 = cards.poll(T0, [on0, on1])
    assert d0.pressure and d0.term == [101]
    assert not d1.pressure and d1.term == [] and d1.victims == {} and d1.notices == []
    assert d0.notices[0]["msg"].startswith("GPU 0: GPU memory is short (fair share).")
    doc = gw.merge_state([d0, d1], [None, None], "testhost", T0, False)
    assert doc["pressure"] is True and [c["pressure"] for c in doc["cards"]] == [True, False]
    assert [(k["pid"], k["card"]) for k in doc["pending_kills"]] == [(101, 0)]
    d0, d1 = cards.poll(T0 + 15, [on0, on1])
    assert d0.kill == [101] and d1.kill == []


def test_grant_on_card_0_counts_as_unreserved_use_on_card_1():
    claim = gw.Claim(7, "c", 10 * G, T0 + 3600, 0)
    d0, d1 = Cards().poll(T0, [[], [proc(401, 4, "c", job=7)]], [claim])
    assert d0.grants == {7: 10 * G} and d1.grants == {}
    assert d0.users["c"]["granted"] == 10 * G and d0.users["c"]["used"] == 0
    assert (d1.users["c"]["cpart"], d1.users["c"]["upart"], d1.users["c"]["active"]) == (0, 4 * G, True)
    assert d1.users["c"]["procs"][0].where == "outside"
    assert d1.unreserved_mib == TOTAL1 and d0.unreserved_mib == TOTAL - 10 * G


def test_process_holding_memory_on_both_cards_counts_on_each_with_its_share():
    on0 = [proc(101, 50, "a"), proc(102, 30, "a"), proc(201, 14, "b")]
    on1 = [proc(101, 6, "a")]
    d0, d1 = Cards().poll(T0, [on0, on1])
    assert d0.users["a"]["used"] == 80 * G and d1.users["a"]["used"] == 6 * G
    assert d0.term == [101] and d1.term == []
    doc = gw.merge_state([d0, d1], [None, None], "testhost", T0, False)
    assert [(p["pid"], p["mib"]) for p in doc["cards"][1]["users"]["a"]["procs"]] == [(101, 6 * G)]
    assert [(k["pid"], k["mib"]) for k in doc["pending_kills"]] == [(101, 50 * G)]


def test_mail_throttle_spans_the_cards_and_one_card_notices_name_no_card():
    on0 = [proc(101, 50, "a"), proc(102, 30, "a"), proc(201, 14, "b")]
    on1 = [proc(301, 6, "a"), proc(401, 4, "b")]
    d0, d1 = Cards().poll(T0, [on0, on1])
    assert [(n["msg"][:6], n["mail"]) for n in d0.notices + d1.notices] == [("GPU 0:", True), ("GPU 1:", False)]
    assert d0.mem["mailed"] == d1.mem["mailed"] == {"a": T0}
    (d,) = Cards([CFG]).poll(T0, [on0], totals=(TOTAL,))
    assert d.notices[0]["msg"].startswith("GPU memory is short")


def test_bookings_and_upcoming_warnings_stay_on_their_card():
    start = T0 + 3600
    upcoming = [gw.Booking(124, "d", 8, start, None, 1)]
    running = [gw.Booking(125, "e", 40, T0 - 100, None, 0)]
    on0 = [proc(101, 30, "a")]
    on1 = [proc(301, 6, "a")]
    d0, d1 = Cards().poll(start - 900, [on0, on1], bookings=running, upcoming=upcoming)
    assert d0.warnings == [] and [w["user"] for w in d1.warnings] == ["a"]
    assert d1.warnings[0]["msg"].startswith("GPU 1: Booking 124 of d starts at")
    assert d0.users["e"]["booked"] == 40 * G and "e" not in d1.users


def test_claim_comments_without_card_read_as_card_0_on_one_card_and_skipped_on_two():
    jobs = [
        dict(SQUEUE_JOBS[0], job_id=30, comment="gpu:30"),
        dict(SQUEUE_JOBS[0], job_id=31, comment="gpu:3@1"),
        dict(SQUEUE_JOBS[0], job_id=32, comment="gpu:4@0"),
        dict(SQUEUE_JOBS[0], job_id=33, comment="gpu:4@"),
        dict(SQUEUE_JOBS[0], job_id=34, comment="gpu:@1"),
        dict(SQUEUE_JOBS[0], job_id=35, comment="gpu:5@1", job_state=["PENDING"]),
    ]
    claims, _, _, queued = gw.parse_squeue(json.dumps({"jobs": jobs}), 88)
    assert [(c.id, c.request_mib, c.card) for c in claims] == [(30, 30 * G, None), (31, 3 * G, 1), (32, 4 * G, 0)]
    assert queued == [gw.Claim(35, "bob", 5 * G, None, 1)]
    assert [c.id for c in gw.card_jobs(claims, [], [], 0, 1)[0]] == [30, 32]
    assert [c.id for c in gw.card_jobs(claims, [], [], 0, 2)[0]] == [32]
    assert [c.id for c in gw.card_jobs(claims, [], [], 1, 2)[0]] == [31]
    d0, d1 = Cards().poll(T0, [[], []], claims)
    assert d0.grants == {32: 4 * G} and d1.grants == {31: 3 * G}
    (d,) = Cards([CFG]).poll(T0, [[]], claims[:1], totals=(TOTAL,))
    assert d.grants == {30: 30 * G}


def test_parse_squeue_reads_typed_and_untyped_shard_tres():
    jobs = [
        dict(SQUEUE_JOBS[1], job_id=40, tres_per_node="gres/shard:c1:4"),
        dict(SQUEUE_JOBS[1], job_id=41, tres_per_node="gres/shard:40"),
        dict(SQUEUE_JOBS[1], job_id=42, tres_per_node="gres/shard:c0:12"),
        dict(SQUEUE_JOBS[1], job_id=43, tres_per_node="gres/shard:c:4"),
        dict(SQUEUE_JOBS[1], job_id=44, tres_per_node="gres/shard:c1:0"),
        dict(SQUEUE_JOBS[1], job_id=45, tres_per_node="gres/shard:cx:4"),
        dict(SQUEUE_JOBS[3], job_id=46, tres_per_node="gres/shard:c1:6", hold=False),
    ]
    _, bookings, upcoming, _ = gw.parse_squeue(json.dumps({"jobs": jobs}), 88)
    assert [(b.id, b.shards, b.card) for b in bookings] == [(40, 4, 1), (41, 40, None), (42, 12, 0)]
    assert upcoming == [gw.Booking(46, "carol", 6, 1791295200, 1791295200 + 1440 * 60, 1)]
    assert [b.id for b in gw.card_jobs([], bookings, upcoming, 0, 2)[1]] == [41, 42]
    assert [b.id for b in gw.card_jobs([], bookings, upcoming, 1, 2)[1]] == [40]
    assert [b.id for b in gw.card_jobs([], bookings, upcoming, 1, 2)[2]] == [46]


def test_state_json_has_one_entry_per_card_and_cards_on_every_job():
    gpus = gw.parse_smi(TWO_SMI_XML)
    claim = gw.Claim(7, "c", 4 * G, T0 + 3600, 1)
    booking = gw.Booking(8, "d", 20, T0 - 100, T0 + 3600, 0)
    upcoming = [gw.Booking(9, "e", 2, T0 + 7200, None, 1), gw.Booking(6, "e", 2, T0 + 9000, None, 0)]
    on0 = [proc(101, 50, "a"), proc(102, 30, "a"), proc(201, 14, "b")]
    ds = Cards().poll(T0, [on0, [proc(301, 2, "c", job=7)]], [claim], [booking], upcoming, totals=(TOTAL, 9 * G))
    doc = gw.merge_state(ds, gpus, "testhost", T0, False)
    assert set(doc) == {
        "ts",
        "host",
        "stale",
        "hold",
        "pressure",
        "cards",
        "claims",
        "bookings",
        "pending_kills",
        "warned_bookings",
    }
    assert doc["hold"] == "GPU 1: card total 9216 MiB is below the pool of 10240 MiB"
    one, two = doc["cards"]
    assert set(one) == {
        "index",
        "uuid",
        "name",
        "total_mib",
        "used_mib",
        "pool_mib",
        "unreserved_mib",
        "system_mib",
        "fair_share_mib",
        "pressure",
        "hold",
        "users",
    }
    assert (one["index"], one["uuid"], one["pool_mib"], one["hold"]) == (0, gpus[0].uuid, 88 * G, None)
    assert (two["index"], two["name"], two["pool_mib"]) == (1, "NVIDIA GeForce RTX 2080 Ti", 10 * G)
    assert two["hold"] == doc["hold"][len("GPU 1: ") :]
    assert set(one["users"]) == {"a", "b", "d"} and set(two["users"]) == {"c"}
    assert set(one["users"]["a"]) == {
        "used_mib",
        "booking_mib",
        "claim_mib",
        "unreserved_mib",
        "fair_share_mib",
        "allowance_mib",
        "active",
        "last_seen",
        "victim",
        "procs",
    }
    assert [(c["id"], c["card"]) for c in doc["claims"]] == [(7, 1)]
    assert [(b["id"], b["state"], b["card"]) for b in doc["bookings"]] == [
        (8, "running", 0),
        (9, "approved", 1),
        (6, "approved", 0),
    ]
    assert all(k["card"] == 0 for k in doc["pending_kills"]) and doc["pending_kills"]
    assert doc["pressure"] is True
    json.dumps(doc)
    one_card = gw.merge_state(Cards([CFG]).poll(T0, [on0], totals=(TOTAL + 1,)), [None], "testhost", T0, True)
    assert one_card["hold"] is None and one_card["stale"] is True
    assert (one_card["cards"][0]["uuid"], one_card["cards"][0]["name"]) == (None, None)
    held = Cards([CFG]).poll(T0, [on0], totals=(80000,))
    assert gw.merge_state(held, [None], "testhost", T0, False)["hold"] == held[0].hold


def test_sample_rows_carry_their_card():
    b0 = 1759650000.0
    cards = Cards()
    accs = [gw.new_metrics(), gw.new_metrics()]
    claim = gw.Claim(500, "c", 2 * G, b0 + 3600, 1)
    for t in (b0 + 10, b0 + 300):
        ds = cards.poll(t, [[proc(1, 3, "u")], [proc(2, 1, "c", "claim", 500), proc(3, 2, "u")]], [claim])
        samples, running, ended = gw.card_metrics(accs, ds, cards.cfgs, t, 300)
    assert [(r["card"], r["user"], r["job_id"], r["kind"], r["used_avg_mib"]) for r in samples] == [
        (0, "u", 0, "unreserved", 3 * G),
        (1, "c", 500, "claim", G),
        (1, "u", 0, "unreserved", 2 * G),
    ]
    assert [r["job_id"] for r in running] == [500] and ended == []
    args = gw.sample_args(samples[1])
    assert args[:4] == ("2025-10-05 07:40:00", "c", 500, 1)
    assert len(args) == gw.SAMPLE_SQL.split("VALUES")[1].count("%s")
    assert "job_id, card, kind" in gw.SAMPLE_SQL


def test_only_a_slurm_step_scope_names_a_job():
    def job(text):
        m = gw.JOB_RE.search(text)
        return m and int(m.group(1))

    assert job("0::/system.slice/slurmstepd.scope/job_12/step_0/user/task_0\n") == 12
    assert job("0::/system.slice/box1_slurmstepd.scope/job_7\n") == 7
    for path in (
        "/user.slice/user-1001.slice/user@1001.service/x/job_12",
        "/user.slice/user-1001.slice/user@1001.service/system.slice/slurmstepd.scope/job_12",
        "/system.slice/docker-1.scope/slurmstepd.scope/job_12",
    ):
        assert job(f"0::{path}\n") is None, path


def test_a_process_does_not_count_toward_another_users_job():
    jobs = ([gw.Claim(5, "carol", 40 * G)], [gw.Booking(6, "bob", 8, T0)], [], [])
    procs = [
        gw.Proc(1, 10, 0, owner, job)
        for owner, job in (("eve", 5), ("carol", 5), ("bob", 6), ("eve", 9), ("eve", None))
    ]
    assert [p.job for p in gw.own_jobs(procs, jobs)] == [None, 5, 6, 9, None]


def test_parse_smi_survives_control_characters_in_a_process_name():
    text = SMI_XML.replace(".venv/bin/python", "a\x01\x1b[2J\ufffeb")
    assert gw.parse_smi(text)[0].procs[1] == (3365961, 12320, "a??[2J?b", "C")


def guarantees(path, kept):
    w = types.SimpleNamespace(a=types.SimpleNamespace(guarantees=str(path)), guarantees=(None, kept))
    return lambda: gw.Watchdog.read_guarantees(w)


def test_unusable_guarantees_keep_the_last_ones(tmp_path):
    kept = (frozenset({3}), {4: 5})
    path = tmp_path / "guarantees.json"
    read = guarantees(path, kept)
    for text in (
        "[" * 200000,
        '{"protected": [], "limits": {"\u00b2": 1}}',
        '{"protected": [true], "limits": {}}',
        " " * (gw.GUARANTEES_MAX_BYTES + 1),
    ):
        path.write_text(text)
        assert read() == kept, text[:40]
    path.unlink()
    os.mkfifo(path)
    assert read() == kept
    path.unlink()
    (tmp_path / "real").write_text('{"protected": [], "limits": {}}')
    path.symlink_to(tmp_path / "real")
    assert read() == kept
    path.unlink()
    path.write_text('{"protected": [8], "limits": {"9": 1024}}')
    assert read() == (frozenset({8}), {9: 1024})
    path.unlink()
    assert read() == (frozenset(), {})


def test_a_pid_born_after_the_gpu_poll_is_left_out():
    w = types.SimpleNamespace(sm={})
    gpu = types.SimpleNamespace(index=0, procs=[(os.getpid(), 100, "python", "C")])
    now = time.clock_gettime(time.CLOCK_BOOTTIME)
    for polled, found in ((now, 1), (1.0, 0)):
        fds = {}
        assert len(gw.Watchdog.read_procs(w, gpu, fds, {}, polled)) == found
        for fd in fds.values():
            os.close(fd)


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
