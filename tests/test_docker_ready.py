"""Docker auto-start (D62): never launches a real app; every hook is injected."""
from __future__ import annotations

from repomedic import sandbox


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_already_running_does_not_launch():
    launched = []
    ok, info = sandbox.ensure_docker(available=lambda: (True, "29.0 linux"), launch_command=lambda: ["x"],
                                     launch=launched.append)
    assert ok and info == "29.0 linux" and launched == []


def test_starts_docker_desktop_and_waits_until_ready():
    clock, launched, msgs = Clock(), [], []
    answers = iter([(False, "pipe not found"), (False, "starting"), (False, "starting"), (True, "29.0 linux")])
    ok, info = sandbox.ensure_docker(available=lambda: next(answers), launch_command=lambda: ["Docker Desktop.exe"],
                                     launch=launched.append, clock=clock, sleep=clock.sleep, poll_s=3,
                                     on_status=msgs.append)
    assert ok and info == "29.0 linux"
    assert launched == [["Docker Desktop.exe"]]
    assert "starting Docker Desktop" in msgs[0] and "ready" in msgs[-1]


def test_gives_up_after_timeout_with_clear_advice():
    clock = Clock()
    ok, info = sandbox.ensure_docker(available=lambda: (False, "still starting"), launch_command=lambda: ["d"],
                                     launch=lambda c: None, clock=clock, sleep=clock.sleep, timeout_s=30, poll_s=3)
    assert not ok and "wasn't ready after 30 seconds" in info and "Start Docker Desktop yourself" in info
    assert clock.t >= 30


def test_no_known_way_to_start_says_so():
    ok, info = sandbox.ensure_docker(available=lambda: (False, "no daemon"), launch_command=lambda: None,
                                     launch=lambda c: (_ for _ in ()).throw(AssertionError("must not launch")))
    assert not ok and "can't start it automatically" in info and "without verification" in info


def test_launch_failure_is_reported():
    def bad(cmd):
        raise OSError("access denied")

    ok, info = sandbox.ensure_docker(available=lambda: (False, "x"), launch_command=lambda: ["d"], launch=bad)
    assert not ok and "could not be launched" in info and "access denied" in info
