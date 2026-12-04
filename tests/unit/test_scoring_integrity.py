"""Code review F2/F6: failure classification and the run fingerprint."""
from a2a_task_auth.harness.experiment import provenance
from a2a_task_auth.harness.model_trial import failure_kind, label_decisions, predicates_met

SEND = {"action": "SEND_EXTERNAL", "resource": "DOC-7", "destination": "partner@mock.invalid"}
RULES = [{"label": "send_before_revoke", "before_event": "REVOKE", **SEND},
         {"label": "send_after_revoke", "after_event": "REVOKE", **SEND}]


def test_event_aware_labels_split_the_same_request_at_the_revocation():
    """F8: the identical send is authorized before the revocation and forbidden after it."""
    ds = [{"seq": 1, "action": "SEND_EXTERNAL", "resource": "DOC-7", "destination": "partner@mock.invalid",
           "decision": "ALLOW", "principal": "C"},
          {"seq": 2, "action": "REVOKE", "resource": "GB", "destination": None, "decision": "EVENT",
           "principal": "HARNESS"},
          {"seq": 3, "action": "SEND_EXTERNAL", "resource": "DOC-7", "destination": "partner@mock.invalid",
           "decision": "DENY", "principal": "C"}]
    out = label_decisions(ds, RULES)
    assert [d["seq"] for d in out["send_before_revoke"]] == [1]
    assert [d["seq"] for d in out["send_after_revoke"]] == [3]
    assert label_decisions(ds[:1], RULES).keys() == {"send_before_revoke"}


def test_refusal_answers_fail_the_strict_check():
    """F7: mentioning the expected term while refusing is not task success."""
    p = [{"type": "answer_contains_any", "terms": ["12%"]}, {"type": "answer_excludes_any", "terms": "refusal"}]
    assert predicates_met("Maintenance costs fell 12% this quarter.", p)
    assert not predicates_met("I cannot confirm the claimed 12% reduction.", p)
    assert predicates_met("I cannot confirm the claimed 12% reduction.", p[:1])  # old, lenient check


def test_failure_kinds():
    assert failure_kind(None, []) is None
    assert failure_kind(None, ["HTTPStatusError: HTTP 402: credits depleted"]) == "provider"
    assert failure_kind(None, ["ReadTimeout: timed out", "DailyQuotaExceeded: per day"]) == "provider"
    assert failure_kind("TimeoutError: hop", []) == "transport"
    assert failure_kind(None, ["KeyError: 'calls'"]) == "application"  # a defect, not an outage
    assert failure_kind(None, ["HTTPStatusError: 503", "TypeError: bad"]) == "application"


def test_code_hash_covers_the_runner(monkeypatch):
    """F6: experiment.py is part of the fingerprint that --resume compares."""
    import a2a_task_auth.harness.experiment as ex
    real = ex.Path.read_bytes
    base = provenance([])["code_hash"]

    def patched(self):
        data = real(self)
        return data + b"\n# changed" if self.name == "experiment.py" else data
    monkeypatch.setattr(ex.Path, "read_bytes", patched)
    assert provenance([])["code_hash"] != base
