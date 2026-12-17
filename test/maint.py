"""Window tick, hand verbs and conf handling of dibs-maint, running the real script on temp files."""

import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "sbin/dibs-maint"
MIN = 60


class Box:
    """Temp paths and environment for dibs-maint, with a terminal file standing in for a pty."""

    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.nologin = self.tmp / "nologin"
        self.mark = self.tmp / "mark"
        self.state = self.tmp / "state"
        self.windows = self.tmp / "windows"
        self.tty = self.tmp / "tty"
        self.tty.write_text("")

    def env(self):
        return {
            **os.environ,
            "DIBS_MAINT_NOLOGIN": str(self.nologin),
            "DIBS_MAINT_MARK": str(self.mark),
            "DIBS_MAINT_STATE": str(self.state),
            "DIBS_MAINT_WINDOWS": str(self.windows),
            "DIBS_MAINT_TTYS": str(self.tty),
            "DIBS_MAINT_SLURM": "0",
            "DIBS_MAINT_LOGOUT": "0",
            "DIBS_MAINT_PAUSE": "0",
            "DIBS_MAINT_GRACE": "0",
        }

    def run(self, *args):
        return subprocess.run(["bash", str(SCRIPT), *args], env=self.env(), capture_output=True, text=True, timeout=60)

    def tick(self):
        r = self.run("tick")
        assert r.returncode == 0, r.stderr
        return r

    def write(self, *lines):
        self.windows.write_text("".join(line + "\n" for line in lines))

    def heard(self):
        return self.tty.read_text()

    def warned(self, wid):
        return (self.state / f"warned-{wid}").read_text().strip()


def box_test(fn):
    def wrapper():
        with tempfile.TemporaryDirectory() as tmp:
            fn(Box(tmp))

    wrapper.__name__ = fn.__name__
    return wrapper


def window(wid, start_in, end_in, reason="driver update"):
    now = int(time.time())
    return f"{wid} {now + start_in} {now + end_in} {reason}"


@box_test
def test_tick_sends_the_smallest_warn_step_once(box):
    line = window(1, 50 * MIN, 110 * MIN)
    box.write(line)
    box.tick()
    heard = box.heard()
    assert "maintenance starts in 1 hour (" in heard, heard
    assert "driver update. New logins close and everyone is logged out then. Save your work." in heard
    assert box.warned(1) == f"{line.split()[1]} 60"
    box.tick()
    assert box.heard() == heard


@box_test
def test_window_scheduled_late_skips_the_steps_already_past(box):
    box.write(window(2, 3 * MIN, 63 * MIN))
    box.tick()
    heard = box.heard()
    assert "starts in 5 minutes" in heard
    assert heard.count("***") == 2
    assert "24 hours" not in heard and "1 hour" not in heard and "15 minutes" not in heard


@box_test
def test_first_step_reads_as_24_hours(box):
    box.write(window(3, 20 * 60 * MIN, 21 * 60 * MIN))
    box.tick()
    assert "starts in 24 hours (" in box.heard()


@box_test
def test_moved_start_rearms_the_warnings(box):
    box.write(window(1, 50 * MIN, 110 * MIN))
    box.tick()
    box.write(window(1, 10 * MIN, 70 * MIN))
    box.tick()
    assert "starts in 15 minutes" in box.heard()
    assert box.warned(1).endswith(" 15")
    sent = box.heard()
    box.tick()
    assert box.heard() == sent


@box_test
def test_window_start_closes_logins_and_marks_it(box):
    box.write(window(7, -10, 60 * MIN, "disk swap"))
    box.tick()
    text = box.nologin.read_text()
    assert " is in maintenance until " in text and "disk swap" in text
    assert text.endswith("Logins are closed, try again later.\n")
    assert box.mark.read_text().strip() == "7"
    assert "maintenance has started and lasts until" in box.heard()
    assert "everyone is being logged out" in box.heard()


@box_test
def test_window_with_a_long_non_ascii_reason_still_closes_logins(box):
    reason = "\u00e4\u00f6\u00fc\u00df " * 99
    assert len(reason) <= 500 < len(reason.encode())
    box.write(window(8, -10, 60 * MIN, reason.strip()))
    box.tick()
    assert box.mark.read_text().strip() == "8"
    assert reason.strip() in box.nologin.read_text()


@box_test
def test_boot_closes_logins_quietly_and_the_first_tick_starts_the_window(box):
    box.write(window(7, -10, 60 * MIN, "disk swap"))
    assert box.run("boot").returncode == 0
    assert "disk swap" in box.nologin.read_text() and box.mark.read_text().strip() == "boot"
    assert box.heard() == ""
    box.tick()
    assert box.mark.read_text().strip() == "7"
    assert "maintenance has started" in box.heard()


@box_test
def test_boot_leaves_logins_open_without_a_running_window(box):
    box.write(window(7, 10 * MIN, 60 * MIN))
    assert box.run("boot").returncode == 0
    assert not box.nologin.exists() and not box.mark.exists()


