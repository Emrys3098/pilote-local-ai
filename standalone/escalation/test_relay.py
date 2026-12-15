"""Offline tests of the relay logic (no model needed): python -m pytest standalone/escalation -q"""
import relay


class FakeChat:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, model, system, content, max_tokens, think=None):
        self.calls.append((model, content))
        return self.answers.pop(0)


def setup(monkeypatch, answers):
    fake = FakeChat(answers)
    monkeypatch.setattr(relay, "_ollama_chat", fake)
    monkeypatch.setattr(relay, "_ollama_unload_all", lambda: None)
    monkeypatch.setattr(relay, "_worker_up", lambda *a, **k: True)
    events = []
    monkeypatch.setattr(relay, "_sh", lambda cmd: events.append(cmd))
    monkeypatch.setattr(relay, "WORKER_STOP", "stop-worker")
    monkeypatch.setattr(relay, "WORKER_START", "start-worker")
    return fake, events


def test_first_senior_solves(monkeypatch):
    fake, events = setup(monkeypatch, ["x" * 300 + "\nVERDICT: SOLVED"])
    analysis, source = relay.think_harder("brief")
    assert source == relay.SENIOR_1 and "VERDICT" not in analysis and len(fake.calls) == 1
    assert events == ["stop-worker", "start-worker"]


def test_relay_to_second_with_failed_attempt(monkeypatch):
    fake, events = setup(monkeypatch, ["tried A " * 50 + "\nVERDICT: NOT SOLVED", "use B"])
    analysis, source = relay.think_harder("brief")
    assert source == relay.SENIOR_2 and analysis == "use B"
    assert "do NOT copy it" in fake.calls[1][1] and "tried A" in fake.calls[1][1]
    assert events == ["stop-worker", "start-worker"]          # ONE pause for both seniors


def test_worker_restarted_even_on_crash(monkeypatch):
    fake, events = setup(monkeypatch, [])
    def boom(*a, **k):
        raise RuntimeError("out of memory")
    monkeypatch.setattr(relay, "_ollama_chat", boom)
    try:
        relay.think_harder("brief")
    except RuntimeError:
        pass
    assert events[-1] == "start-worker"


def test_short_answer_is_a_failure():
    assert relay.failed("ok") and not relay.failed("y" * 300)
    assert relay.failed("y" * 300 + "\nVERDICT: NON RÉSOLU")      # the original French verdicts still work
