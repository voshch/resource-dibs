"""Tests for bin/dibs against a real API fixture on a unix socket.

Run with `python3 test/cli.py` or pytest.
"""

import contextlib
import datetime
import http.server
import importlib.machinery
import importlib.util
import inspect
import io
import json
import os
import pathlib
import pwd
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = str(ROOT / "bin/dibs")
SERVER = str(ROOT / "sbin/dibs-dashboard")
EXAMPLE_CONF = str(ROOT / "examples/client.json")
NO_CONF = "/nonexistent/dibs/client.json"
VERBS = (
    "claim",
    "book",
    "bookings",
    "cancel",
    "modify",
    "history",
    "wait",
    "env",
    "approve",
    "protected",
    "deny",
    "maint",
)
MAINT_ACTIONS = ("list", "add", "change", "cancel", "end")
UUID0 = "GPU-0c1d2e3f-4a5b-6c7d-8e9f-0a1b2c3d4e5f"
UUID1 = "GPU-9f8e7d6c-5b4a-3c2d-1e0f-a9b8c7d6e5f4"


def load(name, path):
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ag = load("dibs_cli", SCRIPT)


def sample_state(now):
    return {
        "ts": now,
        "host": "box1",
        "stale": False,
        "hold": None,
        "pressure": True,
        "cards": [
            {
                "index": 0,
                "uuid": UUID0,
                "name": "NVIDIA RTX PRO 6000 Blackwell Max-Q Workstation Edition",
                "total_mib": 97887,
                "used_mib": 82288,
                "pool_mib": 90112,
                "unreserved_mib": 22111,
                "system_mib": 0,
                "fair_share_mib": 7370,
                "pressure": True,
                "hold": None,
                "users": {
                    "carol": {
                        "used_mib": 40000,
                        "booking_mib": 0,
                        "claim_mib": 0,
                        "unreserved_mib": 40000,
                        "fair_share_mib": 7370,
                        "allowance_mib": 7370,
                        "active": True,
                        "last_seen": now,
                        "victim": {"deadline": now + 300, "reason": "claim 123"},
                        "procs": [
                            {
                                "pid": 3365961,
                                "mib": 12318,
                                "sm": 0,
                                "job": None,
                                "where": "outside",
                                "name": ".venv/bin/python",
                            },
                            {"pid": 3365962, "mib": 27682, "sm": 6, "job": None, "where": "outside", "name": "python"},
                        ],
                    },
                    "alice": {
                        "used_mib": 12288,
                        "booking_mib": 0,
                        "claim_mib": 12288,
                        "unreserved_mib": 0,
                        "fair_share_mib": 7370,
                        "allowance_mib": 42186,
                        "active": True,
                        "last_seen": now,
                        "victim": None,
                        "procs": [
                            {"pid": 4000001, "mib": 12288, "sm": 40, "job": 123, "where": "claim", "name": "python"}
                        ],
                    },
                    "bob": {
                        "used_mib": 30000,
                        "booking_mib": 30000,
                        "claim_mib": 0,
                        "unreserved_mib": 0,
                        "fair_share_mib": 7370,
                        "allowance_mib": 7370,
                        "active": True,
                        "last_seen": now,
                        "victim": None,
                        "procs": [
                            {"pid": 4000002, "mib": 30000, "sm": 90, "job": 124, "where": "booking", "name": "python"}
                        ],
                    },
                    "idleuser": {
                        "used_mib": 0,
                        "booking_mib": 0,
                        "claim_mib": 0,
                        "unreserved_mib": 0,
                        "fair_share_mib": 7370,
                        "allowance_mib": 7370,
                        "active": False,
                        "last_seen": now - 3600,
                        "victim": None,
                        "procs": [],
                    },
                },
            }
        ],
        "claims": [
            {
                "id": 123,
                "user": "alice",
                "request_mib": 40960,
                "grant_mib": 34816,
                "state": "waiting",
                "first_seen": now - 60,
                "active_at": now + 240,
                "end": now + 3 * 3600,
                "card": 0,
            }
        ],
        "bookings": [
            {
                "id": 124,
                "user": "bob",
                "shards": 40,
                "state": "running",
                "start": now - 3600,
                "end": now + 3 * 3600,
                "active": True,
                "guarantee_mib": 32768,
                "card": 0,
            },
            {
                "id": 126,
                "user": "bob",
                "shards": 20,
                "state": "approved",
                "start": now + 2 * 86400,
                "end": now + 2 * 86400 + 4 * 3600,
                "active": False,
                "card": 0,
            },
        ],
        "pending_kills": [
            {
                "user": "carol",
                "pid": 3365961,
                "mib": 12318,
                "term_at": now + 300,
                "kill_at": now + 315,
                "reason": "claim 123",
                "card": 0,
            }
        ],
        "warned_bookings": [],
        "me": {"user": "alice", "admin": True, "claim_waste": 0.02, "claim_max_s": 9900},
    }


def two_cards(now):
    """The sample state with a second, smaller card where alice runs active claim 127."""
    state = sample_state(now)
    state["cards"].append(
        {
            "index": 1,
            "uuid": UUID1,
            "name": "NVIDIA GeForce RTX 2080 Ti",
            "total_mib": 11264,
            "used_mib": 4096,
            "pool_mib": 10240,
            "unreserved_mib": 6144,
            "system_mib": 0,
            "fair_share_mib": 6144,
            "pressure": False,
            "hold": None,
            "users": {
                "alice": {
                    "used_mib": 4096,
                    "booking_mib": 0,
                    "claim_mib": 4096,
                    "unreserved_mib": 0,
                    "fair_share_mib": 6144,
                    "allowance_mib": 10240,
                    "active": True,
                    "last_seen": now,
                    "victim": None,
                    "procs": [{"pid": 4000003, "mib": 4096, "sm": 10, "job": 127, "where": "claim", "name": "python"}],
                }
            },
        }
    )
    state["claims"].append(
        {
            "id": 127,
            "user": "alice",
            "request_mib": 4096,
            "grant_mib": 4096,
            "state": "active",
            "first_seen": now - 120,
            "active_at": None,
            "end": now + 3600,
            "card": 1,
        }
    )
    return state


def item(
    id_,
    user,
    kind,
    request_gb,
    state,
    start,
    end,
    grant_gb=None,
    note=None,
    has_command=False,
    mine=False,
    protect=None,
    protected=False,
    card=0,
):
    return {
        "id": id_,
        "user": user,
        "kind": kind,
        "request_gb": request_gb,
        "grant_gb": grant_gb,
        "state": state,
        "start": start,
        "end": end,
        "note": note,
        "has_command": has_command,
        "protect": protect,
        "protected": protected,
        "mine": mine,
        "card": card,
    }


def sample_items(now):
    return [
        item(126, "bob", "booking", 20, "approved", now + 2 * 86400, now + 2 * 86400 + 4 * 3600, note="ablation sweep"),
        item(123, "alice", "claim", 40, "waiting", now - 60, now + 3 * 3600, grant_gb=34, mine=True),
        item(
            125,
            "bob",
            "booking",
            40,
            "pending",
            now + 86400,
            now + 86400 + 3 * 3600,
            note="thesis runs",
            has_command=True,
        ),
        item(
            124,
            "bob",
            "booking",
            40,
            "running",
            now - 3600,
            now + 3 * 3600,
            grant_gb=40,
            note="long training run for the paper deadline next week",
        ),
    ]


def sample_history(now):
    row = {
        "job_id": 110,
        "user": "bob",
        "kind": "booking",
        "request_mib": 40960,
        "note": "sweep",
        "command": None,
        "submitted": now - 5 * 86400,
        "start": now - 4 * 86400,
        "end": now - 4 * 86400 + 26 * 3600,
        "state": "done",
        "grant_min_mib": 40960,
        "grant_avg_mib": 40960,
        "used_avg_mib": 30000,
        "usage_pct": 73,
        "idle_pct": 12,
        "sm_idle_pct": 20,
        "polls": 9000,
        "protect": None,
        "protected": False,
        "card": 0,
    }
    claim = dict(
        row,
        job_id=111,
        kind="claim",
        user="alice",
        request_mib=10240,
        note=None,
        start=now - 3 * 86400,
        end=now - 3 * 86400 + 5400,
        state="cancelled",
        usage_pct=None,
        idle_pct=None,
        sm_idle_pct=None,
    )
    totals = [
        {"user": "bob", "claims": 0, "booked_gb_hours": 1040.0, "idle_gb_hours": 124.8, "unreserved_gb_hours": 33.25},
        {"user": "alice", "claims": 1, "booked_gb_hours": 0.0, "idle_gb_hours": 0.0, "unreserved_gb_hours": 2.5},
    ]
    return {"items": [claim, row], "totals": totals}


def maint_window(id_, state, start, end, reason, actor="alice", ended_by=None):
    return {
        "id": id_,
        "start": int(start),
        "end": int(end),
        "reason": reason,
        "actor": actor,
        "created": int(start) - 86400,
        "state": state,
        "ended_by": ended_by,
    }


def maint_conflict(id_, kind, action, start, end, user="bob"):
    return {
        "id": id_,
        "user": user,
        "kind": kind,
        "state": "approved",
        "start": int(start),
        "end": int(end),
        "request_gb": 20,
        "action": action,
    }


SBATCH = """\
#!{python}
import json, pathlib, sys, time
here = pathlib.Path(sys.argv[0]).parent
with open(here / "sbatch.log", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
mode, job_id = (here / "sbatch.job").read_text().split()
if mode == "fail":
    sys.stderr.write("sbatch: error: Batch job submission failed: Invalid qos specification\\n")
    sys.exit(1)
if mode == "slow":
    time.sleep(2)
print(job_id + (";box1" if mode == "cluster" else ""))
"""


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], BrokenPipeError):
            super().handle_error(request, client_address)


