"""Tests for dibs-google-chat: Chat sender ids resolved through a sender command, failure notices through a notify command.

Run with pytest.
"""

import importlib.machinery
import importlib.util
import json
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "contrib/google-chat/dibs-google-chat"


def load(name, path):
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


chat = load("dibs_google_chat", SCRIPT)


def executable(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class Sender:
    """A real executable printing the given text, counting its runs."""

    def __init__(self, tmp_path, users=None, stdout=None, exit_code=0, sleep=0):
        self.dir = tmp_path
        self.runs = tmp_path / "runs"
        self.runs.write_text("")
        self.stdout = json.dumps(users) if stdout is None else stdout
        self.exit_code = exit_code
        self.sleep = sleep
        self.path = self.write()

    def write(self):
        (self.dir / "out.json").write_text(self.stdout)
        return executable(
            self.dir / "sender",
            f"echo x >> {self.runs}\nsleep {self.sleep}\ncat {self.dir / 'out.json'}\n"
            f"echo boom >&2\nexit {self.exit_code}\n",
        )

    def update(self, users):
        self.stdout = json.dumps(users)
        self.write()

    @property
    def hits(self):
        return len(self.runs.read_text().split())


class Chat:
    def __init__(self, messages):
        self.found = messages

    def messages(self, space, since):
        return self.found


def message(name, sender_id, text):
    return {
        "name": name,
        "createTime": "2026-11-17T10:00:00Z",
        "text": text,
        "sender": {"name": f"users/{sender_id}", "type": "HUMAN"},
    }


def senders(sender):
    return chat.Senders(str(sender.path))


def inbox_entries(inbox):
    return [json.loads(p.read_text()) for p in sorted(inbox.iterdir()) if not p.name.startswith(".")]


def resolve_fails(d, user_id):
    try:
        d.login(user_id)
    except RuntimeError as e:
        return str(e)
    raise AssertionError(f"{user_id} resolved")


def make_inbox(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    return inbox


def poll_one(tmp_path, sender, sender_id, text, state=None, d=None):
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    return chat.poll(
        Chat([message("spaces/s/messages/1", sender_id, text)]),
        d or senders(sender),
        "spaces/s",
        state or {"since": 0.0, "seen": {}},
        time.time(),
        str(inbox),
    ), inbox


def test_google_id_resolves_to_the_sender_command_login(tmp_path):
    sender = Sender(tmp_path, {"111": "alice", "222": "bob2", "333": None})
    d = senders(sender)
    assert d.login("222") == "bob2"
    assert d.login("111") == "alice"
    assert d.login("333") is None
    assert sender.hits == 1


def test_id_missing_from_the_object_is_an_error(tmp_path):
    assert "no user" in resolve_fails(senders(Sender(tmp_path, {"111": "alice"})), "999")


def test_unknown_id_reruns_the_command_once_per_poll(tmp_path):
    sender = Sender(tmp_path, {"111": "alice"})
    d = senders(sender)
    assert d.login("111") == "alice"
    sender.update({"111": "alice", "333": "carol"})
    d.start_poll()
    assert d.login("333") == "carol"
    assert sender.hits == 2
    resolve_fails(d, "444")
    resolve_fails(d, "555")
    assert sender.hits == 2
    d.start_poll()
    resolve_fails(d, "444")
    assert sender.hits == 3


def test_known_ids_are_served_from_the_cache(tmp_path):
    sender = Sender(tmp_path, {"111": "alice"})
    d = senders(sender)
    d.login("111")
    d.start_poll()
    d.login("111")
    assert sender.hits == 1


def test_nonzero_exit_raises_with_the_status(tmp_path):
    error = resolve_fails(senders(Sender(tmp_path, {"111": "alice"}, exit_code=3)), "111")
    assert "exit 3" in error and "boom" in error


def test_bad_json_and_non_object_output_raise(tmp_path):
    for out in ["not json", "[1, 2]", ""]:
        d = senders(Sender(tmp_path, stdout=out))
        try:
            d.login("111")
        except (RuntimeError, ValueError):
            continue
        raise AssertionError(f"{out!r} accepted")


def test_sender_command_timeout_fails_the_poll(tmp_path):
    chat.SENDER_TIMEOUT_S = 1
    try:
        d = senders(Sender(tmp_path, {"111": "alice"}, sleep=5))
        try:
            d.login("111")
        except subprocess.TimeoutExpired:
            return
        raise AssertionError("slow sender command accepted")
    finally:
        chat.SENDER_TIMEOUT_S = 60


def test_no_sender_command_fails_only_when_a_sender_is_needed(tmp_path):
    inbox = make_inbox(tmp_path)
    state = {"since": 0.0, "seen": {}}
    chat.poll(Chat([]), chat.Senders(""), "spaces/s", state, time.time(), str(inbox))
    assert "no sender command" in resolve_fails(chat.Senders(""), "111")


def test_poll_runs_the_sender_command_at_most_once(tmp_path):
    sender = Sender(tmp_path, {"111": "alice", "222": "bob"})
    inbox = make_inbox(tmp_path)
    msgs = [
        message("spaces/s/messages/1", "111", "approve 1"),
        message("spaces/s/messages/2", "222", "deny 2 no"),
        message("spaces/s/messages/3", "111", "approve 3"),
    ]
    chat.poll(Chat(msgs), senders(sender), "spaces/s", {"since": 0.0, "seen": {}}, time.time(), str(inbox))
    assert sender.hits == 1
    chat.poll(Chat([]), senders(sender), "spaces/s", {"since": 0.0, "seen": {}}, time.time(), str(inbox))
    assert sender.hits == 1


def test_poll_writes_inbox_entry_for_a_known_sender(tmp_path):
    new, inbox = poll_one(tmp_path, Sender(tmp_path, {"111": "alice"}), "111", "approve 7")
    assert inbox_entries(inbox) == [{"user": "alice", "action": "approve", "id": 7, "reason": ""}]
    assert "spaces/s/messages/1" in new["seen"]


def test_poll_writes_the_login_the_sender_command_gave(tmp_path):
    _, inbox = poll_one(tmp_path, Sender(tmp_path, {"111": "alice2"}), "111", "deny 7 no")
    assert [e["user"] for e in inbox_entries(inbox)] == ["alice2"]


def test_poll_ignores_a_sender_with_a_null_login(tmp_path):
    new, inbox = poll_one(tmp_path, Sender(tmp_path, {"999": None}), "999", "approve 7")
    assert inbox_entries(inbox) == []
    assert "spaces/s/messages/1" in new["seen"]


def test_poll_fails_on_an_id_the_sender_command_does_not_know(tmp_path):
    sender = Sender(tmp_path, {"111": "alice"})
    inbox = make_inbox(tmp_path)
    try:
        poll_one(tmp_path, sender, "777", "approve 7")
    except RuntimeError as e:
        assert "777" in str(e)
    else:
        raise AssertionError("unknown sender accepted")
    assert inbox_entries(inbox) == []
    assert sender.hits == 1


def test_poll_resolves_a_sender_added_since_the_last_run(tmp_path):
    sender = Sender(tmp_path, {"111": "alice"})
    inbox = make_inbox(tmp_path)
    d = senders(sender)
    state = {"since": 0.0, "seen": {}}
    chat.poll(Chat([message("spaces/s/messages/1", "111", "approve 1")]), d, "spaces/s", state, time.time(), str(inbox))
    sender.update({"111": "alice", "333": "carol"})
    chat.poll(Chat([message("spaces/s/messages/2", "333", "deny 2 no")]), d, "spaces/s", state, time.time(), str(inbox))
    assert [e["user"] for e in inbox_entries(inbox)] == ["alice", "carol"]


def test_failure_alerts_once_after_fifteen_minutes():
    state, notice = chat.failed({}, "boom", 1000.0)
    assert notice is None and state["failing_since"] == 1000.0
    state, notice = chat.failed(state, "boom", 1000.0 + 899)
    assert notice is None
    state, notice = chat.failed(state, "boom", 1000.0 + 900)
    assert notice and "15 min" in notice and "boom" in notice and state["alerted"]
    state, notice = chat.failed(state, "boom", 1000.0 + 2000)
    assert notice is None


def test_notify_command_gets_one_json_notice_for_admins(tmp_path):
    got = tmp_path / "got.json"
    exe = executable(tmp_path / "notify", f"cat > {got}\n")
    chat.notify(str(exe), "cannot read")
    msg = json.loads(got.read_text())
    assert msg["to"] == "admins" and msg["text"] == "cannot read" and msg["subject"] and msg["host"]


def test_notify_command_failure_is_logged_not_raised(tmp_path, capsys):
    exe = executable(tmp_path / "notify", "echo refused >&2\nexit 4\n")
    chat.notify(str(exe), "x")
    err = capsys.readouterr().err
    assert "exit 4" in err and "refused" in err
    chat.notify("", "only logged")
    assert "only logged" in capsys.readouterr().err


def test_main_reports_a_failing_run_through_the_notify_command(tmp_path):
    conf = tmp_path / "chat.conf"
    conf.write_text(
        "NOTIFY_WEBHOOK_URL=https://chat.googleapis.com/v1/spaces/AAA/messages?key=k\n"
        "NOTIFY_GOOGLE_SUBJECT=admin@example.org\nNOTIFY_SA_KEY=/nonexistent\n"
    )
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"since": time.time() - 3600, "seen": {}, "failing_since": time.time() - 1000}))
    got = tmp_path / "got.json"
    exe = executable(tmp_path / "notify", f"cat > {got}\n")
    r = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            "--conf",
            str(conf),
            "--state",
            str(state),
            "--inbox",
            str(tmp_path),
            "--notify-command",
            str(exe),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 1, r.stderr
    assert json.loads(got.read_text())["to"] == "admins"
    assert json.loads(state.read_text())["alerted"] is True


if __name__ == "__main__":
    import tempfile

    failed = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for n, f in tests:
        with tempfile.TemporaryDirectory() as d:
            try:
                f(Path(d))
            except Exception as e:
                failed += 1
                print(f"FAIL {n}: {e!r}")
    print(f"{len(tests) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
