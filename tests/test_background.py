from __future__ import annotations
import time
from ottercode.persistence.background import BackgroundRunner


def test_slow_detected():
    br = BackgroundRunner()
    assert br.should_run_background("bash", {"command": "pip install foo"})


def test_non_slow_not_background():
    br = BackgroundRunner()
    assert not br.should_run_background("bash", {"command": "echo hi"})


def test_start_and_collect(workspace):
    br = BackgroundRunner()
    def dispatch(name, inp):
        return "done-" + inp["command"]
    bg_id = br.start("bash", {"command": "sleep-done"}, dispatch)
    assert bg_id.startswith("bg_")
    # wait for completion
    for _ in range(50):
        notifs = br.collect()
        if notifs:
            assert "completed" in notifs[0]
            return
        time.sleep(0.1)
    assert False, "background result never collected"