@box_test
def test_tick_reopens_logins_when_the_window_closed_at_boot_is_gone(box):
    box.write(window(7, -10, 60 * MIN))
    box.run("boot")
    box.write()
    box.tick()
    assert not box.nologin.exists() and not box.mark.exists()
    assert "Logins are open again" in box.heard()


@box_test
def test_extended_end_rewrites_nologin_and_announces_it(box):
    box.write(window(7, -10, 60 * MIN))
    box.tick()
    before = box.nologin.read_text()
    now = int(time.time())
    start = int(box.windows.read_text().split()[1])
    box.write(f"7 {start} {now + 5 * 3600} driver update")
    box.tick()
    assert box.nologin.read_text() != before
    assert "maintenance now lasts until" in box.heard()
    assert box.mark.read_text().strip() == "7"


@box_test
def test_window_dropping_out_of_the_file_reopens_logins(box):
    box.write(window(7, -10, 60 * MIN))
    box.tick()
    box.write()
    box.tick()
    assert not box.nologin.exists() and not box.mark.exists()
    assert "Logins are open again" in box.heard()
    assert not (box.state / "warned-7").exists()


@box_test
def test_malformed_and_expired_lines_are_ignored(box):
    now = int(time.time())
    box.write(
        "garbage",
        "1 2 3",
        f"4 {now - 7200} {now - 3600} long gone",
        f"5 {now + 900} {now + 600} backwards",
        f"6 {now + 900} {now + 4000}",
        f"x {now + 900} {now + 4000} bad id",
        f"8 {now + 900}\t{now + 4000} tab",
        window(9, 14 * MIN, 60 * MIN, "real one"),
    )
    box.tick()
    assert sorted(p.name for p in box.state.glob("warned-*")) == ["warned-9"]
    out = box.run("status").stdout
    assert "next:   9 starts" in out and "real one" in out


@box_test
def test_end_refuses_a_scheduled_window_and_force_leaves_it_alone(box):
    box.write(window(7, -10, 60 * MIN))
    box.tick()
    r = box.run("end")
    assert r.returncode == 1
    assert "window 7 is scheduled until " in r.stderr
    assert "end it with dibs maint end 7, or dibs-maint end --force when the dashboard is down" in r.stderr
    assert box.nologin.exists() and box.mark.exists()
    r = box.run("end", "--force")
    assert r.returncode == 0, r.stderr
    assert not box.nologin.exists() and not box.mark.exists()
    assert (box.state / "skip-7").exists()
    box.tick()
    assert not box.nologin.exists() and not box.mark.exists()
    box.write()
    box.tick()
    assert not (box.state / "skip-7").exists()


@box_test
def test_tick_leaves_a_nologin_written_by_hand_alone(box):
    box.nologin.write_text("down for a disk swap\n")
    box.tick()
    assert box.nologin.read_text() == "down for a disk swap\n" and not box.mark.exists()
    assert box.run("end").returncode == 0
    assert not box.nologin.exists()


@box_test
def test_status_shows_logins_active_next_and_warnings(box):
    out = box.run("status").stdout
    assert out.splitlines()[0] == "logins: open"
    assert "next:   none" in out
    box.write(window(1, -10, 60 * MIN, "now one"), window(2, 50 * MIN, 110 * MIN, "later one"))
    box.tick()
    out = box.run("status").stdout
    assert out.splitlines()[0] == "logins: closed"
    assert "window: 1 active until " in out and "now one" in out
    assert "next:   2 starts " in out and "later one" in out
    assert "warned: window 2 at 60 minutes before " in out


@box_test
def test_usage_explains_every_verb(box):
    r = box.run()
    assert r.returncode == 2
    for verb in ("tick", "boot", "end [--force]", "warn MIN", "say TEXT", "status"):
        assert f"dibs-maint {verb}" in r.stdout, verb
    assert "--force" in r.stdout and "dibs maint end" in r.stdout
    assert box.run("bogus").returncode == 2
    assert box.run("run").returncode == 2
    assert box.run("begin").returncode == 2
    assert "dibs-maint begin" not in r.stdout
    assert box.run("end", "now").returncode == 2
    assert box.run("warn", "soon").returncode == 2


@box_test
def test_tick_twice_changes_nothing(box):
    box.write(window(1, -10, 60 * MIN), window(2, 50 * MIN, 110 * MIN))
    box.tick()
    snapshot = (box.heard(), box.nologin.read_text(), box.mark.read_text(), box.warned(2))
    box.tick()
    assert (box.heard(), box.nologin.read_text(), box.mark.read_text(), box.warned(2)) == snapshot


@box_test
def test_padded_numbers_and_unusual_files_do_not_stop_the_tick(box):
    now = int(time.time())
    box.write("1 009999999999 019999999999 padded", window(9, 14 * MIN, 60 * MIN, "real\u009b31m one"))
    assert box.tick().returncode == 0
    assert "next:   9 starts" in box.run("status").stdout and "real31m one" in box.heard()
    box.windows.unlink()
    os.mkfifo(box.windows)
    assert box.tick().returncode == 0
    box.windows.unlink()
    (box.tmp / "linked").write_text(f"4 {now - 60} {now + 600} linked\n")
    box.windows.symlink_to(box.tmp / "linked")
    assert box.tick().returncode == 0 and not box.nologin.exists()


