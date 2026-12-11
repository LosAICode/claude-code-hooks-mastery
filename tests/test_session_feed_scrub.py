"""CC138: nothing secret leaves a transcript through the session feed. Every value planted here is a FAKE literal."""
import json
import os
from pathlib import Path

import pytest

import session_feed as sf

SID = "scrub123-0000-0000-0000-000000000000"
TS = "2026-12-08T10:00:00.000Z"

OPENAI = "sk-test-FAKEFAKEFAKEFAKEFAKEFAKE0001"
GITHUB = "ghp_FAKEFAKEFAKEFAKEFAKEFAKEFAKE0002"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJGQUtFMDAwMyJ9.FAKEsignatureFAKEsignature0003"
PASSWORD = "hunter2-fake-0004"
COOKIE = "sessFAKEcookie0005value"
BEARER = "FAKEbearerTOKEN0006abcdef"
DOTENV = "FAKEdotenvVALUE0007xyz"
STRIPE = "FAKEstripeKEY0008qwerty"
CURL_COOKIE = "sidFAKEcurl0009jar"
OPAQUE = "Zm9vYmFyRkFLRTAwMTBvcGFxdWVibG9iMDAxMGVuZA"
API_TOKEN = "FAKEapiTOKEN0011zz"
PLANTED = [OPENAI, GITHUB, JWT, PASSWORD, COOKIE, BEARER, DOTENV, STRIPE, CURL_COOKIE, OPAQUE, API_TOKEN]

SECRET_TEXT = (f"key {OPENAI} and {GITHUB} and {JWT}\npassword={PASSWORD}\nCookie: session={COOKIE}\n"
               f"Authorization: Bearer {BEARER}")
SENSITIVE = [".env", ".env.production.local", "my_api_keys_v2.json", "secrets.json", "credentials.json"]
SENSITIVE_LINE = "SENSITIVE-CONTENT-MARKER"


@pytest.fixture(autouse=True)
def private_tracker(tracker_env):
    tracker_env.mkdir(parents=True, exist_ok=True)


def assistant(block):
    return {"type": "assistant", "timestamp": TS, "isSidechain": False, "message": {"model": "m", "content": [block]}}


def tool(name, tid, **given):
    return assistant({"type": "tool_use", "id": tid, "name": name, "input": given})


def result(tid, content, error=False):
    return {"type": "user", "timestamp": TS,
            "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": content,
                                     "is_error": error}]}}


def rows():
    out = [
        assistant({"type": "text", "text": SECRET_TEXT.splitlines()[0]}),
        assistant({"type": "text", "text": f"password={PASSWORD}"}),
        tool("Bash", "b1", description=f"Call with token={API_TOKEN}",
             command=f'curl -H "Authorization: Bearer {BEARER}" -b "sid={CURL_COOKIE}" https://x.invalid/a'),
        result("b1", f"Cookie: session={COOKIE}", error=True),
        tool("Bash", "b2", description="Set env", command=f"export STRIPE_KEY={STRIPE}"),
        result("b2", f"DATABASE_PASSWORD_URL={DOTENV}", error=True),
        tool("Bash", "b3", description="Write env", command=f"DOTENV_SECRET_VALUE={DOTENV} ./run.sh"),
        result("b3", f"{OPENAI} rejected", error=True),
        tool("Bash", "b4", description="Opaque", command=f"echo {OPAQUE}"),
        result("b4", f"Bearer {JWT}", error=True),
        tool("Bash", "b5", description="git log", command="git -C /opt/repo log --oneline -1"),
        result("b5", "31dbb22 Merge branch"),
    ]
    n = 0
    for name in SENSITIVE:
        n += 1
        out += [tool("Read", f"r{n}", file_path=f"/opt/app/{name}"), result(f"r{n}", f"{SENSITIVE_LINE}\nx", True)]
        n += 1
        out += [tool("Edit", f"e{n}", file_path=f"/opt/app/{name}", old_string="a", new_string=SENSITIVE_LINE),
                result(f"e{n}", f"{SENSITIVE_LINE} failed", True)]
        n += 1
        out += [tool("Bash", f"c{n}", description=f"Show {name}", command=f"cat /opt/app/{name} | grep {SENSITIVE_LINE}"),
                result(f"c{n}", f"{SENSITIVE_LINE}=x", True)]
    return out


def write(path, rs):
    path.write_text("".join(json.dumps(r) + "\n" for r in rs))
    return str(path)


def test_no_planted_value_survives_build_or_the_written_file(tmp_path):
    every = rows()
    general = every[:12]  # the first twelve rows: say, commands, descriptions, results, errors
    path = write(tmp_path / "t.jsonl", general)
    doc = json.dumps(sf.build({"session_id": SID, "transcript_path": path}))
    sf.write_for({"session_id": SID, "transcript_path": path})
    written = (Path(os.environ["CC_WATCH_DIR"]) / f"{SID[:8]}.json").read_text()
    for value in PLANTED:
        assert value not in doc, value
        assert value not in written, value
    assert "<redacted " in doc


def test_sensitive_files_keep_only_their_path_description_and_outcome(tmp_path):
    every = rows()
    sensitive = every[12:]
    for start in range(0, len(sensitive), 18):  # 20 steps max: a few files at a time
        path = write(tmp_path / "t.jsonl", sensitive[start:start + 18])
        doc = sf.build({"session_id": SID, "transcript_path": path})
        text = json.dumps(doc)
        assert SENSITIVE_LINE not in text and "cat /opt" not in text
        assert doc["steps"] and {s.get("result") for s in doc["steps"]} == {"failed"}
        assert any(s["kind"] == "read" and s["text"].startswith("/opt/app/") for s in doc["steps"])
        assert any(s["kind"] == "run" and s["text"].startswith("Show ") for s in doc["steps"])


def test_ordinary_text_paths_and_a_short_sha_stay_readable(tmp_path):
    every = rows()
    path = write(tmp_path / "t.jsonl", every[:12])
    text = json.dumps(sf.build({"session_id": SID, "transcript_path": path}))
    assert "git -C /opt/repo log --oneline -1" in text
    assert "Set env" in text and "Opaque" in text
    for keep in ("/var/lib/neurogen-worktrees/command-center-cc138-hooks/tests/test_session_feed.py",
                 "Module-Security-Finalization-2026-09-29.md", "31dbb22", "e65c5a2f0c3b9d1e4a7f8b2c6d0e9a1b3c5d7f9e",
                 "NEUROGEN_SKIP_EVENTLET_MONKEYPATCH=1", "feed1234-0000-0000-0000-000000000000"):
        assert sf.scrub(f"see {keep} now") == f"see {keep} now", keep


@pytest.mark.parametrize("planted, gone", [
    (f'curl -H "Authorization: Bearer {BEARER}" x', BEARER),
    (f"Set-Cookie: sid={COOKIE}; Path=/", COOKIE),
    (f"curl --cookie {CURL_COOKIE} x", CURL_COOKIE),
    (f"curl -b 'sid={CURL_COOKIE}' x", CURL_COOKIE),
    (f"STRIPE_ACCOUNT={STRIPE}", STRIPE),
    (f"export STRIPE_KEY={STRIPE}", STRIPE),
    (f"OPENAI_ORG={DOTENV}", DOTENV),
    (f'"api_key": "{API_TOKEN}"', API_TOKEN),
    (f"--token {API_TOKEN}", API_TOKEN),
    (f"blob {OPAQUE} end", OPAQUE),
])
def test_each_cc138_rule_reads_redacted_with_its_length(planted, gone):
    out = sf.scrub(planted)
    assert gone not in out
    assert "<redacted " in out and " chars>" in out