class Fixture:
    """Stdlib HTTP server on a unix socket answering the spec's endpoints and recording requests."""

    def __init__(self, tmp, polls_until_active=1):
        self.path = os.path.join(str(tmp), "api.sock")
        self.sbatch = os.path.join(str(tmp), "sbatch")
        self.sbatch_log = os.path.join(str(tmp), "sbatch.log")
        self.sbatch_job = os.path.join(str(tmp), "sbatch.job")
        pathlib.Path(self.sbatch).write_text(SBATCH.format(python=sys.executable))
        os.chmod(self.sbatch, 0o755)
        self.env = dict(os.environ, DIBS_SOCKET=self.path, DIBS_SBATCH=self.sbatch, DIBS_CLIENT_CONF=NO_CONF)
        self.sbatch_mode = "ok"
        self.place = 0
        self.plan_extra = {}
        self.planned = {}
        self.register_status = None
        self.register_delay = 0.0
        self.register_started = threading.Event()
        self.state_failures = 0
        self.unlisted_reads = 0
        self.now = time.time()
        self.state = sample_state(self.now)
        self.items = sample_items(self.now)
        self.requests = []
        self.polls = {}
        self.polls_until_active = polls_until_active
        self.next_id = 200
        self.windows = []
        self.maint_conflicts = []
        self.maint_failed = []
        self.lock = threading.Lock()
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def address_string(self):
                return "unix"

            def do_GET(self):
                self.route("GET")

            def do_POST(self):
                self.route("POST")

            def do_DELETE(self):
                self.route("DELETE")

            def route(self, method):
                url = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                if url.path == "/api/v1/registrations" and fixture.register_delay:
                    fixture.register_started.set()
                    time.sleep(fixture.register_delay)
                with fixture.lock:
                    fixture.requests.append(
                        {
                            "method": method,
                            "path": url.path,
                            "query": dict(urllib.parse.parse_qsl(url.query)),
                            "body": body,
                        }
                    )
                    status, payload = fixture.answer(method, url.path, body, fixture.requests[-1]["query"])
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = UnixServer(self.path, Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def run(self, *args, env=None, **kw):
        return run_cli(self.path, *args, env=dict(env or {}, DIBS_SBATCH=self.sbatch), **kw)

    def find(self, method, path):
        return [r for r in self.requests if r["method"] == method and r["path"] == path]

    def sbatch_calls(self):
        if not os.path.exists(self.sbatch_log):
            return []
        return [json.loads(line) for line in pathlib.Path(self.sbatch_log).read_text().splitlines()]

    def current_state(self):
        for c in self.state["claims"]:
            if c["id"] >= 200:
                n = self.polls.get(c["id"], 0)
                self.polls[c["id"]] = n + 1
                if n >= self.polls_until_active:
                    c["state"] = "active"
                    c["grant_mib"] = c["request_mib"]
        return self.state

    def plan(self, kind, body):
        if body.get("plan") is not True:
            return 400, {"error": "this fixture only answers plan requests"}
        if body["gb"] > 88:
            return 409, {"error": f"{body['gb']} GB is more than the pool of 88 GB, book at most 88"}
        job_id = self.next_id
        self.next_id += 1
        self.planned[job_id] = (kind, body)
        pathlib.Path(self.sbatch_job).write_text(f"{self.sbatch_mode} {job_id}")
        now = time.time()
        ahead = int(datetime.datetime.fromisoformat(body["from"]).timestamp() - now) if "from" in body else 0
        cores = {k: body.get(k, 0) for k in ("cpus", "mem_gb")} if ("cpus" in body and "command" not in body) else {}
        plan = {
            **cores,
            "gb": body["gb"],
            "minutes": -(-ag.parse_dur(body["for"]) // 60),
            "begin_s": ahead if ahead >= 1 else None,
        }
        return 200, dict(plan, **self.plan_extra)

    def register(self, body):
        if self.register_status:
            return self.register_status, {"error": "database is down"}
        kind, plan = self.planned[body["id"]]
        start = datetime.datetime.fromisoformat(plan["from"]).timestamp() if "from" in plan else self.now
        end = start + ag.parse_dur(plan["for"])
        state = "waiting" if kind == "claim" else "pending"
        if kind == "claim" and "command" not in body:
            self.state["claims"].append(
                {
                    "id": body["id"],
                    "user": "alice",
                    "request_mib": plan["gb"] * 1024,
                    "grant_mib": 1024,
                    "state": "waiting",
                    "first_seen": self.now,
                    "active_at": self.now + 300,
                    "end": end,
                    "card": self.place,
                }
            )
        registered = item(
            body["id"],
            "alice",
            kind,
            plan["gb"],
            state,
            start,
            end,
            note=body.get("note"),
            has_command="command" in body,
            mine=True,
            protect=body.get("protect"),
            card=self.place,
        )
        if "cpus" in plan and "command" not in body:
            registered["cores"] = dict(CORES, cpu_list=ONE_CPU)
        self.items.append(registered)
        return 201, registered

    def maint_preview(self, id_, body):
        old = next((w for w in self.windows if w["id"] == id_), None)
        if "from" not in body:
            start = old["start"]
        elif body["from"] == "now":
            start = int(time.time())
        else:
            start = int(datetime.datetime.fromisoformat(body["from"]).timestamp())
        length = ag.parse_dur(body["for"]) if "for" in body else old["end"] - old["start"]
        reason = body.get("reason", old["reason"] if old else "")
        state = "active" if start <= time.time() else "scheduled"
        return maint_window(id_, state, start, start + length, reason)

    def maint_write(self, id_, body):
        if body.get("plan") is True:
            window = dict(self.maint_preview(id_, body), id=id_)
            return 200, {"window": window, "conflicts": self.maint_conflicts}
        if self.maint_conflicts and body.get("cancel_overlapping") is not True:
            return 409, {"error": "maintenance runs into 1 claim or booking, repeat with cancel_overlapping"}
        window = self.maint_preview(id_ or self.next_id, body)
        self.windows = [w for w in self.windows if w["id"] != window["id"]] + [window]
        out = {"window": window, "conflicts": self.maint_conflicts}
        if self.maint_failed:
            out["failed"] = self.maint_failed
        return (200 if id_ else 201), out

    def maint_delete(self, id_, expect):
        found = [w for w in self.windows if w["id"] == id_]
        if not found:
            return 404, {"error": f"no maintenance window {id_}"}
        if expect and found[0]["state"] != expect:
            return 409, {"error": f"maintenance {id_} is {found[0]['state']}, not {expect}"}
        self.windows.remove(found[0])
        ended = dict(
            found[0],
            state="cancelled" if found[0]["state"] == "scheduled" else "done",
            end=int(time.time()) if found[0]["state"] == "active" else found[0]["end"],
        )
        return 200, {"window": ended}

    def answer(self, method, path, body, query=None):
        api = "/api/v1"
        if method == "GET" and path == api + "/maintenance":
            return 200, {"windows": self.windows}
        if method == "POST" and path == api + "/admin/maintenance":
            return self.maint_write(None, body)
        m = re.fullmatch(api + r"/admin/maintenance/(\d+)", path)
        if m and method == "POST":
            return self.maint_write(int(m.group(1)), body)
        if m and method == "DELETE":
            return self.maint_delete(int(m.group(1)), (query or {}).get("expect"))
        if method == "GET" and path == api + "/state":
            if self.state_failures:
                self.state_failures -= 1
                return 503, {"error": "state.json is 90 s old"}
            return 200, self.current_state()
        if method == "GET" and path == api + "/bookings":
            if self.unlisted_reads:
                self.unlisted_reads -= 1
                hidden = [dict(i, cores=dict(i["cores"], cpu_list=None)) if i.get("cores") else i for i in self.items]
                return 200, {"items": hidden}
            return 200, {"items": self.items}
        if method == "GET" and path == api + "/admin/pending":
            return 200, {"items": [i for i in self.items if i["state"] == "pending"]}
        if method == "GET" and path == api + "/history":
            return 200, sample_history(self.now)
        if method == "POST" and path == api + "/claims":
            return self.plan("claim", body)
        if method == "POST" and path == api + "/bookings":
            return self.plan("booking", body)
        if method == "POST" and path == api + "/registrations":
            return self.register(body)
        m = re.fullmatch(api + r"/(claims|bookings)/(\d+)", path)
        if method == "DELETE" and m:
            job_id = int(m.group(2))
            claims = [c for c in self.state["claims"] if c["id"] == job_id]
            if m.group(1) == "claims" and (claims or self.planned.get(job_id, ("",))[0] == "claim"):
                if claims:
                    self.state["claims"].remove(claims[0])
                return 200, {"id": job_id, "state": "cancelled"}
            if m.group(1) == "bookings" and any(i["id"] == job_id and i["kind"] == "booking" for i in self.items):
                return 200, {"id": job_id, "state": "cancelled"}
            return 404, {"error": f"no {m.group(1)[:-1]} {job_id} of yours, dibs bookings lists them"}
        if method == "POST" and m:
            job_id, kind = int(m.group(2)), m.group(1)[:-1]
            found = [i for i in self.items if i["id"] == job_id and i["kind"] == kind]
            if not found:
                return 404, {"error": f"no {kind} {job_id} in the queue, GET /api/v1/bookings lists them"}
            if kind == "booking" and body.get("gb", 0) > found[0]["request_gb"]:
                return 409, {
                    "error": f"booking {job_id} holds {found[0]['request_gb']} GB, a booking can only "
                    "get smaller, book again for more memory"
                }
            return 200, dict(found[0], request_gb=body.get("gb", found[0]["request_gb"]))
        m = re.fullmatch(api + r"/admin/bookings/(\d+)/(approve|deny)", path)
        if method == "POST" and m:
            job_id = int(m.group(1))
            found = [i for i in self.items if i["id"] == job_id and i["state"] == "pending"]
            if not found:
                return 404, {"error": f"booking {job_id} is not pending"}
            if m.group(2) == "approve":
                if body.get("protected") and not found[0]["protect"]:
                    return 409, {
                        "error": f"booking {job_id} did not ask for protection from VRAM slashing, "
                        'approve it without "protected"'
                    }
                return 200, dict(found[0], state="approved", protected=body.get("protected") is True)
            return 200, {"id": job_id, "state": "denied"}
        return 404, {"error": f"unknown endpoint {method} {path}"}


@contextlib.contextmanager
def fixture(tmp, **kw):
    fx = Fixture(tmp, **kw)
    try:
        yield fx
    finally:
        fx.close()


def run_cli(sock, *args, cwd=None, env=None, timeout=60):
    full_env = dict(os.environ, DIBS_SOCKET=sock, DIBS_CLIENT_CONF=NO_CONF, **(env or {}))
    return subprocess.run(
        [sys.executable, SCRIPT, *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=full_env,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
    )


def parse_error(argv, **kw):
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            ag.parse(argv, **kw)
        except SystemExit as e:
            return e.code, err.getvalue()
    raise AssertionError(f"{argv} parsed without error")


PROCLESS = ["--cpus-per-task=1", "--mem=100M", "--output=/dev/null", "--export=NONE", "--wrap=exec sleep infinity"]
HOME = pwd.getpwuid(os.getuid()).pw_dir
ISO_OFFSET_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d")


def local_ts(*fields):
    return datetime.datetime(*fields).timestamp()


def test_parse_dur_accepts_spec_formats():
    assert ag.parse_dur("90m") == 5400
    assert ag.parse_dur("3h") == 10800
    assert ag.parse_dur("1d") == 86400
    assert ag.parse_dur("1d12h") == 129600
    assert ag.parse_dur("01:30:00") == 5400
    assert ag.parse_dur("1-02:00:00") == 93600


def test_parse_dur_rejects_other_text():
    for bad in ("", "abc", "0m", "1:61:00", "3 h", "1x", "-3h", "00:00:00"):
        try:
            ag.parse_dur(bad)
        except ValueError as e:
            assert "90m, 3h, 1d, 1d12h, HH:MM:SS or D-HH:MM:SS" in str(e)
        else:
            raise AssertionError(f"{bad!r} accepted")


def test_parse_when_forms():
    now = local_ts(2026, 10, 5, 15, 30)
    assert ag.parse_when("now", now) == now
    assert ag.parse_when("now+2h", now) == now + 7200
    assert ag.parse_when("16:00", now) == local_ts(2026, 10, 5, 16, 0)
    assert ag.parse_when("14:00", now) == local_ts(2026, 10, 6, 14, 0)
    assert ag.parse_when("tomorrow 09:00", now) == local_ts(2026, 10, 6, 9, 0)
    assert ag.parse_when("2026-10-06T14:00", now) == local_ts(2026, 10, 6, 14, 0)
    assert ag.parse_when("2026-10-06T14:00:30", now) == local_ts(2026, 10, 6, 14, 0, 30)
    utc = datetime.datetime(2026, 10, 6, 6, 0, tzinfo=datetime.timezone.utc).timestamp()
    assert ag.parse_when("2026-10-06T14:00+08:00", now) == utc


def test_parse_when_rejects_other_text():
    for bad in ("later", "25:00", "tomorrow", "now+soon", "06.10.2026 14:00"):
        try:
            ag.parse_when(bad, time.time())
        except ValueError as e:
            assert "tomorrow 09:00" in str(e)
        else:
            raise AssertionError(f"{bad!r} accepted")


def test_fmt_time_is_local_weekday_day_month_clock():
    assert ag.fmt_time(local_ts(2026, 10, 6, 14, 0)) == "Tue 06 Oct 14:00"
    assert ag.fmt_time(local_ts(2026, 10, 5, 9, 5)) == "Mon 05 Oct 09:05"
    assert ag.fmt_time(None) == "?"


def test_fmt_dur_shapes():
    assert ag.fmt_dur(45 * 60) == "45m"
    assert ag.fmt_dur(3 * 3600) == "3h"
    assert ag.fmt_dur(2 * 3600 + 30 * 60) == "2h 30m"
    assert ag.fmt_dur(86400) == "1d"
    assert ag.fmt_dur(26 * 3600 + 20 * 60) == "1d 2h"
    assert ag.fmt_dur(3 * 3600 - 10) == "3h"
    assert ag.fmt_dur(-5) == "0m"


def test_fmt_rel_future_past_and_now():
    assert ag.fmt_rel(1000 + 300, 1000) == "in 5m"
    assert ag.fmt_rel(1000 - 7200, 1000) == "2h ago"
    assert ag.fmt_rel(1010, 1000) == "now"


def test_table_aligns_columns():
    lines = ag.table(["ID", "USER", "GB"], [[1, "ab", "4.0"], [123, "longname", "40.0"]], right={0, 2})
    assert lines == [" ID  USER        GB", "  1  ab         4.0", "123  longname  40.0"]


def test_render_usage_keeps_old_table_look():
    state = sample_state(time.time())
    lines = ag.render_usage(state, state["cards"][0])
    assert lines[0] == "GPU 80.4 of 96 GB used (84%) on box1"
    assert lines[1] == (
        "pool 88.0 GB for claims and bookings: 74.0 GB claimed or booked, 39.1 GB in use is not claimed"
    )
    assert lines[2].startswith("under pressure")
    header = lines.index(f"{'USER':<14}{'MEMORY':>10}  {'PROCS':>5}  CONTEXT")
    assert lines[header + 1] == f"{'carol':<14}{'39.1':>8}G  {2:>5}  unreserved 39.1G, over fair share"
    assert lines[header + 2] == f"{'bob':<14}{'29.3':>8}G  {1:>5}  booking 29.3G, in job 124"
    assert lines[header + 3] == f"{'alice':<14}{'12.0':>8}G  {1:>5}  claim 12.0G, in job 123"
    assert not any("idleuser" in line for line in lines)


def test_render_usage_empty_card_and_system_row():
    state = sample_state(time.time())
    card = state["cards"][0]
    for u in card["users"].values():
        u["used_mib"] = 0
    card["pressure"] = False
    assert ag.render_usage(state, card)[-1] == "nobody is using it"
    card["system_mib"] = 512
    assert ag.render_usage(state, card)[-1].startswith(f"{'(system)':<14}{'0.5':>8}G")


def test_render_you_without_deadline():
    now = time.time()
    state = sample_state(now)
    lines = ag.render_you(state, state["cards"][0], now)
    assert lines == ["you (alice): limit 34.0 GB claimed, 12.0 GB in use: 12.0 GB claimed"]


def test_render_you_shows_deadline_and_pending_kill():
    now = local_ts(2026, 10, 6, 14, 0)
    state = sample_state(now)
    state["me"] = {"user": "carol", "admin": False}
    lines = ag.render_you(state, state["cards"][0], now)
    assert lines[0] == "you (carol): nothing claimed, 39.1 GB in use: 7.2 GB not claimed, 31.9 GB excess"
    assert lines[1] == (
        "  31.9 GB over your share (claim 123): free it by Tue 06 Oct 14:05 (in 5m), "
        "or processes outside claims and bookings get killed, largest first"
    )
    assert lines[2] == "  pid 3365961 (12.0 GB) gets SIGTERM Tue 06 Oct 14:05 (in 5m)"


def test_render_you_colors_the_three_kinds_of_use():
    now = time.time()
    state = sample_state(now)
    alice = state["cards"][0]["users"]["alice"]
    alice.update(used_mib=51200, claim_mib=34816, unreserved_mib=16384)
    assert ag.render_you(state, state["cards"][0], now, color=True) == [
        "you (alice): limit 34.0 GB claimed, 50.0 GB in use: \033[32m34.0 GB claimed\033[0m, "
        "\033[33m7.2 GB not claimed\033[0m, \033[31m8.8 GB excess\033[0m"
    ]


def test_render_you_unknown_user_has_nothing():
    now = time.time()
    state = sample_state(now)
    state["me"] = {"user": "newcomer", "admin": False}
    assert ag.render_you(state, state["cards"][0], now) == ["you (newcomer): nothing claimed, nothing in use"]


def test_render_running_lists_claims_and_running_bookings():
    now = local_ts(2026, 10, 6, 14, 0)
    lines = ag.render_running(sample_state(now), now)
    assert lines[0] == "running claims and bookings"
    assert re.match(r" ID\s+KIND\s+USER\s+GB GRANT / REQUEST\s+STATE\s+ENDS$", lines[1])
    assert re.match(
        r"123\s+claim\s+alice\s+34\.0 / 40\.0\s+waiting, active by 14:04\s+"
        r"Tue 06 Oct 17:00 \(in 3h\)$",
        lines[2],
    )
    assert re.match(r"124\s+booking\s+bob\s+32\.0 / 40\.0\s+active\s+Tue 06 Oct 17:00", lines[3])
    assert len(lines) == 4
    empty = sample_state(now)
    empty["claims"], empty["bookings"] = [], []
    assert ag.render_running(empty, now) == ["running claims and bookings: none"]


def test_render_next_sorts_and_limits_to_five():
    now = local_ts(2026, 10, 6, 14, 0)
    items = sample_items(now) + [
        item(300 + k, "u%d" % k, "booking", 8, "pending", now + (3 + k) * 86400, now + (3 + k) * 86400 + 3600)
        for k in range(5)
    ]
    lines = ag.render_next(items)
    assert lines[0] == "next bookings"
    assert re.match(r" ID\s+USER\s+GB\s+STATE\s+FROM\s+FOR\s+NOTE$", lines[1])
    assert re.match(r"125\s+bob\s+40\.0\s+pending\s+Wed 07 Oct 14:00\s+3h\s+thesis runs$", lines[2])
    assert re.match(r"126\s+bob\s+20\.0\s+approved\s+Thu 08 Oct 14:00\s+4h\s+ablation sweep$", lines[3])
    assert [line.split()[0] for line in lines[2:]] == ["125", "126", "300", "301", "302"]
    assert ag.render_next([]) == ["next bookings: none"]


def test_render_bookings_running_first_with_grants():
    now = local_ts(2026, 10, 6, 14, 0)
    lines = ag.render_bookings(sample_items(now))
    assert re.match(r" ID\s+KIND\s+USER\s+GB\s+STATE\s+FROM\s+UNTIL\s+NOTE$", lines[0])
    assert [line.split()[0] for line in lines[1:]] == ["124", "123", "125", "126"]
    assert re.search(
        r"124\s+booking\s+bob\s+40\.0 / 40\.0\s+running\s+Tue 06 Oct 13:00\s+"
        r"Tue 06 Oct 17:00\s+long training run for the paper deadl\.\.\.$",
        lines[1],
    )
    assert "alice (you)" in lines[2] and "34.0 / 40.0" in lines[2]
    assert lines[3].endswith("batch job  thesis runs")
    assert ag.render_bookings([]) == ["no claims or bookings, running or upcoming"]


def test_render_history_rows_and_totals():
    now = local_ts(2026, 10, 6, 14, 0)
    lines = ag.render_history(sample_history(now))
    assert re.match(r" ID\s+KIND\s+USER\s+GB\s+STATE\s+START\s+LENGTH\s+USAGE\s+IDLE\s+SM IDLE\s+NOTE$", lines[0])
    assert re.match(
        r"110\s+booking\s+bob\s+40\.0\s+done\s+Fri 02 Oct 14:00\s+1d 2h\s+73%\s+12%\s+20%\s+sweep$", lines[1]
    )
    assert re.match(r"111\s+claim\s+alice\s+10\.0\s+cancelled\s+Sat 03 Oct 14:00\s+1h 30m\s+-\s+-\s+-$", lines[2])
    assert lines[3] == ""
    assert re.match(r"USER\s+CLAIMS\s+BOOKED GB-H\s+IDLE GB-H\s+UNRESERVED GB-H$", lines[4])
    assert re.match(r"bob\s+0\s+1040\.0\s+124\.8\s+33\.2$", lines[5])
    assert re.match(r"alice\s+1\s+0\.0\s+0\.0\s+2\.5$", lines[6])
    assert ag.render_history({"items": [], "totals": []}) == ["no claims or bookings in that time"]


def test_protection_shows_in_states_and_notes():
    now = local_ts(2026, 10, 6, 14, 0)
    asked = item(
        125, "bob", "booking", 40, "pending", now + 86400, now + 90000, note="thesis runs", protect="loads data for 2 h"
    )
    granted = item(
        126,
        "bob",
        "booking",
        20,
        "approved",
        now + 2 * 86400,
        now + 2 * 86400 + 3600,
        note="sweep",
        protect="ramps up",
        protected=True,
    )
    refused = dict(granted, id=127, start=now + 3 * 86400, end=now + 3 * 86400 + 3600, protected=False)
    assert [ag.state_of(i) for i in (asked, granted, refused)] == [
        "pending, protect asked",
        "approved, protected",
        "approved",
    ]
    nxt = ag.render_next([asked, granted, refused])
    assert re.match(r"125\s+bob\s+40\.0\s+pending, protect asked\s+Wed 07 Oct 14:00\s+1h\s+thesis runs$", nxt[2])
    assert re.match(r"126\s+bob\s+20\.0\s+approved, protected\s+Thu 08 Oct 14:00", nxt[3])
    assert re.match(r"127\s+bob\s+20\.0\s+approved\s+Fri 09 Oct 14:00", nxt[4])
    rows = ag.render_bookings([asked, granted, refused])
    assert rows[1].endswith("thesis runs  protect: loads data for 2 h") and "pending, protect asked" in rows[1]
    assert rows[2].endswith("  sweep") and "approved, protected" in rows[2]
    assert rows[3].endswith("  sweep") and "protected" not in rows[3]
    assert ag.describe(granted).endswith("(1h), approved, protected")
    history = sample_history(now)
    history["items"][1]["protected"] = True
    assert re.match(r"110\s+booking\s+bob\s+40\.0\s+done, protected\s+Fri 02 Oct", ag.render_history(history)[1])


def test_describe_item_with_partial_grant():
    now = local_ts(2026, 10, 6, 14, 0)
    it = item(123, "alice", "claim", 40, "waiting", now, now + 3 * 3600, grant_gb=34)
    assert ag.describe(it) == (
        "claim 123 (alice): 40.0 GB (34.0 GB granted now) from Tue 06 Oct 14:00 until Tue 06 Oct 17:00 (3h), waiting"
    )


def test_parse_claim_forms():
    args, cmd = ag.parse(["claim", "4", "--for", "10m"])
    assert (args.verb, args.gb, args.duration, args.start, args.detach, cmd) == ("claim", 4, "10m", None, False, [])
    args, cmd = ag.parse(["claim", "20", "--for", "3h", "--from", "now+1h", "--", "python", "t.py", "--", "x"])
    assert args.start == "now+1h" and cmd == ["python", "t.py", "--", "x"]
    args, cmd = ag.parse(["claim", "20", "--for", "12h", "--detach", "--cpus", "8", "--mem", "16", "--", "run"])
    assert (args.detach, args.cpus, args.mem, cmd) == (True, 8, 16, ["run"])


def test_parse_book_and_admin_forms():
    args, cmd = ag.parse(["book", "40", "--for", "3h", "--from", "tomorrow 09:00", "--note", "x"])
    assert (args.gb, args.duration, args.start, args.note, cmd) == (40, "3h", "tomorrow 09:00", "x", [])
    args, _ = ag.parse(["book", "40", "--for", "3h", "--from", "now+2d"], interactive=True)
    assert args.note is None
    assert ag.parse(["approve", "12", "--reason", "ok"])[0].reason == "ok"
    args, _ = ag.parse(["protected", "12", "--reason", "ramps up"])
    assert (args.verb, args.id, args.reason) == ("protected", 12, "ramps up")
    assert ag.parse(["protected", "12"])[0].reason is None
    args, _ = ag.parse(["book", "40", "--for", "3h", "--from", "now+2d", "--note", "x", "--protect", "loads data"])
    assert args.protect == "loads data"
    assert ag.parse(["book", "40", "--for", "3h", "--from", "now+2d", "--note", "x"])[0].protect is None
    assert ag.parse(["deny", "12", "too", "long"])[0].reason == ["too", "long"]
    assert ag.parse(["cancel", "7"])[0].id == 7
    assert ag.parse(["wait", "7"])[0].id == 7
    args, _ = ag.parse(["history", "--user", "bob", "--since", "7d"])
    assert (args.user, args.since) == ("bob", "7d")
    args, _ = ag.parse([])
    assert args.verb is None


def test_api_socket_flag_and_env():
    args, _ = ag.parse(["--api-socket", "/tmp/a.sock", "bookings"])
    assert ag.socket_path(args, {}) == "/tmp/a.sock"
    args, _ = ag.parse(["bookings", "--api-socket", "/tmp/b.sock"])
    assert ag.socket_path(args, {}) == "/tmp/b.sock"
    assert ag.socket_path(args, {"socket": "/tmp/c.sock"}) == "/tmp/b.sock"


def conf_run(tmp_path, conf, *args, env=None, name=None):
    path = tmp_path / "client.json"
    path.write_text(conf if isinstance(conf, str) else json.dumps(conf))
    full_env = {k: v for k, v in os.environ.items() if k not in ("DIBS_SOCKET", "DIBS_SBATCH")}
    full_env.update(DIBS_CLIENT_CONF=str(path), **(env or {}))
    script = SCRIPT
    if name:
        script = str(tmp_path / name)
        if not os.path.islink(script):
            os.symlink(SCRIPT, script)
    return subprocess.run(
        [sys.executable, script, *args],
        capture_output=True,
        text=True,
        env=full_env,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )


def test_socket_precedence_flag_env_client_json_default(tmp_path):
    flag, env, conf = (str(tmp_path / f"{n}.sock") for n in ("flag", "env", "conf"))
    out = conf_run(tmp_path, {"socket": conf}, "--api-socket", flag, env={"DIBS_SOCKET": env})
    assert out.returncode == 1 and f"({flag}: " in out.stderr, out.stderr
    out = conf_run(tmp_path, {"socket": conf}, env={"DIBS_SOCKET": env})
    assert out.returncode == 1 and f"({env}: " in out.stderr, out.stderr
    out = conf_run(tmp_path, {"socket": conf})
    assert out.returncode == 1 and f"({conf}: " in out.stderr, out.stderr
    out = conf_run(tmp_path, {})
    assert out.returncode == 1 and "(/run/dibs/api.sock: " in out.stderr, out.stderr


def test_missing_client_json_falls_back_to_the_default_socket(tmp_path):
    full_env = {k: v for k, v in os.environ.items() if k != "DIBS_SOCKET"}
    out = subprocess.run(
        [sys.executable, SCRIPT],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env=dict(full_env, DIBS_CLIENT_CONF=NO_CONF),
    )
    assert out.returncode == 1 and "(/run/dibs/api.sock: " in out.stderr, out.stderr


def test_example_client_json_is_accepted(tmp_path):
    full_env = {k: v for k, v in os.environ.items() if k != "DIBS_SOCKET"}
    out = subprocess.run(
        [sys.executable, SCRIPT],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env=dict(full_env, DIBS_CLIENT_CONF=EXAMPLE_CONF),
    )
    conf = json.loads(pathlib.Path(EXAMPLE_CONF).read_text())
    assert set(conf) == {"socket", "port"}
    assert out.returncode == 1 and f"({conf['socket']}: " in out.stderr, out.stderr


def test_bad_client_json_names_the_file(tmp_path):
    for text in ("{", "[]", '{"socket": 3}', '{"port": "80"}', '{"port": true}'):
        out = conf_run(tmp_path, text, "bookings")
        assert out.returncode == 1, text
        assert out.stderr.startswith("dibs: ") and str(tmp_path / "client.json") in out.stderr, out.stderr
        assert "Traceback" not in out.stderr


def test_client_json_port_sets_the_dashboard_address(tmp_path):
    with fixture(tmp_path) as fx:
        out = conf_run(tmp_path, {"port": 9123}, env={"DIBS_SOCKET": fx.path})
        assert out.returncode == 0, out.stderr
        assert out.stdout.splitlines()[-1] == "dashboard http://box1:9123/   all verbs: dibs --help"
        out = conf_run(tmp_path, {"socket": fx.path})
        assert out.returncode == 0, out.stderr
        assert out.stdout.splitlines()[0] == "GPU 80.4 of 96 GB used (84%) on box1"
        assert out.stdout.splitlines()[-1] == "dashboard http://box1:8470/   all verbs: dibs --help"


def test_name_follows_the_symlink_in_help_errors_and_job_lines(tmp_path):
    out = conf_run(tmp_path, {}, "--help", name="gpubook")
    assert out.returncode == 0 and out.stdout.startswith("gpubook - share GPU card memory")
    assert "dibs " not in out.stdout
    out = conf_run(tmp_path, {}, "cancel", "x", name="gpubook")
    assert out.returncode == 2 and out.stderr.startswith("gpubook cancel: ")
    assert "dibs " not in out.stderr
    with fixture(tmp_path) as fx:
        env = {"DIBS_SOCKET": fx.path, "DIBS_SBATCH": fx.sbatch}
        out = conf_run(
            tmp_path, {}, "claim", "4", "--for", "1h", "--detach", "--", "python3", "t.py", env=env, name="gpubook"
        )
        assert out.returncode == 0, out.stderr
        argv = fx.sbatch_calls()[0]
        assert f"--output={HOME}/gpubook-%j.log" in argv
        assert argv[-1] == "--wrap=exec bash -lc 'exec gpubook wait --exec $SLURM_JOB_ID -- python3 t.py'"
        assert "~/gpubook-200.log" in out.stdout and "next: gpubook wait 200" in out.stdout
        out = conf_run(tmp_path, {}, "maint", "add", "now", "1h", "x y", env=env, name="gpubook")
        assert "dibs " not in out.stdout + out.stderr
        out = conf_run(tmp_path, {}, "bookings", env={"DIBS_SOCKET": str(tmp_path / "none.sock")}, name="gpubook")
        assert out.stderr.splitlines()[-1] == "gpubook and the dashboard need it, tell an admin"


def test_importing_under_another_argv0_keeps_the_default_name():
    assert ag.CLI == "dibs" and os.path.basename(sys.argv[0]) != "dibs"


def test_parse_errors_print_verb_help():
    cases = [
        (["claim", "4", "--for", "10m", "--detach"], "--detach needs a command after --", "claim"),
        (["claim", "0", "--for", "10m"], "0 GB claims cores and RAM alone", "claim"),
        (["claim", "0", "--for", "10m", "--cpus", "4", "--detach", "--", "x"], "no --detach", "claim"),
        (["book", "4", "--for", "10m", "--from", "now+2d", "--cpus", "4"], "size the batch job of a booking", "book"),
        (["claim", "4", "--for", "10m", "python", "x"], "a command goes after --", "claim"),
        (["claim", "4", "--for", "10m", "--"], "-- must be followed by a command", "claim"),
        (["claim", "-1", "--for", "10m"], "use a whole number from 1 up", "claim"),
        (["book", "40", "--for", "3h", "--from", "now+2d"], "--note is required when not on a terminal", "book"),
        (["book", "40", "--for", "3h", "--from", "now+2d", "--note", " "], "--note must say", "book"),
        (
            ["book", "40", "--for", "3h", "--from", "now+2d", "--note", "x", "--protect", " "],
            "--protect must say",
            "book",
        ),
        (["claim", "4", "--for", "10m", "--protect", "x"], "unrecognized arguments: --protect", "claim"),
        (["protected", "7", "--", "x"], "takes no command after --", "protected"),
        (["book", "40", "--for", "3h"], "required: --from", "book"),
        (["cancel", "7", "--", "x"], "takes no command after --", "cancel"),
        (["env", "7", "--", "x"], "takes no command after --", "env"),
        (["wait", "7", "--", "x"], "a command after -- needs --exec", "wait"),
        (["wait", "--exec", "7"], "--exec needs a command after --", "wait"),
        (["wait", "--exec", "7", "--"], "-- must be followed by a command", "wait"),
        (["modify", "7"], "give --gb, --for or both", "modify"),
        (["modify", "7", "--for", "soon"], "is not a duration", "modify"),
        (["history", "--since", "forever"], "is not a duration", "history"),
    ]
    for argv, message, verb in cases:
        code, text = parse_error(argv, interactive=False)
        assert code == 2, argv
        assert text.startswith(f"dibs {verb}: "), text
        assert message in text, (argv, text)
        assert f"dibs {verb} - " in text and "\nnext: " in text


def test_help_texts_are_ascii_without_semicolons():
    for name in (
        "HELP",
        "CLAIM_HELP",
        "BOOK_HELP",
        "BOOKINGS_HELP",
        "CANCEL_HELP",
        "MODIFY_HELP",
        "HISTORY_HELP",
        "WAIT_HELP",
        "ENV_HELP",
        "APPROVE_HELP",
        "PROTECTED_HELP",
        "DENY_HELP",
        "MAINT_HELP",
        "MAINT_LIST_HELP",
        "MAINT_ADD_HELP",
        "MAINT_CHANGE_HELP",
        "MAINT_CANCEL_HELP",
        "MAINT_END_HELP",
    ):
        text = ag.render(vars(ag)[name], "dibs")
        assert text.isascii() and ";" not in text, name
        assert "usage:" in text and "example" in text and text.rstrip().splitlines()[-1].startswith("next: ")
    source = pathlib.Path(SCRIPT).read_text()
    assert source.isascii()


def test_book_help_names_the_booking_limit_without_a_site_number():
    top, book = ag.render(ag.HELP, "dibs"), ag.render(ag.BOOK_HELP, "dibs")
    assert "up to the booking limit" in top and "up to the booking limit" in book
    assert "at most the booking limit" in book and "7 days" not in top + book


def test_every_verb_help_flag():
    out = subprocess.run([sys.executable, SCRIPT, "--help"], capture_output=True, text=True)
    assert out.returncode == 0
    assert all(f"dibs {v}" in out.stdout for v in VERBS)
    assert "formats:" in out.stdout and "examples:" in out.stdout
    for verb in VERBS:
        out = subprocess.run([sys.executable, SCRIPT, verb, "--help"], capture_output=True, text=True)
        assert out.returncode == 0, verb
        assert out.stdout.startswith(f"dibs {verb} - "), out.stdout
        assert "usage:" in out.stdout and "example" in out.stdout and "\nnext: " in out.stdout


def test_bare_verbs_with_missing_args_explain_themselves():
    for verb in ("claim", "book", "cancel", "modify", "wait", "approve", "protected", "deny"):
        out = subprocess.run([sys.executable, SCRIPT, verb], capture_output=True, text=True)
        assert out.returncode == 2, verb
        assert out.stderr.startswith(f"dibs {verb}: the following arguments are required"), out.stderr
        assert "usage:" in out.stderr and "\nnext: " in out.stderr
        assert "Traceback" not in out.stderr


def test_bad_arguments_explain_the_verb():
    cases = {
        "claim": ["claim", "x", "--for", "1h"],
        "book": ["book", "4", "--for", "1q", "--from", "now"],
        "bookings": ["bookings", "--bogus"],
        "cancel": ["cancel", "abc"],
        "modify": ["modify", "7", "--gb", "0"],
        "history": ["history", "--since", "forever"],
        "wait": ["wait", "abc"],
        "env": ["env", "abc"],
        "approve": ["approve", "abc"],
        "protected": ["protected", "abc"],
        "deny": ["deny", "abc", "no"],
        "maint": ["maint", "--bogus"],
    }
    for verb, argv in cases.items():
        out = subprocess.run([sys.executable, SCRIPT, *argv], capture_output=True, text=True)
        assert out.returncode == 2, verb
        assert out.stderr.startswith(f"dibs {verb}: "), out.stderr
        assert f"dibs {verb} - " in out.stderr and "\nnext: " in out.stderr
    out = subprocess.run([sys.executable, SCRIPT, "frobnicate"], capture_output=True, text=True)
    assert out.returncode == 2 and "invalid choice" in out.stderr and "formats:" in out.stderr
    for argv, accepted in (
        (cases["claim"], "like 40"),
        (cases["book"], "HH:MM:SS"),
        (["book", "4", "--for", "1h", "--from", "noon"], "tomorrow 09:00"),
    ):
        out = subprocess.run([sys.executable, SCRIPT, *argv], capture_output=True, text=True)
        assert accepted in out.stderr.splitlines()[0], out.stderr


def test_bare_view_end_to_end(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run()
        assert out.returncode == 0, out.stderr
        lines = out.stdout.splitlines()
        assert lines[0] == "GPU 80.4 of 96 GB used (84%) on box1"
        assert any(line.startswith("carol") and "unreserved 39.1G, over fair share" in line for line in lines)
        assert any(line == "you (alice): limit 34.0 GB claimed, 12.0 GB in use: 12.0 GB claimed" for line in lines)
        assert "running claims and bookings" in lines and "next bookings" in lines
        assert any(re.match(r"123\s+claim\s+alice\s+34\.0 / 40\.0\s+waiting", line) for line in lines)
        assert any(re.match(r"125\s+bob\s+40\.0\s+pending", line) for line in lines)
        assert "1 booking waits for your approval" in out.stdout
        assert lines[-1] == "dashboard http://box1:8470/   all verbs: dibs --help"
        q = fx.find("GET", "/api/v1/bookings")[0]["query"]
        assert int(q["to"]) - int(q["from"]) == ag.WINDOW_S
        assert fx.find("GET", "/api/v1/admin/pending")


def test_claim_with_command_waits_runs_and_cancels(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("claim", "4", "--for", "10m", "--", sys.executable, "-c", "import sys; sys.exit(3)")
        assert out.returncode == 3, out.stderr
        posts = fx.find("POST", "/api/v1/claims")
        assert [p["body"] for p in posts] == [{"gb": 4, "for": "10m", "plan": True}]
        assert fx.sbatch_calls() == [
            ["--parsable", "-p", "commons", "-J", "gpu-claim", "--comment=gpu:4", "--time=10", *PROCLESS]
        ]
        assert [r["body"] for r in fx.find("POST", "/api/v1/registrations")] == [{"id": 200, "kind": "claim"}]
        assert len(fx.find("GET", "/api/v1/state")) >= 2
        assert [r["method"] for r in fx.requests][-1] == "DELETE"
        assert fx.requests[-1]["path"] == "/api/v1/claims/200"
        assert "claim 200 is waiting" in out.stderr
        assert "claim 200 is active: 4.0 GB granted" in out.stderr
        assert "claim 200 cancelled" in out.stderr


def test_claim_command_runs_in_callers_cwd_and_env(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    code = "import os; open('seen', 'w').write(os.getcwd() + ' ' + os.environ['DIBS_MARK'])"
    with fixture(tmp_path, polls_until_active=0) as fx:
        out = fx.run(
            "claim", "2", "--for", "5m", "--", sys.executable, "-c", code, cwd=str(work), env={"DIBS_MARK": "m42"}
        )
        assert out.returncode == 0, out.stderr
        assert (work / "seen").read_text() == f"{os.path.realpath(work)} m42"
        assert fx.find("DELETE", "/api/v1/claims/200")


def child_script(tmp_path, signame, status):
    script = tmp_path / "child.py"
    script.write_text(
        "import pathlib, signal, sys, time\n"
        f"def on(s, f):\n    pathlib.Path('got').write_text(str(s))\n    sys.exit({status})\n"
        f"signal.signal(signal.{signame}, on)\n"
        "pathlib.Path('started').write_text('1')\n"
        "time.sleep(30)\n"
    )
    return script


def run_and_signal(tmp_path, sig, signame, status):
    with fixture(tmp_path, polls_until_active=0) as fx:
        script = child_script(tmp_path, signame, status)
        proc = subprocess.Popen(
            [sys.executable, SCRIPT, "claim", "2", "--for", "5m", "--", sys.executable, str(script)],
            cwd=str(tmp_path),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=fx.env,
        )
        deadline = time.time() + 20
        while not (tmp_path / "started").exists():
            assert time.time() < deadline and proc.poll() is None, proc.communicate()
            time.sleep(0.05)
        proc.send_signal(sig)
        _, err = proc.communicate(timeout=20)
        assert (tmp_path / "got").read_text() == str(int(sig))
        assert fx.find("DELETE", "/api/v1/claims/200")
        return proc.returncode, err


def test_claim_forwards_sigterm_and_cancels(tmp_path):
    rc, err = run_and_signal(tmp_path, signal.SIGTERM, "SIGTERM", 7)
    assert rc == 7, err
    assert "claim 200 cancelled" in err


def test_claim_forwards_sigint_and_cancels(tmp_path):
    rc, err = run_and_signal(tmp_path, signal.SIGINT, "SIGINT", 5)
    assert rc == 5, err


def test_claim_forwards_sighup_and_cancels(tmp_path):
    rc, err = run_and_signal(tmp_path, signal.SIGHUP, "SIGHUP", 9)
    assert rc == 9, err
    assert "claim 200 cancelled" in err


def test_claim_cancelled_on_hangup_while_waiting(tmp_path):
    with fixture(tmp_path, polls_until_active=1000) as fx:
        proc = subprocess.Popen(
            [sys.executable, SCRIPT, "claim", "2", "--for", "5m", "--", "true"],
            cwd=str(tmp_path),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=fx.env,
        )
        deadline = time.time() + 20
        while not fx.find("POST", "/api/v1/registrations"):
            assert time.time() < deadline and proc.poll() is None, proc.communicate()
            time.sleep(0.05)
        time.sleep(0.3)
        proc.send_signal(signal.SIGHUP)
        _, err = proc.communicate(timeout=20)
        assert proc.returncode == 129, err
        assert fx.find("DELETE", "/api/v1/claims/200")


def test_claim_detach_sends_command_and_cwd(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("claim", "4", "--for", "1h", "--detach", "--mem", "16", "--", "python3", "t.py", cwd=str(tmp_path))
        assert out.returncode == 0, out.stderr
        body = fx.find("POST", "/api/v1/claims")[0]["body"]
        assert body == {
            "gb": 4,
            "for": "1h",
            "command": ["python3", "t.py"],
            "cwd": os.path.realpath(tmp_path),
            "mem_gb": 16,
            "plan": True,
        }
        assert fx.sbatch_calls() == [
            [
                "--parsable",
                "-p",
                "commons",
                "-J",
                "gpu-claim",
                "--comment=gpu:4",
                "--time=60",
                "--cpus-per-task=4",
                "--mem=16G",
                f"--chdir={os.path.realpath(tmp_path)}",
                f"--output={HOME}/dibs-%j.log",
                "--export=NONE",
                "--wrap=exec bash -lc 'exec dibs wait --exec $SLURM_JOB_ID -- python3 t.py'",
            ]
        ]
        assert fx.find("POST", "/api/v1/registrations")[0]["body"] == {
            "id": 200,
            "kind": "claim",
            "command": ["python3", "t.py"],
        }
        assert "~/dibs-200.log" in out.stdout
        assert "next: dibs wait 200" in out.stdout
        assert not fx.find("DELETE", "/api/v1/claims/200")


def test_procless_claim_returns_at_once(tmp_path):
    with fixture(tmp_path) as fx:
        before = time.time()
        out = fx.run("claim", "8", "--for", "2h", "--from", "now+1h")
        assert out.returncode == 0, out.stderr
        body = fx.find("POST", "/api/v1/claims")[0]["body"]
        assert ISO_OFFSET_RE.fullmatch(body["from"]), body
        assert before + 3599 <= datetime.datetime.fromisoformat(body["from"]).timestamp() <= time.time() + 3601
        assert {k: v for k, v in body.items() if k != "from"} == {"gb": 8, "for": "2h", "plan": True}
        assert out.stdout.startswith("claim 200 (alice): 8.0 GB")


def test_book_posts_the_right_json(tmp_path):
    with fixture(tmp_path) as fx:
        fx.sbatch_mode = "cluster"
        start = ag.iso(ag.parse_when("tomorrow 09:00", time.time()))
        out = fx.run("book", "40", "--for", "3h", "--from", "tomorrow 09:00", "--note", "x")
        assert out.returncode == 0, out.stderr
        assert ISO_OFFSET_RE.fullmatch(start) and start.endswith(start[-6:]) and "T09:00:00" in start
        assert fx.find("POST", "/api/v1/bookings")[0]["body"] == {
            "gb": 40,
            "for": "3h",
            "from": start,
            "note": "x",
            "plan": True,
        }
        [call] = fx.sbatch_calls()
        assert call[:6] == ["--parsable", "-p", "reserved", "-J", "gpu-booking", "--gres=shard:40"]
        assert call[6] == "--time=180" and call[8:] == PROCLESS
        ahead = int(call[7].removeprefix("--begin=now+"))
        assert abs(ahead - (datetime.datetime.fromisoformat(start).timestamp() - time.time())) < 10
        assert fx.find("POST", "/api/v1/registrations")[0]["body"] == {"id": 200, "kind": "booking", "note": "x"}
        assert "booking 200 (alice): 40.0 GB" in out.stdout and "pending" in out.stdout
        assert "next: an admin approves or denies it" in out.stdout


def test_book_protect_goes_to_plan_and_registration(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("book", "40", "--for", "3h", "--from", "now+2d", "--note", "x", "--protect", "loads data for 2 h")
        assert out.returncode == 0, out.stderr
        body = fx.find("POST", "/api/v1/bookings")[0]["body"]
        assert body["protect"] == "loads data for 2 h" and body["note"] == "x"
        assert fx.find("POST", "/api/v1/registrations")[0]["body"] == {
            "id": 200,
            "kind": "booking",
            "note": "x",
            "protect": "loads data for 2 h",
        }
        assert "pending, protect asked" in out.stdout
        assert "protection from VRAM slashing is asked for, the admin who approves decides on it" in out.stdout
        out = fx.run("bookings")
        assert "protect: loads data for 2 h" in out.stdout


def test_book_soon_recommends_24h_lead(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("book", "10", "--for", "1h", "--from", "now+2h", "--note", "demo")
        assert out.returncode == 0, out.stderr
        assert "less than 24 h ahead. Booking 24 h ahead is recommended, approval may not come in time." in out.stdout
        out = fx.run(
            "book",
            "10",
            "--for",
            "1h",
            "--from",
            "now+2d",
            "--note",
            "demo",
            "--cpus",
            "8",
            "--",
            "python3",
            "run.py",
            cwd=str(tmp_path),
        )
        assert "24 h" not in out.stdout
        body = fx.find("POST", "/api/v1/bookings")[1]["body"]
        assert ISO_OFFSET_RE.fullmatch(body.pop("from"))
        assert body == {
            "gb": 10,
            "for": "1h",
            "command": ["python3", "run.py"],
            "cwd": os.path.realpath(tmp_path),
            "cpus": 8,
            "note": "demo",
            "plan": True,
        }
        assert fx.find("POST", "/api/v1/registrations")[1]["body"] == {
            "id": 201,
            "kind": "booking",
            "note": "demo",
            "command": ["python3", "run.py"],
        }


def test_book_prints_server_error_text(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("book", "100", "--for", "1h", "--from", "now+2d", "--note", "big")
        assert out.returncode == 1
        assert out.stderr.strip() == "dibs book: 100 GB is more than the pool of 88 GB, book at most 88"


def test_approve_and_deny_post_admin_endpoints(tmp_path):
    with fixture(tmp_path) as fx:
        fx.items.append(item(12, "bob", "booking", 40, "pending", fx.now + 86400, fx.now + 90000, note="n"))
        out = fx.run("approve", "12")
        assert out.returncode == 0, out.stderr
        assert fx.find("POST", "/api/v1/admin/bookings/12/approve")[0]["body"] == {}
        assert out.stdout.startswith("approved booking 12 (bob): 40.0 GB")
        out = fx.run("approve", "125", "--reason", "fits")
        assert fx.find("POST", "/api/v1/admin/bookings/125/approve")[0]["body"] == {"reason": "fits"}
        out = fx.run("deny", "12", "overlaps", "the", "deadline")
        assert out.returncode == 0, out.stderr
        assert fx.find("POST", "/api/v1/admin/bookings/12/deny")[0]["body"] == {"reason": "overlaps the deadline"}
        out = fx.run("approve", "126")
        assert out.returncode == 1 and out.stderr.strip() == "dibs approve: booking 126 is not pending"


def test_protected_approves_with_protection(tmp_path):
    with fixture(tmp_path) as fx:
        fx.items.append(
            item(12, "bob", "booking", 40, "pending", fx.now + 86400, fx.now + 90000, note="n", protect="ramps up")
        )
        out = fx.run("protected", "12", "--reason", "fits")
        assert out.returncode == 0, out.stderr
        assert fx.find("POST", "/api/v1/admin/bookings/12/approve")[0]["body"] == {"protected": True, "reason": "fits"}
        assert out.stdout.startswith("approved booking 12 (bob): 40.0 GB")
        assert out.stdout.splitlines()[0].endswith(", approved, protected")
        assert out.stdout.splitlines()[1] == "the requester gets mail saying it is protected from VRAM slashing"
        out = fx.run("protected", "125")
        assert fx.find("POST", "/api/v1/admin/bookings/125/approve")[0]["body"] == {"protected": True}
        assert out.returncode == 1
        assert out.stderr.strip() == (
            'dibs protected: booking 125 did not ask for protection from VRAM slashing, approve it without "protected"'
        )


def test_cancel_tries_claim_then_booking(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("cancel", "123")
        assert out.returncode == 0 and out.stdout.strip() == "claim 123 cancelled"
        out = fx.run("cancel", "125")
        assert out.returncode == 0 and out.stdout.strip() == "booking 125 cancelled"
        assert [r["path"] for r in fx.requests[-2:]] == ["/api/v1/claims/125", "/api/v1/bookings/125"]
        out = fx.run("cancel", "999")
        assert out.returncode == 1
        assert out.stderr.strip() == "dibs cancel: no booking 999 of yours, dibs bookings lists them"


def test_modify_tries_claim_then_booking_and_reports_refusals(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("modify", "125", "--gb", "16", "--for", "6h")
        assert out.returncode == 0, out.stderr
        assert out.stdout.startswith("modified booking 125 (bob): 16.0 GB")
        assert [(r["path"], r["body"]) for r in fx.requests[-2:]] == [
            ("/api/v1/claims/125", {"gb": 16, "for": "6h"}),
            ("/api/v1/bookings/125", {"gb": 16, "for": "6h"}),
        ]
        out = fx.run("modify", "125", "--gb", "64")
        assert out.returncode == 1
        assert out.stderr.strip() == (
            "dibs modify: booking 125 holds 40 GB, a booking can only get smaller, book again for more memory"
        )


def test_bookings_and_history_end_to_end(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("bookings")
        assert out.returncode == 0, out.stderr
        assert [line.split()[0] for line in out.stdout.splitlines()[1:]] == ["124", "123", "125", "126"]
        out = fx.run("history", "--since", "7d")
        assert out.returncode == 0, out.stderr
        assert fx.find("GET", "/api/v1/history")[0]["query"] == {"since": "7d"}
        assert "UNRESERVED GB-H" in out.stdout


def test_wait_exits_0_when_active_and_1_when_gone(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state["claims"][0]["state"] = "active"
        out = fx.run("wait", "123")
        assert out.returncode == 0 and out.stdout.strip() == "claim 123 is active: 34.0 GB granted"
        out = fx.run("wait", "124")
        assert out.returncode == 0 and out.stdout.strip() == "booking 124 is active: 40.0 GB guaranteed"
        start = time.time()
        out = fx.run("wait", "999")
        assert out.returncode == 1
        assert "job 999 is gone" in out.stdout
        assert 1.5 < time.time() - start < 10


def test_missing_socket_says_service_not_running(tmp_path):
    for argv in ([], ["bookings"], ["claim", "4", "--for", "10m"]):
        out = run_cli(str(tmp_path / "none.sock"), *argv)
        assert out.returncode == 1, argv
        assert out.stderr.startswith("the dashboard service is not running")
        assert "Traceback" not in out.stderr
    out = subprocess.run(
        [sys.executable, SCRIPT, "--api-socket", str(tmp_path / "flag.sock")], capture_output=True, text=True
    )
    assert out.returncode == 1 and "flag.sock" in out.stderr


def test_refusing_socket_says_service_not_running(tmp_path):
    path = str(tmp_path / "dead.sock")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(path)
    sock.close()
    out = run_cli(path)
    assert out.returncode == 1
    assert out.stderr.startswith("the dashboard service is not running")
    assert "Connection refused" in out.stderr and "Traceback" not in out.stderr


def test_sbatch_failure_prints_its_stderr_and_exits_1(tmp_path):
    with fixture(tmp_path) as fx:
        fx.sbatch_mode = "fail"
        for argv in (
            ["claim", "4", "--for", "1h"],
            ["claim", "4", "--for", "1h", "--", "true"],
            ["book", "4", "--for", "1h", "--from", "now+2d", "--note", "n"],
        ):
            out = fx.run(*argv)
            assert out.returncode == 1, (argv, out.stderr)
            assert "sbatch: error: Batch job submission failed: Invalid qos specification" in out.stderr
            assert "failed with status 1, nothing was submitted" in out.stderr
            assert "Traceback" not in out.stderr
        assert not fx.find("POST", "/api/v1/registrations")
        assert not fx.find("DELETE", "/api/v1/claims/201")


def test_registration_failure_names_the_existing_job(tmp_path):
    with fixture(tmp_path) as fx:
        fx.register_status = 500
        out = fx.run("book", "4", "--for", "1h", "--from", "now+2d", "--note", "n")
        assert out.returncode == 1
        assert out.stderr.strip() == (
            "dibs book: job 200 was submitted but not registered: database is down. "
            "The job exists, dibs cancel 200 removes it."
        )
        out = fx.run("claim", "4", "--for", "1h", "--", "true")
        assert out.returncode == 1
        assert "job 201 was submitted but not registered: database is down" in out.stderr
        assert fx.find("DELETE", "/api/v1/claims/201")
        assert "claim 201 cancelled" in out.stderr


def test_claim_cancelled_on_sigterm_during_registration(tmp_path):
    with fixture(tmp_path) as fx:
        fx.register_delay = 3.0
        proc = subprocess.Popen(
            [sys.executable, SCRIPT, "claim", "2", "--for", "5m", "--", "true"],
            cwd=str(tmp_path),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=fx.env,
        )
        assert fx.register_started.wait(20), proc.communicate()
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=20)
        assert proc.returncode == 143, err
        assert fx.find("DELETE", "/api/v1/claims/200")


def test_wait_rides_out_server_errors(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state["claims"][0]["state"] = "active"
        fx.state_failures = 2
        out = fx.run("wait", "123")
        assert out.returncode == 0, out.stdout + out.stderr
        assert out.stdout.splitlines() == [
            "the dashboard service failed (state.json is 90 s old), still waiting",
            "claim 123 is active: 34.0 GB granted",
        ]


def test_wait_rides_out_service_restart(tmp_path):
    path = str(tmp_path / "api.sock")
    proc = subprocess.Popen(
        [sys.executable, SCRIPT, "wait", "123"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=dict(os.environ, DIBS_SOCKET=path),
    )
    time.sleep(1.0)
    assert proc.poll() is None, proc.communicate()
    with fixture(tmp_path) as fx:
        fx.state["claims"][0]["state"] = "active"
        out, err = proc.communicate(timeout=20)
    assert proc.returncode == 0, err
    lines = out.splitlines()
    assert lines[0].startswith("the dashboard service does not answer (")
    assert lines[-1] == "claim 123 is active: 34.0 GB granted"


def test_other_users_text_cannot_drive_the_terminal():
    now = local_ts(2026, 10, 6, 14, 0)
    evil = "x\x1b]0;owned\x07\x1b[2J\x9b1m\x7f"
    state = two_cards(now)
    users = state["cards"][0]["users"]
    users[evil] = dict(users["bob"])
    users["alice"]["victim"] = {"deadline": now + 60, "reason": evil}
    state["cards"][1]["name"] = evil
    state["claims"][0]["user"] = evil
    items = [dict(i, user=evil, note=evil) for i in sample_items(now)]
    history = sample_history(now)
    history["items"][0]["user"] = evil
    history["items"][0]["note"] = evil
    history["totals"][0]["user"] = evil
    out = "\n".join(
        [
            *ag.render_cards(state, now),
            *ag.render_running(state, now),
            *ag.render_next(items),
            *ag.render_bookings(items, 2),
            *ag.render_history(history, 2),
            ag.describe(items[0]),
            ag.short(evil),
            ag.card_name(state["cards"][1]),
        ]
    )
    assert not re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", out), repr(out)
    assert "x?]0;owned??[2J?1m?" in out
    assert ag.short("a\nb\tc") == "a b c"


def test_renderers_tolerate_missing_start_and_end():
    now = local_ts(2026, 10, 6, 14, 0)
    items = [dict(i, start=None, end=None) for i in sample_items(now)]
    items[0]["start"] = now
    nxt = ag.render_next(items)
    assert re.search(r"pending\s+\?\s+\?\s+thesis runs$", nxt[2]), nxt
    assert re.search(r"approved\s+Tue 06 Oct 14:00\s+\?\s+ablation sweep$", nxt[3]), nxt
    assert all("?" in line for line in ag.render_bookings(items)[1:])
    assert ag.describe(items[1]) == "claim 123 (alice): 40.0 GB (34.0 GB granted now) from ? until ? (?), waiting"
    history = sample_history(now)
    history["items"][1]["start"] = None
    history["items"][0]["end"] = None
    lines = ag.render_history(history)
    assert re.match(r" *110\s+booking\s+bob\s+40\.0\s+done\s+\?\s+\?\s+73%", lines[1]), lines
    assert re.match(r" *111\s+claim\s+alice\s+10\.0\s+cancelled\s+Sat 03 Oct 14:00\s+\?\s+-", lines[2]), lines


def test_job_body_sends_absolute_from():
    args, cmd = ag.parse(["claim", "4", "--for", "1h", "--from", "16:00"])
    now = local_ts(2026, 10, 5, 15, 30)
    body = ag.job_body(args, cmd, False, now)
    assert body["from"] == datetime.datetime(2026, 10, 5, 16, 0).astimezone().isoformat(timespec="seconds")
    assert ISO_OFFSET_RE.fullmatch(body["from"])
    assert "from" not in ag.job_body(ag.parse(["claim", "4", "--for", "1h"])[0], [], False, now)


def test_sbatch_argv_matches_gpu_dashboard():
    server = load("dibs_dashboard", SERVER)
    cases = [
        ("claim", 4, 10, None, None, None, None, None),
        ("booking", 40, 180, 3600, None, None, None, None),
        ("claim", 8, 60, 5, ["python3", "t.py", "a b", "$x"], "/work", 8, 16),
        ("booking", 2, 30, None, ["run"], None, None, None),
    ]
    for cli in ("dibs", "gpubook"):
        for kind, size, minutes, begin_s, command, cwd, cpus, mem_gb in cases:
            begin = f"now+{begin_s}" if begin_s else None
            args = ("/home/u", kind, size, minutes, begin, command, cwd, cpus, mem_gb)
            for held in (False, True):
                assert ag.sbatch_argv(*args, cli, held) == server.sbatch_argv(*args, cli, held)
    for args in ((60, None, 8, 20, 7), (60, "now+5", 2, 0)):
        assert ag.cores_argv(*args) == server.cores_argv(*args)
    named = ag.sbatch_argv("/home/u", "claim", 4, 10, command=["x"], cli="gpubook")
    assert "--output=/home/u/gpubook-%j.log" in named
    assert named[-1] == "--wrap=exec bash -lc 'exec gpubook wait --exec $SLURM_JOB_ID -- x'"
    assert "--output=/home/u/dibs-%j.log" in ag.sbatch_argv("/home/u", "claim", 4, 10, command=["x"])


def test_claim_over_the_limit_is_cut_with_a_note(tmp_path):
    with fixture(tmp_path) as fx:
        fx.plan_extra = {"minutes": 165}
        out = fx.run("claim", "4", "--for", "3h")
        assert out.returncode == 0, out.stderr
        assert out.stderr == "note: your claims run at most 2h 45m right now, --for 3h was cut to that\n"
        assert fx.sbatch_calls() == [
            ["--parsable", "-p", "commons", "-J", "gpu-claim", "--comment=gpu:4", "--time=165", *PROCLESS]
        ]
        fx.plan_extra = {}
        assert fx.run("claim", "4", "--for", "2h").stderr == ""


def test_invalid_plan_runs_nothing(tmp_path):
    bad = [
        {"argv": ["/bin/sh", "-c", "touch owned"]},
        {"gb": "4"},
        {"gb": True},
        {"gb": 0},
        {"minutes": 1.5},
        {"minutes": False},
        {"begin_s": True},
        {"begin_s": 0},
        {"begin_s": "10"},
    ]
    with fixture(tmp_path) as fx:
        for extra in bad:
            fx.plan_extra = extra
            for argv in (
                ["claim", "4", "--for", "1h"],
                ["claim", "4", "--for", "1h", "--", "true"],
                ["book", "4", "--for", "1h", "--from", "now+2d", "--note", "n"],
            ):
                out = fx.run(*argv, cwd=str(tmp_path))
                assert out.returncode == 1, (extra, argv, out.stderr)
                assert out.stderr.endswith(": the API answered an invalid plan, nothing was submitted\n"), out.stderr
        assert fx.sbatch_calls() == []
        assert not fx.find("POST", "/api/v1/registrations")
        assert not (tmp_path / "owned").exists()


def signal_during_sbatch(fx, tmp_path, sig, *argv):
    fx.sbatch_mode = "slow"
    proc = subprocess.Popen(
        [sys.executable, SCRIPT, *argv],
        cwd=str(tmp_path),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=fx.env,
    )
    deadline = time.time() + 20
    while not os.path.exists(fx.sbatch_log):
        assert time.time() < deadline and proc.poll() is None, proc.communicate()
        time.sleep(0.05)
    proc.send_signal(sig)
    out, err = proc.communicate(timeout=20)
    return proc.returncode, out, err


def test_claim_cancelled_on_sigint_during_sbatch(tmp_path):
    with fixture(tmp_path) as fx:
        rc, _, err = signal_during_sbatch(fx, tmp_path, signal.SIGINT, "claim", "2", "--for", "5m", "--", "true")
        assert rc == 130, err
        assert fx.find("POST", "/api/v1/registrations")
        assert fx.find("DELETE", "/api/v1/claims/200")
        assert "claim 200 cancelled" in err


def test_claim_cancelled_on_sighup_during_sbatch(tmp_path):
    with fixture(tmp_path) as fx:
        rc, _, err = signal_during_sbatch(fx, tmp_path, signal.SIGHUP, "claim", "2", "--for", "5m", "--", "true")
        assert rc == 129, err
        assert fx.find("DELETE", "/api/v1/claims/200")


def test_book_registered_on_sigint_during_sbatch(tmp_path):
    with fixture(tmp_path) as fx:
        rc, out, err = signal_during_sbatch(
            fx, tmp_path, signal.SIGINT, "book", "4", "--for", "1h", "--from", "now+2d", "--note", "n"
        )
        assert rc == 130, err
        assert [r["body"] for r in fx.find("POST", "/api/v1/registrations")] == [
            {"id": 200, "kind": "booking", "note": "n"}
        ]
        assert out.startswith("booking 200 (alice): 4.0 GB")


def test_wait_holds_while_watchdog_data_is_stale(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state["claims"][0]["state"] = "active"
        fx.state["ts"] = time.time() - 120
        proc = subprocess.Popen(
            [sys.executable, SCRIPT, "wait", "123"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=fx.env,
        )
        assert proc.stdout.readline() == "watchdog data is stale or more than 30 s old, waiting for the watchdog\n"
        fx.state["ts"], fx.state["stale"] = time.time() + 3600, True
        time.sleep(2.5)
        assert proc.poll() is None
        fx.state["ts"], fx.state["stale"] = time.time(), False
        out, err = proc.communicate(timeout=20)
        assert proc.returncode == 0, err
        assert out.splitlines() == ["claim 123 is active: 34.0 GB granted"]


def test_wait_needs_the_job_listed_by_bookings(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state["claims"][0]["state"] = "active"
        fx.items = [i for i in fx.items if i["id"] != 123]
        out = fx.run("wait", "123")
        assert out.returncode == 1 and "job 123 is gone" in out.stdout, out.stdout
        fx.items.append(item(123, "alice", "claim", 40, "done", fx.now - 60, fx.now, mine=True))
        out = fx.run("wait", "123")
        assert out.returncode == 1 and "job 123 is gone" in out.stdout, out.stdout


def test_bare_view_warns_on_stale_watchdog_data(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state["ts"] = time.time() - 95
        lines = fx.run().stdout.splitlines()
        assert re.fullmatch(r"card data is 9\d s old, the watchdog may be down", lines[0]), lines
        assert lines[1].startswith("GPU ")
        fx.state["ts"], fx.state["stale"] = time.time(), True
        lines = fx.run().stdout.splitlines()
        assert lines[0] == "card data is stale, the watchdog may be down"


def test_book_reads_the_clock_after_the_note_prompt(tmp_path):
    with fixture(tmp_path) as fx:
        master, slave = os.openpty()
        try:
            proc = subprocess.Popen(
                [sys.executable, SCRIPT, "book", "4", "--for", "1h", "--from", "now+2h"],
                stdin=slave,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=fx.env,
            )
        finally:
            os.close(slave)
        try:
            time.sleep(2.5)
            typed = time.time()
            os.write(master, b"demo\n")
            _, err = proc.communicate(timeout=20)
        finally:
            os.close(master)
        assert proc.returncode == 0, err
        start = datetime.datetime.fromisoformat(fx.find("POST", "/api/v1/bookings")[0]["body"]["from"]).timestamp()
        assert start >= int(typed) + 7200


ONE_CARD_STATUS = [
    "GPU 80.4 of 96 GB used (84%) on box1",
    "pool 88.0 GB for claims and bookings: 74.0 GB claimed or booked, 39.1 GB in use is not claimed",
    "under pressure: users over their fair share of the unreserved memory lose processes",
    "",
    "USER              MEMORY  PROCS  CONTEXT",
    "carol             39.1G      2  unreserved 39.1G, over fair share",
    "bob               29.3G      1  booking 29.3G, in job 124",
    "alice             12.0G      1  claim 12.0G, in job 123",
    "",
    "you (alice): limit 34.0 GB claimed, 12.0 GB in use: 12.0 GB claimed",
    "claim limit: 2h 45m right now",
    "",
    "running claims and bookings",
    " ID  KIND     USER   GB GRANT / REQUEST  STATE                     ENDS",
    "123  claim    alice         34.0 / 40.0  waiting, active by 14:04  Tue 06 Oct 17:00 (in 3h)",
    "124  booking  bob           32.0 / 40.0  active                    Tue 06 Oct 17:00 (in 3h)",
    "",
    "next bookings",
    " ID  USER    GB  STATE     FROM              FOR  NOTE",
    "125  bob   40.0  pending   Wed 07 Oct 14:00  3h   thesis runs",
    "126  bob   20.0  approved  Thu 08 Oct 14:00  4h   ablation sweep",
    "",
    "1 booking waits for your approval: dibs bookings lists them, dibs approve ID or deny ID REASON decides",
    "",
    "dashboard http://box1:8470/   all verbs: dibs --help",
]

ONE_CARD_BOOKINGS = [
    " ID  KIND     USER                  GB  STATE     FROM              UNTIL             NOTE",
    "124  booking  bob          40.0 / 40.0  running   Tue 06 Oct 13:00  Tue 06 Oct 17:00  "
    "long training run for the paper deadl...",
    "123  claim    alice (you)  34.0 / 40.0  waiting   Tue 06 Oct 13:59  Tue 06 Oct 17:00",
    "125  booking  bob                 40.0  pending   Wed 07 Oct 14:00  Wed 07 Oct 17:00  batch job  thesis runs",
    "126  booking  bob                 20.0  approved  Thu 08 Oct 14:00  Thu 08 Oct 18:00  ablation sweep",
]

ONE_CARD_HISTORY = [
    " ID  KIND     USER     GB  STATE      START             LENGTH  USAGE  IDLE  SM IDLE  NOTE",
    "110  booking  bob    40.0  done       Fri 02 Oct 14:00  1d 2h     73%   12%      20%  sweep",
    "111  claim    alice  10.0  cancelled  Sat 03 Oct 14:00  1h 30m      -     -        -",
    "",
    "USER   CLAIMS  BOOKED GB-H  IDLE GB-H  UNRESERVED GB-H",
    "bob         0       1040.0      124.8             33.2",
    "alice       1          0.0        0.0              2.5",
]


def two_card_items(now):
    return sample_items(now) + [
        item(127, "alice", "claim", 4, "active", now - 120, now + 3600, grant_gb=4, mine=True, card=1)
    ]


def test_status_on_one_card_is_unchanged():
    now = local_ts(2026, 10, 6, 14, 0)
    state = sample_state(now)
    state["claims"][0]["card"] = None
    assert ag.render_status(state, sample_items(now), 1, now) == ONE_CARD_STATUS
    assert ag.render_bookings(sample_items(now)) == ONE_CARD_BOOKINGS
    assert ag.render_bookings(sample_items(now), 1) == ONE_CARD_BOOKINGS
    assert ag.render_history(sample_history(now), 1) == ONE_CARD_HISTORY


def test_status_on_two_cards_has_one_block_per_card():
    now = local_ts(2026, 10, 6, 14, 0)
    state = two_cards(now)
    lines = ag.render_status(state, two_card_items(now), 0, now)
    second = lines.index("GPU 1  NVIDIA GeForce RTX 2080 Ti")
    assert lines[0] == "GPU 0  NVIDIA RTX PRO 6000 Blackwell Max-Q Workstation Edition"
    assert lines[1 : second - 1] == ["80.4 of 96 GB used (84%) on box1", *ONE_CARD_STATUS[1:10]]
    assert lines[second - 1] == ""
    assert lines[second : second + 10] == [
        "GPU 1  NVIDIA GeForce RTX 2080 Ti",
        "4.0 of 11 GB used (36%) on box1",
        "pool 10.0 GB for claims and bookings: 5.0 GB claimed or booked, 0.0 GB in use is not claimed",
        "",
        "USER              MEMORY  PROCS  CONTEXT",
        "alice              4.0G      1  claim 4.0G, in job 127",
        "",
        "you (alice): limit 4.0 GB claimed, 4.0 GB in use: 4.0 GB claimed",
        "claim limit: 2h 45m right now",
        "",
    ]
    assert lines[second + 10] == "running claims and bookings"
    state["me"]["user"] = "carol"
    lines = ag.render_cards(state, now)
    kill = [n for n, line in enumerate(lines) if line.startswith("  pid 3365961")]
    assert len(kill) == 1 and kill[0] < lines.index("GPU 1  NVIDIA GeForce RTX 2080 Ti")
    assert lines[-1] == "you (carol): nothing claimed, nothing in use"
    state["cards"][1]["name"] = None
    assert "GPU 1" in ag.render_cards(state, now)


def test_bare_view_shows_both_cards_end_to_end(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state = two_cards(fx.now)
        out = fx.run()
        assert out.returncode == 0, out.stderr
        lines = out.stdout.splitlines()
        assert lines[0] == "GPU 0  NVIDIA RTX PRO 6000 Blackwell Max-Q Workstation Edition"
        assert "GPU 1  NVIDIA GeForce RTX 2080 Ti" in lines


def test_claim_and_book_print_card_and_export_on_two_cards(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state = two_cards(fx.now)
        fx.place = 1
        out = fx.run("claim", "4", "--for", "1h")
        assert out.returncode == 0, out.stderr
        assert out.stdout.splitlines()[1:3] == [
            "card: GPU 1 (NVIDIA GeForce RTX 2080 Ti)",
            f"export CUDA_VISIBLE_DEVICES={UUID1}",
        ]
        out = fx.run("claim", "4", "--for", "1h", "--detach", "--", "python3", "t.py", cwd=str(tmp_path))
        assert out.returncode == 0, out.stderr
        assert out.stdout.splitlines()[1:3] == [
            "card: GPU 1 (NVIDIA GeForce RTX 2080 Ti)",
            f"export CUDA_VISIBLE_DEVICES={UUID1}",
        ]
        out = fx.run("book", "8", "--for", "3h", "--from", "now+2d", "--note", "x")
        assert out.returncode == 0, out.stderr
        assert out.stdout.splitlines()[1:3] == [
            "card: GPU 1 (NVIDIA GeForce RTX 2080 Ti), proposed, approval may move it to another card",
            f"export CUDA_VISIBLE_DEVICES={UUID1}",
        ]
        assert out.stdout.splitlines()[-1].startswith("next: an admin approves or denies it")
        fx.state["cards"][1]["uuid"] = None
        out = fx.run("claim", "4", "--for", "1h")
        assert out.stdout.splitlines()[1] == (
            "card: GPU 1 (NVIDIA GeForce RTX 2080 Ti). It has no known device id, CUDA_VISIBLE_DEVICES is left as it is"
        )
        assert "export" not in out.stdout
        fx.place = None
        out = fx.run("claim", "4", "--for", "1h")
        assert out.stdout.splitlines()[1] == (
            "card: not placed yet, dibs env 204 prints CUDA_VISIBLE_DEVICES once it is"
        )


def test_claim_and_book_print_no_card_on_one_card(tmp_path):
    with fixture(tmp_path) as fx:
        for argv in (["claim", "4", "--for", "1h"], ["book", "8", "--for", "3h", "--from", "now+2d", "--note", "x"]):
            out = fx.run(*argv)
            assert out.returncode == 0, out.stderr
            assert "card" not in out.stdout and "CUDA_VISIBLE_DEVICES" not in out.stdout, out.stdout
            assert len(out.stdout.splitlines()) == 2, out.stdout


def env_probe(status=0):
    code = (
        f"import os, sys; open('seen', 'w').write(os.environ.get('CUDA_VISIBLE_DEVICES', 'unset')); sys.exit({status})"
    )
    return [sys.executable, "-c", code]


def test_foreground_claim_child_gets_its_card_on_two_cards(tmp_path):
    with fixture(tmp_path, polls_until_active=0) as fx:
        fx.state = two_cards(fx.now)
        fx.place = 1
        out = fx.run(
            "claim", "2", "--for", "5m", "--", *env_probe(6), cwd=str(tmp_path), env={"CUDA_VISIBLE_DEVICES": "0"}
        )
        assert out.returncode == 6, out.stderr
        assert (tmp_path / "seen").read_text() == UUID1
        assert (
            f"claim 200 is on GPU 1 (NVIDIA GeForce RTX 2080 Ti), {sys.executable} runs with "
            f"CUDA_VISIBLE_DEVICES={UUID1}"
        ) in out.stderr
        assert fx.find("DELETE", "/api/v1/claims/200")


def test_foreground_claim_child_keeps_the_environment_on_one_card(tmp_path):
    with fixture(tmp_path, polls_until_active=0) as fx:
        out = fx.run(
            "claim", "2", "--for", "5m", "--", *env_probe(), cwd=str(tmp_path), env={"CUDA_VISIBLE_DEVICES": "kept"}
        )
        assert out.returncode == 0, out.stderr
        assert (tmp_path / "seen").read_text() == "kept"
        assert "CUDA_VISIBLE_DEVICES" not in out.stderr


def test_wait_exec_sets_the_card_on_two_cards(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state = two_cards(fx.now)
        fx.items = two_card_items(fx.now)
        out = fx.run("wait", "--exec", "127", "--", *env_probe(4), cwd=str(tmp_path))
        assert out.returncode == 4, out.stderr
        assert (tmp_path / "seen").read_text() == UUID1
        assert out.stdout.splitlines() == [
            "claim 127 is active: 4.0 GB granted",
            f"claim 127 is on GPU 1 (NVIDIA GeForce RTX 2080 Ti), {sys.executable} runs with "
            f"CUDA_VISIBLE_DEVICES={UUID1}",
        ]
        out = fx.run("wait", "124", "--exec", "--", *env_probe(), cwd=str(tmp_path))
        assert out.returncode == 0, out.stderr
        assert (tmp_path / "seen").read_text() == UUID0
        fx.state["cards"][1]["uuid"] = None
        out = fx.run(
            "wait", "--exec", "127", "--", *env_probe(), cwd=str(tmp_path), env={"CUDA_VISIBLE_DEVICES": "kept"}
        )
        assert out.returncode == 0, out.stderr
        assert (tmp_path / "seen").read_text() == "kept"
        assert "which has no known device id" in out.stdout


def test_wait_exec_keeps_the_environment_on_one_card(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state["claims"][0]["state"] = "active"
        out = fx.run(
            "wait", "--exec", "123", "--", *env_probe(3), cwd=str(tmp_path), env={"CUDA_VISIBLE_DEVICES": "kept"}
        )
        assert out.returncode == 3, out.stderr
        assert (tmp_path / "seen").read_text() == "kept"
        assert out.stdout.splitlines() == ["claim 123 is active: 34.0 GB granted"]
        fx.state["claims"][0]["card"] = None
        out = fx.run("wait", "--exec", "123", "--", *env_probe(), cwd=str(tmp_path))
        assert out.returncode == 0, out.stderr


def test_wait_exec_exits_1_when_gone_and_127_when_cmd_cannot_run(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state["claims"][0]["state"] = "active"
        out = fx.run("wait", "--exec", "999", "--", *env_probe(), cwd=str(tmp_path))
        assert out.returncode == 1 and "job 999 is gone" in out.stdout, out.stdout
        assert not (tmp_path / "seen").exists()
        missing = str(tmp_path / "no-such-program")
        out = fx.run("wait", "--exec", "123", "--", missing, cwd=str(tmp_path))
        assert out.returncode == 127, out.stderr
        assert out.stderr.strip() == f"dibs wait: cannot run {missing}: No such file or directory"


def test_env_prints_the_cards_of_your_running_grants(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state = two_cards(fx.now)
        out = fx.run("env")
        assert out.returncode == 0, out.stderr
        assert out.stdout == f"export CUDA_VISIBLE_DEVICES={UUID0},{UUID1}\n" and out.stderr == ""
        out = fx.run("env", "127")
        assert out.returncode == 0 and out.stdout == f"export CUDA_VISIBLE_DEVICES={UUID1}\n"
        out = fx.run("env", "124")
        assert out.returncode == 0 and out.stdout == f"export CUDA_VISIBLE_DEVICES={UUID0}\n"
        fx.state["cards"][1]["uuid"] = None
        out = fx.run("env")
        assert out.returncode == 0 and out.stdout == f"export CUDA_VISIBLE_DEVICES={UUID0}\n"
        assert out.stderr == (
            "dibs env: claim 127 is on GPU 1 (NVIDIA GeForce RTX 2080 Ti), which has no known device id\n"
        )
        out = fx.run("env", "127")
        assert out.returncode == 1 and out.stdout == ""
        assert out.stderr.splitlines()[-1] == "dibs env: nothing to print, leave CUDA_VISIBLE_DEVICES as it is"
        fx.state["claims"][1]["card"] = None
        out = fx.run("env", "127")
        assert out.returncode == 1
        assert "claim 127 is not placed on a card yet, try again in a few seconds" in out.stderr


def test_env_on_one_card_and_without_running_grants(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state["claims"][0]["card"] = None
        out = fx.run("env")
        assert out.returncode == 0 and out.stdout == f"export CUDA_VISIBLE_DEVICES={UUID0}\n"
        out = fx.run("env", "126")
        assert out.returncode == 1 and out.stdout == ""
        assert out.stderr.strip() == (
            "dibs env: job 126 is not running (pending, upcoming, ended, or never existed), dibs bookings lists the ids"
        )
        fx.state["me"]["user"] = "newcomer"
        out = fx.run("env")
        assert out.returncode == 1 and out.stdout == ""
        assert out.stderr.strip() == (
            "dibs env: you have no running claims or bookings, dibs claim or "
            "book gets one, dibs bookings lists upcoming ones"
        )
    assert ag.parse(["env"])[0].id is None
    assert ag.parse(["env", "7"])[0].id == 7


def test_bookings_and_history_show_card_column_only_on_two_cards(tmp_path):
    now = local_ts(2026, 10, 6, 14, 0)
    lines = ag.render_bookings(two_card_items(now), 2)
    assert re.match(r" ID\s+KIND\s+USER\s+GB\s+CARD\s+STATE\s+FROM\s+UNTIL\s+NOTE$", lines[0])
    assert re.match(r"127\s+claim\s+alice \(you\)\s+4\.0 / 4\.0\s+1\s+active\s", lines[2])
    assert re.match(r"124\s+booking\s+bob\s+40\.0 / 40\.0\s+0\s+running\s", lines[1])
    unplaced = [dict(i, card=None) for i in sample_items(now)]
    assert re.match(r"124\s+booking\s+bob\s+40\.0 / 40\.0\s+-\s+running\s", ag.render_bookings(unplaced, 2)[1])
    history = sample_history(now)
    history["items"][0]["card"] = 1
    lines = ag.render_history(history, 2)
    assert re.match(
        r" ID\s+KIND\s+USER\s+GB\s+CARD\s+STATE\s+START\s+LENGTH\s+USAGE\s+IDLE\s+SM IDLE\s+NOTE$", lines[0]
    )
    assert re.match(
        r"110\s+booking\s+bob\s+40\.0\s+0\s+done\s+Fri 02 Oct 14:00\s+1d 2h\s+73%\s+12%\s+20%\s+sweep$", lines[1]
    )
    assert re.match(r"111\s+claim\s+alice\s+10\.0\s+1\s+cancelled\s", lines[2])
    assert lines[3:] == ONE_CARD_HISTORY[3:]
    with fixture(tmp_path) as fx:
        assert "CARD" not in fx.run("bookings").stdout
        assert "CARD" not in fx.run("history").stdout
        fx.state = two_cards(fx.now)
        fx.items = two_card_items(fx.now)
        out = fx.run("bookings")
        assert out.returncode == 0, out.stderr
        assert out.stdout.splitlines()[0].split()[:5] == ["ID", "KIND", "USER", "GB", "CARD"]
        assert "CARD" in fx.run("history").stdout
        fx.state_failures = 1
        out = fx.run("bookings")
        assert out.returncode == 0 and "CARD" in out.stdout.splitlines()[0], out.stderr


def maint_state_windows(now):
    return [
        maint_window(3, "active", now - 1800, now + 3600, "kernel update", actor="alice"),
        maint_window(4, "scheduled", now + 2 * 86400, now + 2 * 86400 + 4 * 3600, "driver update", actor="bob"),
    ]


def test_maint_help_texts_explain_the_windows():
    for verb in MAINT_ACTIONS:
        out = subprocess.run([sys.executable, SCRIPT, "maint", verb, "--help"], capture_output=True, text=True)
        assert out.returncode == 0, verb
        assert out.stdout.startswith(f"dibs maint {verb} - "), out.stdout
        assert "usage:" in out.stdout and "example" in out.stdout and "\nnext: " in out.stdout
    out = subprocess.run([sys.executable, SCRIPT, "maint", "--help"], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.startswith("dibs maint - ")
    assert "dibs maint [list]" in out.stdout
    assert all(f"dibs maint {v}" in out.stdout for v in MAINT_ACTIONS[1:])
    assert "every user except admins is logged out" in out.stdout
    assert "running jobs are cancelled" in out.stdout and "would run into a window are refused" in out.stdout
    assert "Only admins can add, change, cancel or\nend them" in out.stdout
    top = subprocess.run([sys.executable, SCRIPT, "--help"], capture_output=True, text=True).stdout
    assert all(f"dibs maint {v}" in top for v in ("add", "change", "cancel", "end"))


def test_maint_subverbs_with_missing_args_explain_themselves():
    for verb in ("add", "change", "cancel", "end"):
        out = subprocess.run([sys.executable, SCRIPT, "maint", verb], capture_output=True, text=True)
        assert out.returncode == 2, verb
        assert out.stderr.startswith(f"dibs maint {verb}: "), out.stderr
        assert f"dibs maint {verb} - " in out.stderr and "\nnext: " in out.stderr
        assert "Traceback" not in out.stderr
    for verb in ("add", "cancel", "end"):
        out = subprocess.run([sys.executable, SCRIPT, "maint", verb], capture_output=True, text=True)
        assert "the following arguments are required" in out.stderr, verb


def test_maint_bad_arguments_explain_the_subverb():
    cases = [
        (["maint", "add", "noon", "4h", "x"], "add", "tomorrow 09:00"),
        (["maint", "add", "now", "soon", "x"], "add", "HH:MM:SS"),
        (["maint", "add", "now", "4h", " "], "add", "REASON must say why"),
        (["maint", "add", "now", "4h", "x", "--bogus"], "add", "unrecognized arguments: --bogus"),
        (["maint", "change", "abc", "--for", "1h"], "change", "a window id"),
        (["maint", "change", "3"], "change", "give --from, --for, --reason or several"),
        (["maint", "change", "3", "--reason", " "], "change", "--reason must say why"),
        (["maint", "change", "3", "--for", "soon"], "change", "is not a duration"),
        (["maint", "cancel", "0"], "cancel", "use a whole number from 1 up"),
        (["maint", "end", "abc"], "end", "a window id"),
        (["maint", "list", "extra"], "list", "unrecognized arguments: extra"),
        (["maint", "cancel", "3", "--", "x"], "cancel", "takes no command after --"),
    ]
    for argv, verb, message in cases:
        code, text = parse_error(argv)
        assert code == 2, argv
        assert text.startswith(f"dibs maint {verb}: "), text
        assert message in text, (argv, text)
        assert f"dibs maint {verb} - " in text and "\nnext: " in text
    code, text = parse_error(["maint", "frobnicate"])
    assert code == 2 and text.startswith("dibs maint: ") and "invalid choice" in text
    assert "dibs maint - " in text


def test_parse_maint_forms():
    args, _ = ag.parse(["maint"])
    assert (args.verb, vars(args).get("action")) == ("maint", None)
    assert ag.parse(["maint", "list"])[0].action == "list"
    args, _ = ag.parse(["maint", "add", "tomorrow 06:00", "4h", "driver", "update", "--cancel-overlapping"])
    assert (args.action, args.start, args.duration, args.reason, args.cancel_overlapping) == (
        "add",
        "tomorrow 06:00",
        "4h",
        ["driver", "update"],
        True,
    )
    args, _ = ag.parse(["maint", "change", "3", "--for", "6h", "--from", "now+1h", "--reason", "moved"])
    assert (args.id, args.duration, args.start, args.reason, args.cancel_overlapping) == (
        3,
        "6h",
        "now+1h",
        "moved",
        False,
    )
    assert ag.parse(["maint", "cancel", "3"])[0].id == 3
    assert ag.parse(["maint", "--api-socket", "/tmp/a.sock", "end", "3"])[0].id == 3


def test_maint_list_shows_windows_end_to_end(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("maint")
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() == "no maintenance scheduled"
        fx.windows = maint_state_windows(fx.now)
        for argv in (("maint",), ("maint", "list")):
            out = fx.run(*argv)
            assert out.returncode == 0, out.stderr
            lines = out.stdout.splitlines()
            assert re.match(r"ID\s+STATE\s+FROM\s+UNTIL\s+LENGTH\s+REASON\s+BY$", lines[0]), lines
            assert re.match(
                r" *3\s+active\s+\w{3} \d\d \w{3} \d\d:\d\d\s+\w{3} \d\d \w{3} \d\d:\d\d\s+"
                r"1h 30m\s+kernel update\s+alice$",
                lines[1],
            ), lines
            assert re.match(r" *4\s+scheduled\s+.*\s4h\s+driver update\s+bob$", lines[2]), lines
        assert [r["path"] for r in fx.requests] == ["/api/v1/maintenance"] * 3


def test_render_windows_shortens_long_reasons_and_cleans_text():
    now = time.time()
    long = maint_window(5, "scheduled", now + 60, now + 3660, "x" * 100)
    odd = maint_window(6, "scheduled", now + 60, now + 3660, "a\x1b[31mb", actor="u\x07")
    lines = ag.render_windows([long, odd])
    assert "x" * 57 + "..." in lines[1] and "x" * 58 not in lines[1]
    assert "\x1b" not in lines[2] and "\x07" not in lines[2] and "a?[31mb" in lines[2]
    assert ag.render_windows([]) == ["no maintenance scheduled"]


def test_maint_add_plans_then_posts_for_real(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("maint", "add", "2099-01-02T06:00", "4h", "driver", "update")
        assert out.returncode == 0, out.stderr
        plan, real = [r["body"] for r in fx.find("POST", "/api/v1/admin/maintenance")]
        start = datetime.datetime(2099, 1, 2, 6, 0).astimezone().isoformat(timespec="seconds")
        assert ISO_OFFSET_RE.fullmatch(start)
        assert plan == {"from": start, "for": "4h", "reason": "driver update", "plan": True}
        assert real == {"from": start, "for": "4h", "reason": "driver update"}
        assert re.match(
            r"scheduled maintenance \d+ from Fri 02 Jan 06:00 until Fri 02 Jan 10:00 \(4h\): "
            r"driver update",
            out.stdout,
        )
        assert "dibs maint change" in out.stdout.splitlines()[-1]
        assert fx.windows[0]["reason"] == "driver update"


def test_maint_add_now_stays_now_and_relative_times_go_absolute(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("maint", "add", "now", "30m", "reboot")
        assert out.returncode == 0, out.stderr
        assert [r["body"]["from"] for r in fx.find("POST", "/api/v1/admin/maintenance")] == ["now", "now"]
        assert "logins are closed now" in out.stdout
        out = fx.run("maint", "add", "now+2h", "30m", "reboot later")
        assert out.returncode == 0, out.stderr
        sent = fx.find("POST", "/api/v1/admin/maintenance")[-1]["body"]["from"]
        assert ISO_OFFSET_RE.fullmatch(sent), sent


def test_maint_add_with_conflicts_exits_1_with_the_repeat_command(tmp_path):
    with fixture(tmp_path) as fx:
        start = fx.now + 86400
        fx.maint_conflicts = [
            maint_conflict(124, "claim", "trim", start - 3600, start + 3600),
            maint_conflict(126, "booking", "cancel", start + 600, start + 7200),
            maint_conflict(125, "booking", "deny", start + 900, start + 8000, user="carol"),
        ]
        out = fx.run("maint", "add", "tomorrow 09:00", "4h", "driver", "update")
        assert out.returncode == 1, out.stdout
        assert out.stdout == ""
        lines = out.stderr.splitlines()
        assert lines[0].startswith("dibs maint: maintenance from ") and "driver update" in lines[0]
        assert lines[0].endswith("would run into these claims and bookings:")
        assert re.fullmatch(
            r"  claim 124 \(bob\): 20\.0 GB from .* until .* \(2h\), "
            r"would be trimmed to end before \w{3} \d\d \w{3} \d\d:\d\d",
            lines[1],
        ), lines
        sent = fx.find("POST", "/api/v1/admin/maintenance")[0]["body"]["from"]
        assert lines[1].endswith(ag.fmt_time(datetime.datetime.fromisoformat(sent).timestamp()))
        assert lines[2].startswith("  booking 126 (bob)") and lines[2].endswith("would be cancelled")
        assert lines[3].startswith("  booking 125 (carol)") and lines[3].endswith("would be denied")
        assert lines[4] == "nothing was changed, repeat with --cancel-overlapping to apply the actions above:"
        assert lines[5] == "  dibs maint add 'tomorrow 09:00' 4h driver update --cancel-overlapping"
        assert len(fx.find("POST", "/api/v1/admin/maintenance")) == 1
        assert fx.windows == []
        out = fx.run("maint", "add", "tomorrow 09:00", "4h", "driver", "update", "--cancel-overlapping")
        assert out.returncode == 0, out.stderr
        assert out.stderr == ""
        plan, real = [r["body"] for r in fx.find("POST", "/api/v1/admin/maintenance")][-2:]
        assert plan["plan"] is True and "plan" not in real and real["cancel_overlapping"] is True
        lines = out.stdout.splitlines()
        assert re.match(r"scheduled maintenance \d+ from ", lines[0])
        assert re.search(r"claim 124 \(bob\): .*, trimmed to end before ", lines[1])
        assert lines[2].endswith(", cancelled") and lines[3].endswith(", denied")
        assert "would" not in out.stdout
        assert len(fx.windows) == 1


def test_maint_add_without_conflicts_sends_the_flag_when_given(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("maint", "add", "now", "1h", "kernel", "--cancel-overlapping")
        assert out.returncode == 0, out.stderr
        real = fx.find("POST", "/api/v1/admin/maintenance")[-1]["body"]
        assert real == {"from": "now", "for": "1h", "reason": "kernel", "cancel_overlapping": True}


def test_maint_add_reports_unresolved_conflicts_and_exits_1(tmp_path):
    with fixture(tmp_path) as fx:
        fx.maint_failed = [{"id": 124, "kind": "claim", "user": "bob", "error": "scancel refused: busy"}]
        out = fx.run("maint", "add", "now+1h", "1h", "kernel")
        assert out.returncode == 1
        assert re.match(r"scheduled maintenance \d+ from ", out.stdout)
        assert out.stderr.splitlines() == [
            "dibs maint: claim 124 (bob) was NOT resolved: scancel refused: busy",
            "the window stands, resolve those by hand: dibs cancel ID",
        ]


def test_maint_end_prints_server_error_text(tmp_path):
    with fixture(tmp_path) as fx:
        out = fx.run("maint", "end", "9")
        assert out.returncode == 1
        assert out.stderr.strip() == "dibs maint: no maintenance window 9"


def test_maint_change_plans_then_posts_only_given_fields(tmp_path):
    with fixture(tmp_path) as fx:
        fx.windows = maint_state_windows(fx.now)
        out = fx.run("maint", "change", "4", "--for", "6h", "--reason", "driver update, longer")
        assert out.returncode == 0, out.stderr
        plan, real = [r["body"] for r in fx.find("POST", "/api/v1/admin/maintenance/4")]
        assert plan == {"for": "6h", "reason": "driver update, longer", "plan": True}
        assert real == {"for": "6h", "reason": "driver update, longer"}
        assert out.stdout.startswith("changed maintenance 4 from ")
        assert "(6h): driver update, longer" in out.stdout
        out = fx.run("maint", "change", "4", "--from", "now+1d")
        assert out.returncode == 0, out.stderr
        sent = fx.find("POST", "/api/v1/admin/maintenance/4")[-1]["body"]
        assert list(sent) == ["from"] and ISO_OFFSET_RE.fullmatch(sent["from"])


def test_maint_change_with_conflicts_exits_1_with_the_repeat_command(tmp_path):
    with fixture(tmp_path) as fx:
        fx.windows = maint_state_windows(fx.now)
        start = fx.now + 2 * 86400
        fx.maint_conflicts = [maint_conflict(126, "booking", "cancel", start, start + 7200)]
        out = fx.run("maint", "change", "4", "--for", "8h", "--reason", "driver update")
        assert out.returncode == 1 and out.stdout == ""
        lines = out.stderr.splitlines()
        assert lines[1].endswith("would be cancelled")
        assert lines[-1] == "  dibs maint change 4 --for 8h --reason 'driver update' --cancel-overlapping"
        assert len(fx.find("POST", "/api/v1/admin/maintenance/4")) == 1
        out = fx.run("maint", "change", "4", "--for", "8h", "--cancel-overlapping")
        assert out.returncode == 0, out.stderr
        assert fx.find("POST", "/api/v1/admin/maintenance/4")[-1]["body"] == {"for": "8h", "cancel_overlapping": True}
        assert out.stdout.splitlines()[1].endswith(", cancelled")


def test_maint_cancel_and_end_hit_delete_with_expect(tmp_path):
    with fixture(tmp_path) as fx:
        fx.windows = maint_state_windows(fx.now)
        out = fx.run("maint", "cancel", "4")
        assert out.returncode == 0, out.stderr
        assert out.stdout.startswith("cancelled maintenance 4 from ")
        out = fx.run("maint", "end", "3")
        assert out.returncode == 0, out.stderr
        assert out.stdout.startswith("ended maintenance 3 at ")
        assert out.stdout.rstrip().endswith("logins are open again")
        deletes = [(r["method"], r["path"], r["query"], r["body"]) for r in fx.requests if r["method"] == "DELETE"]
        assert deletes == [
            ("DELETE", "/api/v1/admin/maintenance/4", {"expect": "scheduled"}, None),
            ("DELETE", "/api/v1/admin/maintenance/3", {"expect": "active"}, None),
        ]
        assert fx.windows == []


def test_maint_cancel_and_end_print_refusals(tmp_path):
    with fixture(tmp_path) as fx:
        fx.windows = maint_state_windows(fx.now)
        out = fx.run("maint", "cancel", "3")
        assert out.returncode == 1
        assert out.stderr.strip() == "dibs maint: maintenance 3 is active, not scheduled"
        out = fx.run("maint", "end", "4")
        assert out.returncode == 1
        assert out.stderr.strip() == "dibs maint: maintenance 4 is scheduled, not active"
        assert len(fx.windows) == 2


def test_render_maintenance_lines_for_active_and_scheduled():
    now = local_ts(2026, 10, 6, 14, 0)
    lines = ag.render_maintenance(maint_state_windows(now), now)
    assert lines == [
        "Maintenance now until Tue 06 Oct 15:00: kernel update, logins are closed",
        "Maintenance Thu 08 Oct 14:00 to Thu 08 Oct 18:00 (in 2d): driver update",
    ]
    assert ag.render_maintenance([], now) == []


def test_status_shows_maintenance_lines_above_the_cards():
    now = local_ts(2026, 10, 6, 14, 0)
    state = sample_state(now)
    state["maintenance"] = maint_state_windows(now)
    lines = ag.render_status(state, sample_items(now), 0, now)
    assert lines[0] == "Maintenance now until Tue 06 Oct 15:00: kernel update, logins are closed"
    assert lines[1].startswith("Maintenance Thu 08 Oct 14:00 to ") and "(in 2d): driver update" in lines[1]
    assert lines[2] == "" and lines[3].startswith("GPU ")
    del state["maintenance"]
    lines = ag.render_status(state, sample_items(now), 0, now)
    assert lines[0].startswith("GPU ") and not any(line.startswith("Maintenance") for line in lines)
    state["maintenance"] = []
    assert ag.render_status(state, sample_items(now), 0, now)[0].startswith("GPU ")


def test_bare_view_shows_maintenance_end_to_end(tmp_path):
    with fixture(tmp_path) as fx:
        lines = fx.run().stdout.splitlines()
        assert lines[0].startswith("GPU ")
        fx.state["maintenance"] = maint_state_windows(fx.now)
        out = fx.run()
        assert out.returncode == 0, out.stderr
        lines = out.stdout.splitlines()
        assert re.fullmatch(r"Maintenance now until .*: kernel update, logins are closed", lines[0]), lines
        assert re.fullmatch(r"Maintenance .* to .* \(in 2d\): driver update", lines[1]), lines
        assert lines[3].startswith("GPU ")


def main():
    tests = [(n, f) for n, f in sorted(globals().items(), key=lambda kv: kv[0]) if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        kwargs = {}
        if "tmp_path" in inspect.signature(fn).parameters:
            kwargs["tmp_path"] = pathlib.Path(tempfile.mkdtemp(prefix="dibs-"))
        try:
            fn(**kwargs)
            print(f"ok    {name}")
        except Exception:
            failed += 1
            print(f"FAIL  {name}")
            traceback.print_exc()
        finally:
            if kwargs:
                shutil.rmtree(kwargs["tmp_path"], ignore_errors=True)
    print(f"{len(tests) - failed} passed, {failed} failed")
    return 1 if failed else 0


def test_version_is_the_newest_changelog_entry():
    r = subprocess.run(
        [sys.executable, str(ROOT / "bin/dibs"), "--version"], capture_output=True, text=True, check=True
    )
    newest = re.search(r"^## (\S+)$", (ROOT / "CHANGELOG.md").read_text(), re.M).group(1)
    assert r.stdout == f"dibs {newest}\n"


CORES = {
    "job": 201,
    "cpus": 8,
    "cores": 4,
    "held_by": "",
    "cpu_list": "2-5,18-21",
    "mem_gb": 20,
    "state": "active",
}


ONE_CPU = str(min(os.sched_getaffinity(0)))
CPU_PROBE = "import os; print(os.environ.get('DIBS_CPUS'), sorted(os.sched_getaffinity(0)))"


def run_reading(fx, seconds, *args):
    """Run the command line with seconds as the time it reads again for the CPUs of a claim."""
    code = f"import sys, cli\ncli.ag.CORES_READ_S = {seconds}\nsys.exit(cli.ag.main(sys.argv[1:]))"
    env = dict(fx.env, PYTHONPATH=str(ROOT / "test"), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True, env=env)


def with_cores(fx, job_id, **over):
    """Give claim job_id of the fixture cores, in its item and in the state."""
    cores = dict(CORES, **over)
    next(i for i in fx.items if i["id"] == job_id)["cores"] = cores
    card = any(c["id"] == job_id for c in fx.state["claims"])
    fx.state["cores"] = [dict(cores, id=job_id, user="alice", card=card, start=fx.now, end=fx.now + 3600)]


def test_claimed_cores_show_everywhere(tmp_path):
    with fixture(tmp_path) as fx:
        with_cores(fx, 123)
        row = re.search(r"^ *123 .*$", fx.run("bookings").stdout, re.M).group(0)
        assert "8 (2-5,18-21)  20 GB" in row
        row = re.search(r"^ *123 .*$", fx.run().stdout, re.M).group(0)
        assert "8 (2-5,18-21)  20 GB" in row
        assert fx.run("env", "123").stdout == f"export CUDA_VISIBLE_DEVICES={UUID0}\nexport DIBS_CPUS=2-5,18-21\n"


def test_cores_alone_show_without_a_card(tmp_path):
    with fixture(tmp_path) as fx:
        fx.items.append(item(300, "alice", "claim", 0, "active", fx.now, fx.now + 3600, mine=True, card=None))
        with_cores(fx, 300)
        assert re.search(r"^ *300  claim .* 8 \(2-5,18-21\)  20 GB  active", fx.run().stdout, re.M)
        assert fx.run("env", "300").stdout == "export DIBS_CPUS=2-5,18-21\n"
        done = fx.run("wait", "300")
        assert (done.returncode, done.stdout) == (0, "claim 300 is active: 8 CPUs (4 cores): 2-5,18-21\n")


def test_a_refused_second_job_takes_the_card_part_with_it(tmp_path):
    with fixture(tmp_path) as fx:
        refuse = tmp_path / "refuse"
        refuse.write_text(f'#!/bin/sh\ncase "$*" in *cpu-claim*) echo no >&2; exit 1;; esac\nexec {fx.sbatch} "$@"\n')
        refuse.chmod(0o755)
        env = dict(os.environ, DIBS_SOCKET=fx.path, DIBS_CLIENT_CONF=NO_CONF, DIBS_SBATCH=str(refuse))
        argv = [sys.executable, SCRIPT, "claim", "4", "--cpus", "8", "--mem", "20", "--for", "1h"]
        done = subprocess.run(argv, capture_output=True, text=True, env=env, check=False)
        assert done.returncode == 1 and "nothing was submitted" in done.stderr
        [card] = fx.sbatch_calls()
        assert "--comment=gpu:4" in card and "--hold" in card
        assert len(fx.find("DELETE", "/api/v1/claims/200")) == 1


def test_a_command_runs_on_its_cpus_when_the_state_lacks_them(tmp_path):
    with fixture(tmp_path) as fx:
        for gb in ("0", "4"):
            fx.unlisted_reads = 3
            probe = ("--", sys.executable, "-c", CPU_PROBE)
            done = run_reading(fx, 60, "claim", gb, "--cpus", "1", "--for", "1h", *probe)
            assert (done.returncode, done.stdout) == (0, f"{ONE_CPU} [{ONE_CPU}]\n"), done.stderr
            assert "cores" not in fx.state


def test_a_command_does_not_run_while_its_cpus_are_unknown(tmp_path):
    with fixture(tmp_path) as fx:
        fx.unlisted_reads = 1000
        ran = tmp_path / "ran"
        done = run_reading(fx, 0, "claim", "0", "--cpus", "1", "--for", "1h", "--", "touch", str(ran))
        assert done.returncode == 1 and not ran.exists()
        assert "the CPUs of claim 200 are still unknown" in done.stderr and "touch was not run" in done.stderr
        assert len(fx.find("DELETE", "/api/v1/claims/200")) == 1


def test_wait_runs_its_command_on_the_cpus_or_not_at_all(tmp_path):
    with fixture(tmp_path) as fx:
        fx.items.append(item(300, "alice", "claim", 0, "active", fx.now, fx.now + 3600, mine=True, card=None))
        with_cores(fx, 300, cpu_list=ONE_CPU)
        del fx.state["cores"]
        wait = ("wait", "--exec", "300", "--", sys.executable, "-c", CPU_PROBE)
        fx.unlisted_reads = 3
        done = run_reading(fx, 60, *wait)
        assert done.returncode == 0 and done.stdout.endswith(f"\n{ONE_CPU} [{ONE_CPU}]\n"), done.stdout
        fx.unlisted_reads = 1000
        done = run_reading(fx, 0, *wait)
        assert done.returncode == 1 and "was not run" in done.stderr and "[" not in done.stdout
        assert run_reading(fx, 0, "wait", "300").returncode == 1


def test_env_prints_the_cpus_or_fails(tmp_path):
    with fixture(tmp_path) as fx:
        with_cores(fx, 123)
        del fx.state["cores"]
        for argv in (("env", "123"), ("env",)):
            fx.unlisted_reads = 3
            done = run_reading(fx, 60, *argv)
            assert done.returncode == 0 and done.stdout.endswith("export DIBS_CPUS=2-5,18-21\n"), argv
            fx.unlisted_reads = 1000
            done = run_reading(fx, 0, *argv)
            assert (done.returncode, done.stdout) == (1, ""), argv
            assert "the CPUs of claim 123 are still unknown" in done.stderr


def test_cores_of_somebody_else_never_show_on_a_claim(tmp_path):
    with fixture(tmp_path) as fx:
        fx.state["cores"] = [dict(CORES, id=123, user="bob", card=True, start=fx.now, end=fx.now + 3600)]
        assert "2-5,18-21" not in fx.run().stdout
        assert "DIBS_CPUS" not in fx.run("env", "123").stdout


if __name__ == "__main__":
    sys.exit(main())
