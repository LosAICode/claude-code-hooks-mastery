"""CC22: the queued deploy requests read as ONE restart plan (each unit once, in restart order, one proof list), and
``set <ref> deployed|done|skipped|superseded`` closes that prompt's requests itself."""
import json
from datetime import datetime

import pytest

import command_center as cc
import prompt_deploy as pd
import prompt_plan as pp
import prompt_requests as pq
from conftest import commit_file, git

NOW = "2026-11-07T19:00:00"
WEB = ["ngs", "ngs-web@5027", "ngs-web@5028"]
UNIT_MAP = {
    "groups": {"web": WEB},
    "rules": [
        {"paths": ["modules/static/**"], "live_at_merge": True},
        {"paths": ["modules/templates/**"], "units": ["web"]},
        {"paths": ["modules/**"], "exclude": ["modules/static/**", "modules/templates/**", "modules/voice_server.py"],
         "units": ["web", "ngs-celery"]},
        {"paths": ["modules/tasks/**"], "units": ["ngs-celery-beat"]},
        {"paths": ["modules/voice_server.py"], "units": ["ngs-voice"]},
    ],
    "deploy": {
        "order": ["web", "ngs-celery", "ngs-celery-magnus", "ngs-celery-beat", "ngs-channels", "ngs-voice"],
        "restart": {"web": "flock /run/lock/deploy.lock scripts/restart_web.sh", "*": "systemctl restart {unit}"},
        "guards": [
            {"name": "no build running", "command": "psql -tAc 'SELECT 0'", "expect": "0"},
            {"name": "0 live calls on :5026", "command": "ss -Htn state established '( sport = :5026 )' | wc -l",
             "expect": "0", "before": ["ngs-voice"]},
        ],
    },
}
# the 11-07 shapes: B8 a template (web), LD2 JS + a template (web), L3 a blueprint + a beat task (web, celery, beat),
# FP2 a service (web, celery)
SHAPES = {
    "bi/B8": ["modules/templates/bi.html"],
    "legal/LD2": ["modules/static/js/legal.js", "modules/templates/legal.html"],
    "security/L3": ["modules/blueprints/org.py", "modules/tasks/refill.py"],
    "fileproc/FP2": ["modules/services/fp.py"],
    "voice/V1": ["modules/voice_server.py"],
}


def ts(text):
    return int(datetime.fromisoformat(text).timestamp())


@pytest.fixture
def four(tmp_path, monkeypatch):
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit_file(r, "README.md", "x", "init", when="2026-11-07T08:00:00")
    commit_file(r, "scripts/deploy_units.json", json.dumps(UNIT_MAP), "map", when="2026-11-07T08:00:01")
    for n, (ref, files) in enumerate(SHAPES.items()):
        mod, ident = ref.split("/")
        for f in files:
            commit_file(r, f, ref, f"{ref} {f}", when=f"2026-11-07T1{n}:00:00")
        shas = [git(r, "log", "-1", "--format=%H", "--", f)[:9] for f in files]
        p = r / "docs/Prompts" / mod / f"{mod.title()}-{ident}-X.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"---\nid: {ident}\nstatus: on-main\ncommits: {json.dumps(shas)}\n"
                     f"proof: \"probe {ident}; 0 credits\"\n---\n# {ident}\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "prompts", env={"GIT_AUTHOR_DATE": "2026-11-07T16:00:00",
                                                  "GIT_COMMITTER_DATE": "2026-11-07T16:00:00"})
    early = ts("2026-11-07T07:00:00")  # every unit started before any of the commits: each waits
    monkeypatch.setattr(pd, "unit_started", lambda u: early)
    tracker = tmp_path / "tracker"
    tracker.mkdir()
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tracker))
    c = {"prompts": {"repo": str(r), "root": "docs/Prompts", "unit_map": "scripts/deploy_units.json"}}
    (tmp_path / "config.json").write_text(json.dumps(c))
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(tmp_path / "config.json"))
    reqs = [pq.add(ref, None, f"{n}" * 8, ts(NOW) - 600 + n, verify="PASS", proof_cost=0)
            for n, ref in enumerate(["bi/B8", "legal/LD2", "security/L3", "fileproc/FP2"], 1)]
    return r, reqs


def run(*args):
    return cc.main(["--now", NOW, *args])


def out_of(capsys, *args, code=0):
    capsys.readouterr()
    assert run(*args) == code
    return capsys.readouterr().out


def built_plan(four):
    r, _ = four
    view = cc.View(cc.load_config(), ts(NOW))
    umap = pd.load_map(view.spec)
    return pp.deploy_plan(view.prompts, umap, pd.history_for(view.spec), repo=str(r))


