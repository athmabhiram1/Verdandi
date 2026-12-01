"""Task 10 (PRISSUE-71): constrained phrasing fixture tests (TDD RED).

Offline: no network, no Ollama required. The LLM/stylist path is injected
as a fake callable; the Ollama path is flag-gated and disabled by default.
"""

from __future__ import annotations


def _packet():
    return {
        "id": "det-1-160", "root": "B2", "onset": 150, "trigger": 160,
        "verdict": "diagnosed",
        "trace": [
            {"id": "ev-B2", "machine": "B2", "onset": 150,
             "onset_kind": "state", "own_state": "DOWN"},
            {"id": "ev-A1", "machine": "A1", "onset": 152,
             "onset_kind": "state", "own_state": "STARVED"},
        ],
        "paths": [{"id": "path-0", "nodes": ["B2", "A1"], "prob": 0.7}],
        "confidence": {"top1": 0.7},
        "flow": {},
    }


def _decision():
    return {"spec": "v1", "packet_id": "det-1-160", "machine": "B2",
            "machine_prob": 0.8, "fault_family": "drift", "family_prob": 0.75,
            "severity": "SEV3", "severity_prob": 0.9, "verdict": "decided"}


def _good_candidate():
    # Rephrased prose only; numbers/IDs copied verbatim from fixtures.
    return {
        "title": "B2 root cause at tick 150",
        "summary": ["B2 went DOWN at tick 150"],
        "findings": [
            {"claim": "B2 origin with probability 0.8", "evidence_ids": ["ev-B2"]},
            {"claim": "A1 starved after onset 152", "evidence_ids": ["ev-A1"]},
            {"claim": "causal path confidence 0.7", "evidence_ids": ["path-0"]},
        ],
        "actions": ["inspect root machine B2"],
    }


def test_schema_valid_candidate_passes_verifier():
    from src.phrase import extract_facts, verify

    facts = extract_facts(_packet(), _decision())
    ok, reason = verify(_good_candidate(), facts)
    assert ok, reason


def test_citations_subset_of_packet_ids():
    from src.phrase import extract_facts, verify

    facts = extract_facts(_packet(), _decision())
    assert set(facts["ids"]) >= {"det-1-160", "ev-B2", "ev-A1", "path-0"}
    ok, _ = verify(_good_candidate(), facts)
    assert ok
    bad = dict(_good_candidate(), findings=[
        {"claim": "B2 origin", "evidence_ids": ["ev-NOBODY"]}])
    ok, reason = verify(bad, facts)
    assert not ok and "citation" in reason


def test_numbers_diff_exact():
    from src.phrase import extract_facts, verify

    facts = extract_facts(_packet(), _decision())
    ok, _ = verify(_good_candidate(), facts)
    assert ok
    invented = dict(_good_candidate(), findings=[
        {"claim": "B2 origin with probability 0.99", "evidence_ids": ["ev-B2"]}])
    ok, reason = verify(invented, facts)
    assert not ok and "number" in reason


def test_invented_number_falls_back_to_template():
    from src.phrase import phrase

    def bad_stylist(facts):
        return {"title": "B2", "summary": ["prob 0.99 invented"],
                "findings": [{"claim": "0.99", "evidence_ids": ["ev-B2"]}],
                "actions": ["x"]}

    out = phrase(_packet(), _decision(), stylist=bad_stylist, allow_llm=True)
    assert out["path"] == "template"
    assert "0.99" not in out["text"]


def test_unresolvable_citation_falls_back_to_template():
    from src.phrase import phrase

    def bad_stylist(facts):
        return {"title": "B2", "summary": ["ok"],
                "findings": [{"claim": "ok", "evidence_ids": ["ev-GHOST"]}],
                "actions": ["x"]}

    out = phrase(_packet(), _decision(), stylist=bad_stylist, allow_llm=True)
    assert out["path"] == "template"
    assert "ev-GHOST" not in out["text"]


def test_template_only_by_default_no_stylist_call():
    from src.phrase import phrase

    def exploding_stylist(facts):  # pragma: no cover
        raise AssertionError("network must not be touched on default path")

    out = phrase(_packet(), _decision(), stylist=exploding_stylist)
    assert out["path"] == "template"
    assert out["attempts"] == 0


def test_single_retry_then_template_verbatim():
    from src.phrase import phrase, template_text

    calls = []

    def always_bad(facts):
        calls.append(1)
        return {"title": "B2", "summary": ["invented 0.99"],
                "findings": [{"claim": "0.99", "evidence_ids": ["ev-B2"]}],
                "actions": ["x"]}

    out = phrase(_packet(), _decision(), stylist=always_bad, allow_llm=True)
    assert out["path"] == "template"
    assert len(calls) == 2  # initial + exactly one retry
    expected = template_text(_packet(), _decision())
    assert out["text"] == expected


