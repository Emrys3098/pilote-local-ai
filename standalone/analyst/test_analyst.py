"""Offline tests (fake judges, no model): python -m pytest standalone/analyst -q"""
import analyst as A


def judge(score, verdict="DELIVER", defects=()):
    return lambda model, instr, ev: {"score": score, "verdict": verdict, "defects": list(defects), "summary": "s"}


def test_good_work_is_delivered():
    r = A.analyse("draw a red cat", A.Evidence(text="x"), judges=["g"], threshold=8, ask=judge(9))
    assert r.deliver and r.score == 9


def test_low_score_relaunches_with_critique():
    d = {"what": "cat colour", "expected": "red", "observed": "blue", "severity": "major"}
    r = A.analyse("draw a red cat", A.Evidence(), judges=["g"], threshold=8, ask=judge(5, "FIX", [d]))
    assert not r.deliver and "expected red, observed blue" in r.feedback_for_worker()


def test_blocking_defect_overrides_high_score():
    d = {"what": "login", "expected": "works", "observed": "crash", "severity": "blocking"}
    assert not A.analyse("site", A.Evidence(), judges=["g"], threshold=8, ask=judge(9, "DELIVER", [d])).deliver


def test_failing_tests_cap_the_score(tmp_path):
    ev = A.evidence_code(str(tmp_path), "exit 1")
    r = A.analyse("code", ev, judges=["g"], threshold=8, ask=judge(10))
    assert r.score == 4 and not r.deliver


def test_unreadable_judge_is_never_a_pass():
    r = A.analyse("x", A.Evidence(), judges=["g"], ask=lambda *a: None)
    assert r.verdict == "UNDETERMINED" and not r.deliver


def test_parse_is_strict():
    assert A.parse_judgement('<think>hm</think>{"score": 7, "verdict": "FIX", "defects": []}')["score"] == 7
    assert A.parse_judgement('{"score": 12, "verdict": "FIX"}') is None
    assert A.parse_judgement("looks great, 9/10") is None


def test_jurors_are_averaged():
    answers = iter([{"score": 8, "verdict": "DELIVER", "defects": []}, {"score": 6, "verdict": "FIX", "defects": []}])
    r = A.analyse("x", A.Evidence(), judges=["a", "b"], threshold=7, ask=lambda *a: next(answers))
    assert r.score == 7 and not r.deliver          # one juror says FIX → relaunch


def test_review_loop_relaunches_until_good():
    calls, scores = [], iter([4, 9])
    def produce(feedback):
        calls.append(feedback)
        return "work"
    ask = lambda *a: {"score": next(scores), "verdict": "DELIVER", "defects": [], "summary": ""}
    work, rev = A.review_loop(produce, "x", lambda w: A.Evidence(), judges=["g"], threshold=8, ask=ask)
    assert rev.deliver and calls[0] is None and "4" in calls[1]
