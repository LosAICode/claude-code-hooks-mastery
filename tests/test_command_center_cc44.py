"""Ops CC44 (#1121): a results file whose full-app half never ran (NOT-RUN) is no pass for `set … --tests`."""
import json

import prompt_plan as pp


def test_a_not_run_results_file_is_refused_and_says_why(tmp_path):
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"results": [{"file": "a", "verdict": "NOT-RUN"}] * 2, "tally": {"NOT-RUN": 2}}))
    summary, why = pp.read_verdict(f)
    assert summary is None
    assert "NOT RUN (not a test result)" in why and "sandbox lock not taken" in why and "--full-only" in why


def test_a_cc36_lock_timeout_file_is_still_refused(tmp_path):
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"results": [], "tally": {"LOCK-TIMEOUT": 2}}))
    summary, why = pp.read_verdict(f)
    assert summary is None and "NOT RUN (not a test result)" in why


def test_fail_wins_over_not_run(tmp_path):
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"results": [], "tally": {"NEW-FAILURES": 1, "NOT-RUN": 2}}))
    summary, why = pp.read_verdict(f)
    assert summary is None and "| FAIL" in why and "--full-only" not in why


def test_a_pass_still_passes(tmp_path):
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"results": [{"file": "x"}], "tally": {"PASS": 1}}))
    assert pp.read_verdict(f)[0].endswith("| OK")