# --- 1. merge ------------------------------------------------------------------------------------------------------

def test_four_requests_merge_to_each_unit_once_in_restart_order(four):
    _, reqs = four
    plan = built_plan(four)
    m = pp.merged_plan(reqs, plan)
    assert m["units"] == ["web", "ngs-celery", "ngs-celery-beat"]  # each once, web first, §3 order
    assert m["prompts"] == ["bi/B8", "legal/LD2", "security/L3", "fileproc/FP2"]
    assert [x["prompt"] for x in m["proofs"]] == m["prompts"]
    assert m["proofs"][2]["proof"] == "probe L3; 0 credits"
    assert m["proof_cost"] == 0 and m["proof_cost_missing"] == 0
    assert m["requests"] == [r["id"] for r in reqs]
    assert m["also_ships"] == ["ngs-voice"]  # V1 is on main, unrequested: deploy-run ships it too
    assert m["guards"] == []  # the voice guard belongs to a step the requests do not need


def test_a_voice_request_keeps_its_live_calls_guard(four):
    _, reqs = four
    v = pq.add("voice/V1", None, "v" * 8, ts(NOW), verify="PASS", proof_cost=0.05)
    m = pp.merged_plan([*reqs, v], built_plan(four))
    assert m["units"][-1] == "ngs-voice" and m["also_ships"] == []
    assert [g["name"] for g in m["guards"]] == ["0 live calls on :5026"]
    assert m["proof_cost"] == pytest.approx(0.05)


def test_two_requests_for_one_prompt_count_once(four):
    _, reqs = four
    again = pq.add("bi/B8", None, "9" * 8, ts(NOW), verify="PASS", proof_cost=0.5)
    m = pp.merged_plan([*reqs, again], built_plan(four))
    assert m["prompts"].count("bi/B8") == 1 and len(m["proofs"]) == 4
    assert m["proof_cost"] == pytest.approx(0.5)  # the newest request's cost for that prompt


def test_a_request_with_nothing_to_restart_is_named(four):
    _, reqs = four
    m = pp.merged_plan([{"id": "x", "prompt": "nope/Z9"}, *reqs], built_plan(four))
    assert m["no_restart"] == ["nope/Z9"] and "nope/Z9" in m["prompts"]


# --- 2. Needs you ------------------------------------------------------------------------------------------------

def test_needs_you_shows_one_restart_plan_not_a_row_per_request(four, capsys):
    data = json.loads(out_of(capsys, "--json"))
    kinds = [it["kind"] for it in data["needs_you"]]
    assert kinds.count("restart plan") == 1 and "deploy request" not in kinds
    it = next(it for it in data["needs_you"] if it["kind"] == "restart plan")
    assert it["detail"].startswith("4 requests → web, celery, celery-beat")
    assert "also ships: voice" in it["detail"]
    assert it["action"] == 'deploy-run --owner-ok "<your words>"'
    assert [p.split(":")[0] for p in it["proofs"]] == ["bi/B8", "legal/LD2", "security/L3", "fileproc/FP2"]
    text = out_of(capsys, "--full")
    assert "· Needs you: 1 restart plan" in text.splitlines()[0]  # CC39: header line 1
    assert "restart plan" in text and "proof: security/L3: probe L3; 0 credits" in text
    assert text.count("deploy-ready --answer") == 0


def test_requests_still_lists_each_request(four, capsys):
    out = out_of(capsys, "requests")
    assert all(ref in out for ref in ("bi/B8", "legal/LD2", "security/L3", "fileproc/FP2"))


def test_html_shows_the_plan_and_its_proofs(four, capsys):
    view = cc.View(cc.load_config(), ts(NOW))
    page = cc.render_html(view)
    assert "restart plan" in page and "probe FP2; 0 credits" in page


# --- 3. close on set ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["deployed", "skipped", "superseded"])
def test_set_closes_that_prompts_requests_only(four, capsys, status):
    _, reqs = four
    out = out_of(capsys, "set", "security/L3", status, "--no-commit")
    l3 = reqs[2]["id"]
    assert f"deploy requests closed by `set`: {l3} (security/L3)" in out
    rows = {r["id"]: r for r in pq.load()}
    assert rows[l3]["state"] == "done" and rows[l3]["deploy"] == f"by set {status}"
    assert all(rows[r["id"]]["state"] == "open" for r in reqs if r["id"] != l3)


def test_set_to_an_open_status_closes_nothing(four, capsys):
    out = out_of(capsys, "set", "security/L3", "running", "--force", "test: an open status", "--no-commit")
    assert "closed" not in out and all(r["state"] == "open" for r in pq.load())
