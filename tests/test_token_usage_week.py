"""CC78: the weekly digest counts the prompts sessions filed, and what the owner did with them."""
import token_usage_report as tur
from datetime import datetime

LO = datetime.fromisoformat("2026-11-28T03:00:00-05:00").timestamp()
HI = LO + 7 * 86400
IN, OUT = "2026-11-30T12:00:00-05:00", "2026-11-20T12:00:00-05:00"


def row(n, status="pending", **kw):
    return {"ref": f"ops/F{n}", "name": f"Ops-F{n}-X.md", "filed_by": "s1", "status": status, "stages": {}, **kw}


def test_week_digest_counts_filed_accepted_merged_dropped():
    rows = [row(1), row(2, "skipped", stages={"skipped": IN}), row(3, "superseded", stages={"superseded": IN}),
            row(4, "skipped", stages={"skipped": OUT}), row(5, filed_by="")]
    log = ("\0docs(prompts): new\n\nA\tdocs/Prompts/Ops/Pending/Ops-F1-X.md\nA\tdocs/Prompts/Ops/Pending/Ops-F2-X.md\n"
           "A\tdocs/Prompts/Ops/Pending/Ops-F5-X.md\n"
           "\0docs(prompts): ops/F1 accepted by the owner\n\nM\tdocs/Prompts/Ops/Pending/Ops-F1-X.md\n"
           "\0docs(prompts): ops F2 → skipped\n\nR098\tdocs/Prompts/Ops/Pending/Ops-F2-X.md\tdocs/Prompts/Ops/Completed/Ops-F2-X.md\n")
    got = tur.filed_counts(rows, log, LO, HI)
    assert got == {"filed": ["ops/F1", "ops/F2"], "accepted": ["ops/F1"], "merged": ["ops/F3"], "dropped": ["ops/F2"]}
    text = tur.render_filed(got)
    assert "2 filed (ops/F1, ops/F2)" in text and "1 accepted (ops/F1)" in text
    assert "1 merged (ops/F3)" in text and "1 dropped (ops/F2)" in text


def test_a_digest_without_them_prints_as_before():
    d = tur.digest([], "2026-11-28", None, 21.4, generated="x")
    assert "filed" not in d and "filed" not in tur.render_digest(d)