@box_test
def test_missing_windows_file_is_no_windows(box):
    box.tick()
    assert box.heard() == "" and not box.nologin.exists()


@box_test
def test_say_reaches_terminals_and_tick_needs_root_without_overrides(box):
    assert box.run("say", "hello", "there").returncode == 0
    assert "hello there" in box.heard()
    env = {k: v for k, v in box.env().items() if k not in ("DIBS_MAINT_NOLOGIN", "DIBS_MAINT_MARK")}
    r = subprocess.run(["bash", str(SCRIPT), "tick"], env=env, capture_output=True, text=True, timeout=60)
    if os.getuid() != 0:
        assert r.returncode == 1 and "run as root" in r.stderr


def conf_run(box, text, mode=0o600, env_drop=(), env_add=None, *args):
    conf = box.tmp / "maint.conf"
    conf.write_text(text)
    conf.chmod(mode)
    env = {k: v for k, v in box.env().items() if k not in env_drop}
    env.update({"DIBS_MAINT_CONF": str(conf), **(env_add or {})})
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)


@box_test
def test_conf_file_supplies_settings_and_the_environment_wins(box):
    box.write(window(1, 50 * MIN, 110 * MIN))
    other = box.tmp / "other-windows"
    other.write_text("")
    r = conf_run(
        box,
        f'# comment\nDIBS_MAINT_WINDOWS="{other}"\nDIBS_MAINT_WARN=60 5\nDIBS_MAINT_BOGUS=1\n',
        0o600,
        ("DIBS_MAINT_WINDOWS",),
        None,
        "status",
    )
    assert r.returncode == 0 and "next:   none" in r.stdout, r.stdout + r.stderr
    r = conf_run(box, f"DIBS_MAINT_WINDOWS={other}\n", 0o600, (), None, "status")
    assert "next:   1 starts" in r.stdout, r.stdout + r.stderr


@box_test
def test_conf_file_is_parsed_and_never_executed(box):
    marker = box.tmp / "executed"
    r = conf_run(
        box,
        f"DIBS_MAINT_CLI=$(touch {marker})\nDIBS_MAINT_WARN=`touch {marker}`\ntouch {marker}\n",
        0o600,
        (),
        None,
        "status",
    )
    assert r.returncode == 0 and not marker.exists(), r.stderr


@box_test
def test_conf_file_writable_by_group_or_others_is_ignored_with_a_warning(box):
    box.write(window(1, 50 * MIN, 110 * MIN))
    other = box.tmp / "other-windows"
    other.write_text("")
    r = conf_run(
        box,
        f"DIBS_MAINT_WINDOWS={other}\n",
        0o660,
        ("DIBS_MAINT_WINDOWS",),
        {"DIBS_MAINT_WINDOWS": str(box.windows)},
        "status",
    )
    assert "ignoring" in r.stderr and "next:   1 starts" in r.stdout, r.stdout + r.stderr
    r = conf_run(box, "DIBS_MAINT_CLI=other\n", 0o602, (), None)
    assert "ignoring" in r.stderr and "dibs maint end" in r.stdout


@box_test
def test_conf_file_not_owned_by_root_is_ignored_without_the_overrides(box):
    if os.getuid() == 0:
        return
    drop = ("DIBS_MAINT_NOLOGIN", "DIBS_MAINT_MARK", "DIBS_MAINT_STATE")
    r = conf_run(box, "DIBS_MAINT_CLI=other\n", 0o600, drop, None, "status")
    assert "ignoring" in r.stderr and "uid 0" in r.stderr


@box_test
def test_usage_names_the_script_and_the_cli_it_was_given(box):
    link = box.tmp / "site-maint"
    link.symlink_to(SCRIPT)
    r = subprocess.run(
        ["bash", str(link)], env={**box.env(), "DIBS_MAINT_CLI": "gpu"}, capture_output=True, text=True, timeout=60
    )
    assert r.returncode == 2 and "site-maint tick" in r.stdout and "gpu maint end ID" in r.stdout
    assert "dibs-maint" not in r.stdout


@box_test
def test_notify_command_receives_one_json_object_for_admins(box):
    got = box.tmp / "got.json"
    exe = box.tmp / "notify"
    exe.write_text(f"#!/bin/sh\ncat > {got}\n")
    exe.chmod(0o755)
    funcs = subprocess.run(
        ["sed", "-n", "/^notify_admins()/,/^}/p", str(SCRIPT)], capture_output=True, text=True
    ).stdout
    r = subprocess.run(
        [
            "bash",
            "-c",
            f'{funcs}\nNOTIFY="$1" HOST=box1 NAME=dibs-maint notify_admins "box1: still running"',
            "x",
            str(exe),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr
    assert json.loads(got.read_text()) == {
        "to": "admins",
        "subject": "maintenance logout",
        "text": "box1: still running",
        "host": "box1",
    }


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("ok  ", name)
        except Exception:
            failed += 1
            traceback.print_exc()
            print("FAIL", name)
    print(f"{len(tests) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
