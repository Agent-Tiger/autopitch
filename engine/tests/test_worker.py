"""The job worker and the personal (visitor) transport. Offline: no network, no model."""
from __future__ import annotations

import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

import connect
import worker_core as W


class Reply:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self.text = json.dumps(body if body is not None else {})

    def json(self):
        return json.loads(self.text)


def site(replies):
    t = W.SiteTransport("https://example.test", "apw_secret", "me")
    calls = []

    def post(url, json=None, **kw):  # noqa: A002
        calls.append((url.rsplit("/", 1)[1], json, kw))
        return replies.pop(0)

    t.s.post = post
    return t, calls


def run(**kw):
    return {"id": str(uuid.uuid4()), "kind": "screen", "backend": "none", "params": {"tickers": ["AAPL"]}, **kw}


def test_token_only_goes_over_https():
    with pytest.raises(ValueError):
        W.SiteTransport("http://example.test", "t", "me")
    assert W.SiteTransport("http://localhost:3000", "t", "me")


def test_claim_rejects_unsafe_jobs():
    for bad in (run(backend="api"), run(id="../../etc")):
        t, _ = site([Reply(body={"run": bad})])
        with pytest.raises((RuntimeError, ValueError)):
            t.claim()
    ok = run()
    t, calls = site([Reply(body={"run": ok}), Reply(body={"run": None})])
    assert t.claim() == ok and t.claim() is None
    assert calls[0][0] == "claim" and calls[0][2]["allow_redirects"] is False


def test_revoked_token_stops_the_worker():
    t, _ = site([Reply(401)])
    with pytest.raises(W.AuthError):
        t.claim()


def test_ideas_are_sent_one_per_request():
    t, calls = site([Reply(), Reply()])
    t.save_ideas(run(), [{"idea_key": "A-b0"}, {"idea_key": "B-b0"}])
    assert [c[0] for c in calls] == ["idea", "idea"]


@pytest.mark.parametrize("params", [
    {"tickers": ["AAPL; rm -rf /"]}, {"tickers": ["--all"]}, {"tickers": ["A"] * 151},
    {"tickers": ["AAPL"], "mandate": "../x.json"},
])
def test_build_command_rejects_bad_params(params):
    with pytest.raises(ValueError):
        W.build_command(run(params=params), Path("x"))


def test_build_command_ignores_unknown_sectors():
    cmd = W.build_command(run(params={"sectors": ["tmt", "$(boom)"]}), Path("x"))
    assert cmd[-6:] == ["screen", "--all", "--sectors", "tmt", "--top", "200"]


def test_job_environment_holds_no_secrets(monkeypatch):
    for k in W.SECRET_ENV:
        monkeypatch.setenv(k, "x")
    env = W.Job(None, run(backend="cli"), "your", "me").env()
    assert not set(W.SECRET_ENV) & set(env) and env["AUTOPITCH_BACKEND"] == "cli"


def test_cancel_stops_the_whole_process_tree(tmp_path):
    """The command line starts the research as a child; a cancel must end both."""
    beat = tmp_path / "beat"
    child = f"import time,pathlib\nwhile True: pathlib.Path({str(beat)!r}).write_text(str(time.time())); time.sleep(0.1)"
    parent = f"import subprocess,sys; subprocess.run([sys.executable, '-c', {child!r}])"
    proc = subprocess.Popen([sys.executable, "-c", parent], start_new_session=sys.platform != "win32")
    for _ in range(100):
        if beat.exists():
            break
        time.sleep(0.1)
    W.kill_tree(proc)
    proc.wait(timeout=30)
    time.sleep(0.5)
    last = beat.read_text()
    time.sleep(0.6)
    assert beat.read_text() == last


def test_idle_backoff_then_exit():
    assert connect.poll_delay(0, False) == connect.POLL_S
    assert connect.poll_delay(connect.BACKOFF_AFTER_S, False) == connect.IDLE_POLL_S
    assert connect.poll_delay(connect.EXIT_AFTER_S, False) is None
    assert connect.poll_delay(connect.EXIT_AFTER_S * 9, True) == connect.IDLE_POLL_S


def test_idea_rows_carry_the_research_trail():
    bundle = {"ideas": [{"id": "ABC-b0", "ticker": "ABC", "summary": {"verify": {"n_claims": 2}},
                         "pitch": {"direction": "long", "price": 10, "scenarios": {"base": {"price": 12}}},
                         "attack": {"severity": 4}, "fact_check": [{"verdict": "SUPPORTED"}],
                         "stats": {"sources_read": 9}}], "cost": {"ABC": {"usd": 3}}}
    row = W.idea_rows(bundle)[0]
    assert row["scenarios"]["base"]["price"] == 12 and row["verify"]["n_claims"] == 2
    assert row["extras"]["attack"]["severity"] == 4 and row["extras"]["fact_check"]
    assert row["extras"]["stats"]["sources_read"] == 9 and "published" not in row