def test_retry_success_ships_rephrased():
    from src.phrase import phrase

    calls = []

    def flaky(facts):
        calls.append(1)
        if len(calls) == 1:
            return {"no": "schema"}
        return _good_candidate()

    out = phrase(_packet(), _decision(), stylist=flaky, allow_llm=True)
    assert out["path"] == "llm"
    assert len(calls) == 2


def test_ollama_path_disabled_by_default():
    from src.phrase import phrase_with_ollama

    out = phrase_with_ollama(_packet(), _decision())
    assert out["path"] == "template"
    assert "disabled" in out.get("reason", "")


def test_verify_ignores_latency_extra():
    """Minor 2 RED: open-schema `_latency_s` extra must not fail digit-run diff."""
    from src.phrase import extract_facts, verify

    facts = extract_facts(_packet(), _decision())
    cand = dict(_good_candidate(), _latency_s=0.14159265)
    ok, reason = verify(cand, facts)
    assert ok, reason


def test_ollama_path_latency_kept_out_of_verified_candidate(monkeypatch):
    """Minor 2 RED: Ollama path ships llm; latency in out, not in candidate."""
    import json as _json
    import urllib.request

    from src.phrase import phrase_with_ollama

    raw_candidate = _json.dumps(_good_candidate())

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return _json.dumps({"response": "prefix " + raw_candidate + " suffix"}).encode()

    monkeypatch.setenv("VERDANDI_PHRASE_LLM", "1")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _Resp())
    out = phrase_with_ollama(_packet(), _decision())
    assert out["path"] == "llm", out.get("reason")
    assert "latency_s" in out
    assert "_latency_s" not in (out.get("candidate") or {})


def _bad_number_candidate(claim):
    cand = _good_candidate()
    findings = [dict(cand["findings"][0], claim=claim)]
    findings += cand["findings"][1:]
    return dict(cand, findings=findings)


def test_bare_digit_from_id_rejected():
    """F10: digits occurring ONLY inside IDs must not legalize numbers.

    '2' hides in ev-B2, '1' in det-1-160, '3' in SEV3, '0' in path-0;
    none is a standalone fact, so each bare digit must fail verify.
    """
    from src.phrase import extract_facts, verify

    facts = extract_facts(_packet(), _decision())
    for claim in ("2 secondary faults found",
                  "1 secondary fault found",
                  "3 secondary faults found",
                  "0 faults remaining"):
        ok, reason = verify(_bad_number_candidate(claim), facts)
        assert not ok and "number" in reason, (claim, reason)


def test_number_words_rejected_when_absent():
    """F10: 'two' / 'ninety nine' map to digits before comparison."""
    from src.phrase import extract_facts, verify

    facts = extract_facts(_packet(), _decision())
    for claim in ("two secondary faults found",
                  "ninety nine secondary faults found",
                  "ninety-nine secondary faults found"):
        ok, reason = verify(_bad_number_candidate(claim), facts)
        assert not ok and "number" in reason, (claim, reason)


def test_number_word_accepted_when_present():
    """Word mapping must not over-reject: standalone 2 admits 'two'."""
    from src.phrase import extract_facts, verify

    packet = dict(_packet(), extra_count=2)
    facts = extract_facts(packet, _decision())
    ok, reason = verify(
        _bad_number_candidate("two secondary faults (2)"), facts)
    assert ok, reason


def test_rolling_p95_disables_ollama_path(monkeypatch):
    """F11: a blown rolling p95 gates the Ollama path (no network)."""
    import urllib.request

    import src.phrase as phrase_mod
    from src.phrase import phrase_with_ollama

    def exploding(req, timeout=None):  # pragma: no cover
        raise AssertionError("gated path must not touch network")

    monkeypatch.setenv("VERDANDI_PHRASE_LLM", "1")
    monkeypatch.setattr(phrase_mod, "_LATENCY_HISTORY", [9.0] * 20)
    monkeypatch.setattr(urllib.request, "urlopen", exploding)
    out = phrase_with_ollama(_packet(), _decision())
    assert out["path"] == "template"
    assert "p95" in out.get("reason", "")


def test_ollama_latency_feeds_rolling_history(monkeypatch):
    """F11: each Ollama call appends to the rolling latency history."""
    import json as _json
    import urllib.request

    import src.phrase as phrase_mod
    from src.phrase import phrase_with_ollama

    raw_candidate = _json.dumps(_good_candidate())

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return _json.dumps({"response": raw_candidate}).encode()

    monkeypatch.setenv("VERDANDI_PHRASE_LLM", "1")
    monkeypatch.setattr(phrase_mod, "_LATENCY_HISTORY", [])
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: _Resp())
    out = phrase_with_ollama(_packet(), _decision())
    assert out["path"] == "llm", out.get("reason")
    assert len(phrase_mod._LATENCY_HISTORY) == 1
