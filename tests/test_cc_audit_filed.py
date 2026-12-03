"""CC78: ``cc audit`` on the prompts sessions filed."""
# ruff: noqa: F811  (the tests take fixtures imported by name)
from test_command_center_cc9 import box, fakebin, run, write_prompt  # noqa: F401

GOOD = "# Fix\n\n## Evidence\nassert 1 == 2\n\n## Do\n1. Fix it.\n"


def filed(r, n, body=GOOD, **meta):
    write_prompt(r, f"ops/Ops-F{n}-X.md", {"id": f"F{n}", "status": "pending", "cost": "0 credits", "issue": "\"7\"",
                                           "filed_by": f"s-{n}", "accepted": "no", **meta}, body)


def test_flags_no_evidence_over_cap_paid_and_no_issue(box, capsys):
    filed(box, 1)  # nothing wrong
    filed(box, 2, "# Fix\n\n## Evidence\n\n## Do\n1. Fix it.\n")
    filed(box, 3, cost="40 credits")
    filed(box, 4, issue="")
    filed(box, 5, notes="\"" + "x" * 4200 + "\"")
    for n in (6, 7):
        filed(box, n, filed_by="s-many")
    filed(box, 8, filed_by="s-many", status="skipped")  # closed ones count too
    write_prompt(box, "ops/Ops-F9-X.md", {"id": "F9", "status": "pending", "cost": "40 credits"}, "# x\n\n## Do\n1. y\n")
    run("audit")
    lines = [x for x in capsys.readouterr().out.splitlines() if "filed by" in x]
    said = {n: [x for x in lines if f"F{n}:" in x] for n in range(1, 10)}
    assert said[1] == [] and said[9] == []
    assert len(said[2]) == 1 and "Evidence" in said[2][0]
    assert len(said[3]) == 1 and "paid" in said[3][0]
    assert len(said[4]) == 1 and "no issue" in said[4][0]
    assert len(said[5]) == 1 and "4096" in said[5][0]
    over = [x for x in lines if "s-many" in x and "3 prompts" in x]
    assert len(over) == 1
