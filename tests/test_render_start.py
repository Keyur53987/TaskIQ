import pytest
from scripts.render_start import command


def test_render_port_is_respected(monkeypatch):
    monkeypatch.setenv("PORT", "10000")
    argv = command()
    assert argv[argv.index("--port") + 1] == "10000"
    assert argv[argv.index("--host") + 1] == "0.0.0.0"


@pytest.mark.parametrize("value", ["0", "65536", "invalid"])
def test_invalid_port_is_rejected(monkeypatch, value):
    monkeypatch.setenv("PORT", value)
    with pytest.raises(ValueError):
        command()


def test_shared_prototype_uses_one_web_process(monkeypatch):
    monkeypatch.setenv('RUN_DELIVERY_WORKER', 'true')
    argv = command()
    assert argv[argv.index('--workers') + 1] == '1'


def test_supervisor_stops_other_process_when_worker_exits(tmp_path):
    """Exercise actual subprocesses; do not leave an orphaned QA web process."""
    import subprocess
    import sys
    import time
    from scripts.render_start import supervise
    pid_file = tmp_path / 'child.pid'
    waiting = [sys.executable, '-c',
               'import os,sys,time;open(sys.argv[1],"w").write(str(os.getpid()));time.sleep(60)', str(pid_file)]
    exiting = [sys.executable, '-c', 'import time;time.sleep(1);raise SystemExit(7)']
    started = time.monotonic()
    assert supervise([waiting, exiting], shutdown_seconds=2) == 7
    assert time.monotonic() - started < 10
    assert pid_file.exists()
    if sys.platform != 'win32':
        import os
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)


def test_supervisor_cleans_up_when_second_process_cannot_start(tmp_path):
    import sys
    from scripts.render_start import supervise
    with pytest.raises(OSError):
        supervise([[sys.executable, '-c', 'import time;time.sleep(60)'],
                   [str(tmp_path / 'missing-executable')]], shutdown_seconds=2)
