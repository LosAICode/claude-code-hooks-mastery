"""CC118: memory sync between the laptop and the server. The server stays the master copy; the laptop pushes what its
sessions wrote (``memory-ingest``), then mirrors the server (``memory-pull``), through the CC111 gateway.

Pure: temp memory folders on both sides, temp trackers and configs. ``ssh`` is the CC112 Python stub (``CC_SSH_BIN``)
that runs the real ``cc_remote.py`` with the server's environment. No real claude (CC_CLAUDE_BIN names a stub)."""
import base64
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import pytest

import cc_remote
import memory_store as ms
import memory_trim
import prompt_inbox

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
SYNC = SCRIPTS / "memory_sync.py"
REMOTE = SCRIPTS / "cc_remote.py"
WHEN = datetime(2026, 12, 6, 17, 30).timestamp()
OLD = 1_700_000_000

INDEX = """# Memory

## Feedback / working rules
- 🔴 **[Rule one](feedback_one.md)** keep it
- **[Rule two](feedback_two.md)** also

## Current work
- [Older work](project_old.md) 12-01: on main
- open work: /cc work

## Testing
- **[A test fact](feedback_test.md)** stays
"""

STUB = '''import json, os, subprocess, sys
if os.environ.get("CC_STUB_DOWN"):
    sys.stderr.write("ssh: connect to host srv port 22: Connection refused\\n")
    sys.exit(255)
env = {**os.environ, **json.loads(os.environ["CC_STUB_SERVER_ENV"]), "SSH_ORIGINAL_COMMAND": sys.argv[-1]}
sys.exit(subprocess.run([sys.executable, os.environ["CC_STUB_REMOTE"]], env=env).returncode)
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


def memfile(name, desc="a fact", body="Body.\n"):
    return f"---\nname: {name[:-3]}\ndescription: {desc}\nmetadata:\n  type: project\n---\n\n{body}".encode()


def fill(d, files):
    d.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (d / name).write_bytes(data)
        os.utime(d / name, (OLD, OLD))


def req(name, data, base=None, index_line=None):
    return {"name": name, "base": base, "content_b64": base64.b64encode(data).decode(), "index_line": index_line}


def lines(text):
    return Counter(text.splitlines())


def kept_all(old, new):
    return not (lines(old) - lines(new))


def owner_msgs():
    return [m for m in prompt_inbox.load("owner-inbox") if m["kind"] == "memory"]


def temps(d):
    return sorted(p.name for p in d.iterdir() if p.name.startswith(".") and p.name != ".git")


@pytest.fixture
def mem(tmp_path, monkeypatch):
    """A server memory folder: MEMORY.md + three files; the tracker (lock, owner inbox) in tmp."""
    monkeypatch.setenv("CC_CLAUDE_BIN", str(tmp_path / "claude-stub-never-runs"))
    monkeypatch.setenv("SESSION_TRACKER_DIR", str(tmp_path / "tracker"))
    d = tmp_path / "memory"
    fill(d, {"MEMORY.md": INDEX.encode(), "feedback_one.md": memfile("feedback_one.md"),
             "feedback_two.md": memfile("feedback_two.md"), "project_old.md": memfile("project_old.md"),
             "memory_index_more.md": b"# More\n"})
    (d / ".git").mkdir()
    (d / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    monkeypatch.setenv("CC_MEMORY_DIR", str(d))
    return d


# --- memory_store: the server side ------------------------------------------------------------------------------------


def test_memory_dir_is_the_env_then_the_usage_configs_memory_md(mem, tmp_path, monkeypatch):
    assert ms.memory_dir() == mem
    monkeypatch.delenv("CC_MEMORY_DIR")
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"prompts": {"usage": {"memory_md": str(tmp_path / "elsewhere" / "MEMORY.md")}}}))
    monkeypatch.setenv("SESSION_TRACKER_CONFIG", str(cfg))
    assert ms.memory_dir() == tmp_path / "elsewhere"


def test_manifest_lists_top_level_regular_files_only(mem):
    (mem / ".memtrim-x.tmp").write_text("temp")
    (mem / "sub").mkdir()
    (mem / "sub" / "deep.md").write_text("x")
    (mem / "link.md").symlink_to(mem / "feedback_one.md")
    got = ms.manifest(mem)
    assert [f["name"] for f in got] == sorted(["MEMORY.md", "feedback_one.md", "feedback_two.md", "memory_index_more.md",
                                               "project_old.md"])
    one = next(f for f in got if f["name"] == "feedback_one.md")
    assert one == {"name": "feedback_one.md", "sha256": sha(memfile("feedback_one.md")),
                   "size": len(memfile("feedback_one.md")), "mtime": OLD, "mtime_ns": OLD * 10**9}


def test_new_file_is_written_and_its_line_added_at_the_top_of_current_work(mem):
    data = memfile("project_new.md", desc="the new thing")
    got = ms.ingest(mem, req("project_new.md", data), now=WHEN)
    assert got["result"] == "new" and got["index"] == "added"
    assert (mem / "project_new.md").read_bytes() == data
    text = (mem / "MEMORY.md").read_text()
    assert kept_all(INDEX, text)
    body = text.split("## Current work\n", 1)[1].split("\n## ", 1)[0].splitlines()
    assert body[0] == "- [project_new](project_new.md) — the new thing"
    assert body[1:3] == ["- [Older work](project_old.md) 12-01: on main", "- open work: /cc work"]
    assert temps(mem) == []


def test_new_file_takes_the_laptops_own_index_line(mem):
    line = "- 🔴 [Laptop wrote this](project_new.md) 12-06: laptop hand work"
    got = ms.ingest(mem, req("project_new.md", memfile("project_new.md"), index_line=line), now=WHEN)
    assert got["result"] == "new"
    assert line in (mem / "MEMORY.md").read_text().splitlines()


def test_a_laptop_line_for_another_file_is_not_used(mem):
    ms.ingest(mem, req("project_new.md", memfile("project_new.md"), index_line="- [x](feedback_one.md) reword"), now=WHEN)
    text = (mem / "MEMORY.md").read_text()
    assert "- [x](feedback_one.md) reword" not in text
    assert "- [project_new](project_new.md) — a fact" in text


def test_changed_file_with_the_servers_sha_as_base_is_replaced(mem):
    old = (mem / "feedback_one.md").read_bytes()
    new = memfile("feedback_one.md", body="Edited on the laptop.\n")
    got = ms.ingest(mem, req("feedback_one.md", new, base=sha(old)), now=WHEN)
    assert got["result"] == "replaced"
    assert (mem / "feedback_one.md").read_bytes() == new
    assert (mem / "MEMORY.md").read_text() == INDEX
    assert temps(mem) == []


def test_same_content_writes_nothing(mem):
    data = (mem / "feedback_one.md").read_bytes()
    got = ms.ingest(mem, req("feedback_one.md", data, base=None), now=WHEN)
    assert got["result"] == "same"
    assert (mem / "feedback_one.md").stat().st_mtime == OLD


def test_conflict_keeps_both_reports_it_and_a_retry_is_not_reported_twice(mem):
    base = sha((mem / "feedback_one.md").read_bytes())
    server = memfile("feedback_one.md", body="The server moved on.\n")
    (mem / "feedback_one.md").write_bytes(server)
    laptop = memfile("feedback_one.md", body="The laptop's edit.\n")
    got = ms.ingest(mem, req("feedback_one.md", laptop, base=base), now=WHEN)
    assert got["result"] == "conflict" and got["kept_as"] == "feedback_one.laptop-20261206-1730.md"
    assert got["reported"] is True
    assert (mem / "feedback_one.md").read_bytes() == server
    assert (mem / "feedback_one.laptop-20261206-1730.md").read_bytes() == laptop
    assert (mem / "MEMORY.md").read_text() == INDEX
    msgs = owner_msgs()
    assert len(msgs) == 1 and "feedback_one.md" in msgs[0]["text"] and "feedback_one.laptop-20261206-1730.md" in \
        msgs[0]["text"]
    again = ms.ingest(mem, req("feedback_one.md", laptop, base=base), now=WHEN + 3600)
    assert again["result"] == "conflict" and again["kept_as"] == "feedback_one.laptop-20261206-1730.md"
    assert again["reported"] is False
    assert len(owner_msgs()) == 1
    assert sorted(p.name for p in mem.glob("feedback_one.laptop-*")) == ["feedback_one.laptop-20261206-1730.md"]


def test_a_second_different_conflict_in_the_same_minute_gets_its_own_name(mem):
    (mem / "feedback_one.md").write_bytes(b"server moved\n")
    a = ms.ingest(mem, req("feedback_one.md", b"laptop a\n", base="0" * 64), now=WHEN)
    b = ms.ingest(mem, req("feedback_one.md", b"laptop b\n", base="0" * 64), now=WHEN)
    assert a["kept_as"] != b["kept_as"]
    assert (mem / a["kept_as"]).read_bytes() == b"laptop a\n" and (mem / b["kept_as"]).read_bytes() == b"laptop b\n"


def test_a_file_the_server_deleted_is_a_conflict(mem):
    got = ms.ingest(mem, req("project_gone.md", b"laptop edit\n", base="1" * 64), now=WHEN)
    assert got["result"] == "conflict"
    assert not (mem / "project_gone.md").exists()
    assert (mem / got["kept_as"]).read_bytes() == b"laptop edit\n"


def test_a_new_file_the_server_also_has_with_other_bytes_is_a_conflict(mem):
    got = ms.ingest(mem, req("feedback_one.md", b"laptop's own\n"), now=WHEN)
    assert got["result"] == "conflict"
    assert (mem / "feedback_one.md").read_bytes() == memfile("feedback_one.md")


@pytest.mark.parametrize("name", ["MEMORY.md", "memory_index_more.md", "memory_index_archive.md"])
def test_the_index_files_are_never_ingested_whole(mem, name):
    with pytest.raises(ms.Refused, match="never sent whole"):
        ms.ingest(mem, req(name, b"# Memory\n"), now=WHEN)
    assert (mem / "MEMORY.md").read_text() == INDEX


@pytest.mark.parametrize("name", ["../evil.md", "sub/x.md", ".hidden.md", "x.txt", "bad name.md", "", "a" * 160 + ".md"])
def test_bad_names_are_refused(mem, name):
    with pytest.raises(ms.Refused, match="name"):
        ms.ingest(mem, req(name, b"x\n"), now=WHEN)


def test_oversize_non_utf8_and_bad_base_are_refused(mem):
    with pytest.raises(ms.Refused, match="over"):
        ms.ingest(mem, req("big.md", b"x" * (ms.CONTENT_MAX + 1)), now=WHEN)
    with pytest.raises(ms.Refused, match="UTF-8"):
        ms.ingest(mem, req("bin.md", b"\xff\xfe\x00"), now=WHEN)
    with pytest.raises(ms.Refused, match="base"):
        ms.ingest(mem, req("x.md", b"x\n", base="nothex"), now=WHEN)
    with pytest.raises(ms.Refused, match="content"):
        ms.ingest(mem, {"name": "x.md", "content_b64": "%%%"}, now=WHEN)
    assert not any((mem / n).exists() for n in ("big.md", "bin.md", "x.md"))


def test_a_symlink_on_the_server_is_refused(mem):
    (mem / "link.md").symlink_to(mem / "feedback_one.md")
    with pytest.raises(ms.Refused, match="regular"):
        ms.ingest(mem, req("link.md", b"x\n"), now=WHEN)


def test_index_add_for_a_file_with_no_line(mem):
    fill(mem, {"feedback_laptop.md": memfile("feedback_laptop.md")})
    line = "- [Laptop fact](feedback_laptop.md) 12-06: from the laptop"
    got = ms.ingest_index(mem, {"added": [line], "removed": []}, now=WHEN)
    assert got["added"] == [line]
    text = (mem / "MEMORY.md").read_text()
    assert kept_all(INDEX, text) and line in text.split("## Current work\n", 1)[1].split("\n## ", 1)[0]
    assert owner_msgs() == []


def test_index_line_already_present_is_left_as_is(mem):
    got = ms.ingest_index(mem, {"added": ["- **[Rule two](feedback_two.md)** also"], "removed": []}, now=WHEN)
    assert got["added"] == [] and got["present"] == 1 and got["not_applied"] == []
    assert (mem / "MEMORY.md").read_text() == INDEX


def test_index_removal_is_reported_not_applied(mem):
    gone = "- **[Rule two](feedback_two.md)** also"
    got = ms.ingest_index(mem, {"added": [], "removed": [gone]}, now=WHEN)
    assert got["not_applied"] == [{"line": gone, "why": "removed on the laptop"}]
    assert (mem / "MEMORY.md").read_text() == INDEX
    msgs = owner_msgs()
    assert len(msgs) == 1 and "Rule two" in msgs[0]["text"]


def test_a_reworded_line_is_reported_not_applied(mem):
    reword = "- **[Rule two, reworded](feedback_two.md)** also"
    got = ms.ingest_index(mem, {"added": [reword], "removed": []}, now=WHEN)
    assert got["added"] == []
    assert got["not_applied"] == [{"line": reword, "why": "feedback_two.md already has a line"}]
    assert (mem / "MEMORY.md").read_text() == INDEX
    assert len(owner_msgs()) == 1


def test_index_lines_must_link_a_file_the_server_has(mem):
    got = ms.ingest_index(mem, {"added": ["- a fact with no file", "- [x](feedback_missing.md) x"], "removed": []},
                          now=WHEN)
    assert got["added"] == []
    assert [n["why"] for n in got["not_applied"]] == ["links no memory file", "feedback_missing.md is not on the server"]
    assert (mem / "MEMORY.md").read_text() == INDEX


def test_a_non_utf8_index_is_left_alone(mem):
    fill(mem, {"MEMORY.md": INDEX.encode() + b"- broken \xf0\x9f\n", "feedback_new.md": b"x\n"})
    got = ms.ingest_index(mem, {"added": ["- [n](feedback_new.md) x"], "removed": []}, now=WHEN)
    assert got["added"] == [] and any("not UTF-8" in n for n in got["notes"])
    assert (mem / "MEMORY.md").read_bytes() == INDEX.encode() + b"- broken \xf0\x9f\n"


def test_a_file_deleted_on_the_server_mid_replace_becomes_a_conflict(mem, monkeypatch):
    real = memory_trim._atomic_write

    def deleting(path, text, mtime_ns):
        if path.name == "feedback_one.md" and path.exists():
            path.unlink()  # a server session removes it between the read and the write
        return real(path, text, mtime_ns)

    monkeypatch.setattr(memory_trim, "_atomic_write", deleting)
    base = sha((mem / "feedback_one.md").read_bytes())
    got = ms.ingest(mem, req("feedback_one.md", b"laptop edit\n", base=base), now=WHEN)
    assert got["result"] == "conflict" and (mem / got["kept_as"]).read_bytes() == b"laptop edit\n"


def test_a_long_names_conflict_copy_still_fits_the_name_rule(mem):
    name = "p" * 150 + ".md"
    fill(mem, {name: b"server\n"})
    got = ms.ingest(mem, req(name, b"laptop\n", base="0" * 64), now=WHEN)
    assert got["result"] == "conflict" and ms.NAME.fullmatch(got["kept_as"])


def test_index_lines_must_be_entries(mem):
    got = ms.ingest_index(mem, {"added": ["## A heading", "- two\nlines"], "removed": []}, now=WHEN)
    assert got["added"] == [] and [n["why"] for n in got["not_applied"]] == ["not one index entry line"] * 2
    assert (mem / "MEMORY.md").read_text() == INDEX


def test_no_current_work_heading_keeps_the_file_and_leaves_the_index_alone(mem):
    plain = "# Memory\n\n## Other\n- [x](x.md)\n"
    (mem / "MEMORY.md").write_text(plain)
    got = ms.ingest(mem, req("project_new.md", memfile("project_new.md")), now=WHEN)
    assert got["result"] == "new" and "Current work" in got["index"]
    assert (mem / "project_new.md").exists()
    assert (mem / "MEMORY.md").read_text() == plain


def test_crash_between_temp_and_replace_leaves_file_and_index_intact(mem, monkeypatch):
    before = {p.name: p.read_bytes() for p in mem.iterdir() if p.is_file()}

    def boom(src, dst):
        raise OSError("crash injected between temp and os.replace")

    fill(mem, {"feedback_new.md": b"x\n"})
    before = {p.name: p.read_bytes() for p in mem.iterdir() if p.is_file()}
    monkeypatch.setattr(os, "replace", boom)
    base = sha(before["feedback_one.md"])
    with pytest.raises(OSError, match="crash injected"):
        ms.ingest(mem, req("feedback_one.md", b"laptop edit\n", base=base), now=WHEN)
    with pytest.raises(OSError, match="crash injected"):
        ms.ingest_index(mem, {"added": ["- [n](feedback_new.md) x"], "removed": []}, now=WHEN)
    assert {p.name: p.read_bytes() for p in mem.iterdir() if p.is_file()} == before
    assert temps(mem) == []


def test_a_new_files_crash_before_the_link_leaves_no_file(mem, monkeypatch):
    def boom(src, dst, **kw):
        raise OSError("crash injected before the link")

    monkeypatch.setattr(os, "link", boom)
    with pytest.raises(OSError, match="crash injected"):
        ms.ingest(mem, req("project_new.md", memfile("project_new.md")), now=WHEN)
    assert not (mem / "project_new.md").exists() and (mem / "MEMORY.md").read_text() == INDEX
    assert temps(mem) == []


def test_index_write_raced_by_a_server_session_is_retried_and_keeps_both(mem, monkeypatch):
    real = memory_trim._atomic_write
    calls = []

    def racing(path, text, mtime_ns):
        calls.append(1)
        if len(calls) == 1:  # a server session appends its own line between the read and the replace
            with open(path, "a", encoding="utf-8") as f:
                f.write("- [Server wrote](project_srv.md) meanwhile\n")
            os.utime(path, ns=(mtime_ns + 5_000_000, mtime_ns + 5_000_000))
        return real(path, text, mtime_ns)

    monkeypatch.setattr(memory_trim, "_atomic_write", racing)
    fill(mem, {"feedback_laptop.md": b"x\n"})
    line = "- [Laptop fact](feedback_laptop.md) 12-06"
    got = ms.ingest_index(mem, {"added": [line], "removed": []}, now=WHEN)
    assert got["added"] == [line] and len(calls) == 2
    text = (mem / "MEMORY.md").read_text()
    assert line in text and "- [Server wrote](project_srv.md) meanwhile" in text and kept_all(INDEX, text)


def test_an_index_write_that_would_drop_a_line_is_refused(mem, monkeypatch):
    monkeypatch.setattr(ms, "_insert", lambda text, new: text.replace("- **[Rule two](feedback_two.md)** also\n", ""))
    fill(mem, {"feedback_new.md": b"x\n"})
    got = ms.ingest_index(mem, {"added": ["- [n](feedback_new.md) x"], "removed": []}, now=WHEN)
    assert got["added"] == [] and any("would drop" in n for n in got["notes"])
    assert (mem / "MEMORY.md").read_text() == INDEX


def test_pull_tar_carries_the_manifest_first_and_the_files(mem):
    import io
    import tarfile

    buf = io.BytesIO()
    ms.pull(mem, ["feedback_one.md", "MEMORY.md", "nope.md"], False, buf)
    with tarfile.open(fileobj=io.BytesIO(buf.getvalue())) as tar:
        names = tar.getnames()
        man = json.loads(tar.extractfile(".manifest.json").read())
        got = {m: tar.extractfile(m).read() for m in names[1:]}
    assert names[0] == ".manifest.json" and sorted(names[1:]) == ["MEMORY.md", "feedback_one.md"]
    assert {f["name"]: f["sha256"] for f in man["files"]} == {n: sha(b) for n, b in got.items()}


# --- the gateway verbs ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("cmd,want", [
    ("memory-pull --manifest", ("memory-pull", True, [])),
    ("memory-pull a.md MEMORY.md", ("memory-pull", False, ["a.md", "MEMORY.md"])),
    ("memory-ingest", ("memory-ingest", False)),
    ("memory-ingest --index", ("memory-ingest", True)),
])
def test_gateway_offers_the_memory_verbs(cmd, want):
    import shlex

    assert cc_remote.classify(shlex.split(cmd)) == want


@pytest.mark.parametrize("cmd", ["memory-pull ../x.md", "memory-pull .git", "memory-pull --manifest a.md",
                                 "memory-pull " + " ".join(f"f{i}.md" for i in range(201)), "memory-ingest --bogus",
                                 "memory-ingest x.md", "memory-pull sub/a.md"])
def test_gateway_refuses_other_memory_words(cmd):
    import shlex

    with pytest.raises(cc_remote.Refused):
        cc_remote.classify(shlex.split(cmd))


def gateway(cmd, stdin=b""):
    e = {**os.environ, "SSH_ORIGINAL_COMMAND": cmd, "SSH_CONNECTION": "10.0.0.9 5000 10.0.0.1 22"}
    return subprocess.run([sys.executable, str(REMOTE)], input=stdin, capture_output=True, env=e, timeout=60)


def test_gateway_ingest_replies_one_json_line_and_refuses_with_exit_2(mem, tmp_path, monkeypatch):
    monkeypatch.setenv("CC_REMOTE_LOG", str(tmp_path / "cc-remote.log"))
    r = gateway("memory-ingest", json.dumps(req("project_new.md", memfile("project_new.md"))).encode())
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["result"] == "new"
    r = gateway("memory-ingest", json.dumps(req("MEMORY.md", b"# x\n")).encode())
    assert r.returncode == 2 and b"never sent whole" in r.stderr
    r = gateway("memory-ingest", b"x" * (ms.REQUEST_MAX + 1))
    assert r.returncode == 2 and b"over" in r.stderr
    fill(mem, {"a_new.md": b"x\n"})
    r = gateway("memory-ingest --index", json.dumps({"added": ["- [a](a_new.md) x"], "removed": []}).encode())
    assert r.returncode == 0 and json.loads(r.stdout)["added"] == ["- [a](a_new.md) x"]
    log = (tmp_path / "cc-remote.log").read_text()
    assert "ALLOW 'memory-ingest'" in log and "REFUSE 'memory-ingest'" in log


# --- memory_sync.py: the laptop side ----------------------------------------------------------------------------------


@pytest.fixture
def box(tmp_path, monkeypatch):
    """Server memory folder + tracker; laptop memory folder + tracker + config; ssh = the stub that runs the gateway."""
    monkeypatch.setenv("CC_CLAUDE_BIN", str(tmp_path / "claude-stub-never-runs"))
    srv = tmp_path / "srv-memory"
    fill(srv, {"MEMORY.md": INDEX.encode(), "feedback_one.md": memfile("feedback_one.md"),
               "feedback_two.md": memfile("feedback_two.md"), "project_old.md": memfile("project_old.md"),
               "memory_index_more.md": b"# More\n", "project_x.md.superseded": b"old\n"})
    lap = tmp_path / "lap-memory"
    (lap / ".git").mkdir(parents=True)
    (lap / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (tmp_path / "laptop-host").write_text("laptop\n")
    stub = tmp_path / "ssh_stub.py"
    stub.write_text(STUB)
    server_env = {"CC_MEMORY_DIR": str(srv), "CC_REMOTE_LOG": str(tmp_path / "cc-remote.log"),
                  "NEUROGEN_HOST_FILE": str(tmp_path / "no-host"), "SESSION_TRACKER_DIR": str(tmp_path / "srv-tracker"),
                  "SESSION_TRACKER_CONFIG": str(tmp_path / "srv-config.json")}
    (tmp_path / "lap-config.json").write_text(json.dumps({"host": {"server_ssh": "srv",
                                                                   "sync": {"memory_dir": str(lap)}}}))
    for k, v in {"NEUROGEN_HOST_FILE": str(tmp_path / "laptop-host"),
                 "SESSION_TRACKER_DIR": str(tmp_path / "lap-tracker"),
                 "SESSION_TRACKER_CONFIG": str(tmp_path / "lap-config.json"),
                 "CC_SSH_BIN": f"{sys.executable} {stub}", "CC_STUB_SERVER_ENV": json.dumps(server_env),
                 "CC_STUB_REMOTE": str(REMOTE)}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("CC_MEMORY_DIR", raising=False)
    return {"tmp": tmp_path, "srv": srv, "lap": lap, "tracker": tmp_path / "lap-tracker",
            "srv_tracker": tmp_path / "srv-tracker"}


def run_sync():
    r = subprocess.run([sys.executable, str(SYNC)], capture_output=True, text=True, env=dict(os.environ), timeout=120)
    return r.returncode, r.stdout, r.stderr


def tree(d):
    return {p.name: p.read_bytes() for p in d.iterdir() if p.is_file() and not p.name.startswith(".")}


def same_trees(box):
    assert tree(box["lap"]) == tree(box["srv"])
    for name in tree(box["srv"]):
        assert (box["lap"] / name).stat().st_mtime == (box["srv"] / name).stat().st_mtime, name


def test_first_sync_makes_the_laptop_folder_equal_the_servers(box):
    rc, out, err = run_sync()
    assert rc == 0, (out, err)
    same_trees(box)
    assert (box["lap"] / ".git" / "HEAD").exists()
    assert "memory: pulled 6 files, removed 0" in out.splitlines()
    assert temps(box["lap"]) == []
    rc, out, _ = run_sync()
    assert (rc, out) == (0, "memory: up to date\n")


def test_a_new_laptop_file_and_its_line_reach_the_server(box):
    assert run_sync()[0] == 0
    data = memfile("project_lap.md", desc="laptop work")
    (box["lap"] / "project_lap.md").write_bytes(data)
    line = "- [Laptop work](project_lap.md) 12-06: written on the laptop"
    text = (box["lap"] / "MEMORY.md").read_text().replace("## Current work\n", f"## Current work\n{line}\n")
    (box["lap"] / "MEMORY.md").write_text(text)
    rc, out, err = run_sync()
    assert rc == 0, (out, err)
    assert "memory: project_lap.md: sent (new)" in out.splitlines()
    assert (box["srv"] / "project_lap.md").read_bytes() == data
    srv_index = (box["srv"] / "MEMORY.md").read_text()
    assert line in srv_index and kept_all(INDEX, srv_index)
    same_trees(box)


def test_a_conflicting_edit_keeps_both_and_is_reported(box):
    assert run_sync()[0] == 0
    server = memfile("feedback_one.md", body="Server edit.\n")
    (box["srv"] / "feedback_one.md").write_bytes(server)
    laptop = memfile("feedback_one.md", body="Laptop edit.\n")
    (box["lap"] / "feedback_one.md").write_bytes(laptop)
    rc, out, err = run_sync()
    assert rc == 0, (out, err)
    conflict = [x for x in out.splitlines() if x.startswith("memory: feedback_one.md: conflict, kept on the server as ")]
    assert len(conflict) == 1
    kept = conflict[0].rsplit(" ", 1)[1]
    assert (box["srv"] / "feedback_one.md").read_bytes() == server
    assert (box["srv"] / kept).read_bytes() == laptop
    same_trees(box)


def test_a_laptop_edit_on_an_unchanged_server_file_replaces_it(box):
    assert run_sync()[0] == 0
    new = memfile("feedback_two.md", body="Better.\n")
    (box["lap"] / "feedback_two.md").write_bytes(new)
    rc, out, _ = run_sync()
    assert rc == 0 and "memory: feedback_two.md: sent (replaced)" in out.splitlines()
    assert (box["srv"] / "feedback_two.md").read_bytes() == new
    same_trees(box)


def test_a_server_change_is_pulled_and_a_server_deletion_removes_the_laptop_copy(box):
    assert run_sync()[0] == 0
    (box["srv"] / "feedback_two.md").write_bytes(b"server edit\n")
    (box["srv"] / "project_old.md").unlink()
    rc, out, _ = run_sync()
    assert rc == 0 and "memory: pulled 1 file, removed 1" in out.splitlines()
    same_trees(box)


def test_index_removal_and_other_index_edits_are_reported_and_the_servers_copy_comes_back(box):
    assert run_sync()[0] == 0
    gone = "- **[Rule two](feedback_two.md)** also"
    (box["lap"] / "MEMORY.md").write_text(INDEX.replace(gone + "\n", ""))
    (box["lap"] / "memory_index_more.md").write_text("# More\n- laptop line\n")
    (box["lap"] / "feedback_one.md").unlink()
    rc, out, err = run_sync()
    assert rc == 0, (out, err)
    assert f"memory: MEMORY.md: not applied: {gone} (removed on the laptop)" in out.splitlines()
    assert "memory: memory_index_more.md: changed here, not applied (the server's copy is pulled)" in out.splitlines()
    assert "memory: feedback_one.md: deleted here, not applied (the server's copy is pulled)" in out.splitlines()
    assert (box["srv"] / "MEMORY.md").read_text() == INDEX
    same_trees(box)


def test_a_refused_ingest_stops_the_run_before_the_pull(box):
    assert run_sync()[0] == 0
    (box["lap"] / "big.md").write_bytes(b"x" * (600 * 1024))
    (box["srv"] / "feedback_two.md").write_bytes(b"server edit\n")
    rc, out, _ = run_sync()
    assert rc == 1
    assert any(x.startswith("memory: big.md: refused:") for x in out.splitlines())
    assert "memory: nothing pulled: a file was not sent" in out.splitlines()
    assert (box["lap"] / "feedback_two.md").read_bytes() == memfile("feedback_two.md")
    assert (box["lap"] / "big.md").exists()


def test_a_local_name_the_server_cannot_take_is_kept_and_not_sent(box):
    assert run_sync()[0] == 0
    (box["lap"] / "notes.txt").write_text("laptop scratch\n")
    rc, out, _ = run_sync()
    assert rc == 0 and "memory: notes.txt: not sent (not a memory file name), kept here" in out.splitlines()
    assert (box["lap"] / "notes.txt").exists() and not (box["srv"] / "notes.txt").exists()


def test_first_sync_with_a_laptop_index_does_not_send_index_lines(box):
    fill(box["lap"], {"MEMORY.md": (INDEX + "- [Stale](project_stale.md) old\n").encode()})
    rc, out, _ = run_sync()
    assert rc == 0
    assert "memory: MEMORY.md: first sync, laptop index lines not sent (no base to compare)" in out.splitlines()
    assert (box["srv"] / "MEMORY.md").read_text() == INDEX
    same_trees(box)


def test_first_sync_saves_differing_laptop_files_instead_of_making_conflicts(box):
    fill(box["lap"], {"feedback_one.md": b"an older laptop copy\n", "project_lap.md": b"only on the laptop\n"})
    rc, out, err = run_sync()
    assert rc == 0, (out, err)
    saved = box["tracker"] / "memory-sync" / "first-sync" / "feedback_one.md"
    assert f"memory: feedback_one.md: first sync, differs from the server: not sent, laptop copy saved as {saved}" \
        in out.splitlines()
    assert saved.read_bytes() == b"an older laptop copy\n"
    assert "memory: project_lap.md: sent (new)" in out.splitlines()
    assert not list(box["srv"].glob("*.laptop-*")) and not (box["srv_tracker"] / "inbox").exists()
    same_trees(box)


def test_a_kept_name_is_reported_once(box):
    assert run_sync()[0] == 0
    (box["lap"] / "notes.txt").write_text("laptop scratch\n")
    assert "not sent" in run_sync()[1]
    assert run_sync()[1] == "memory: up to date\n"
    (box["lap"] / "notes.txt").write_text("changed\n")
    assert "memory: notes.txt: not sent" in run_sync()[1]


def test_a_file_written_here_during_the_sync_skips_the_pull(box, monkeypatch):
    assert run_sync()[0] == 0
    (box["srv"] / "feedback_two.md").write_bytes(b"server edit\n")
    import memory_sync

    real = memory_sync.fetch_tar

    def racing(cfg, names):
        got = real(cfg, names)
        (box["lap"] / "feedback_two.md").write_bytes(b"a laptop session wrote this mid-sync\n")
        return got

    monkeypatch.setattr(memory_sync, "fetch_tar", racing)
    rc = memory_sync.main()
    assert rc == 0
    assert (box["lap"] / "feedback_two.md").read_bytes() == b"a laptop session wrote this mid-sync\n"
    # the next run pushes it against the old base: the server moved on, so a conflict keeps both
    rc, out, _ = run_sync()
    assert rc == 0 and any(x.startswith("memory: feedback_two.md: conflict") for x in out.splitlines())
    same_trees(box)


def test_unreachable_server_exits_3_and_changes_nothing(box, monkeypatch):
    assert run_sync()[0] == 0
    (box["lap"] / "project_lap.md").write_bytes(b"unsent\n")
    before = tree(box["srv"])
    monkeypatch.setenv("CC_STUB_DOWN", "1")
    rc, out, err = run_sync()
    assert rc == 3 and "server unreachable" in err
    assert tree(box["srv"]) == before and (box["lap"] / "project_lap.md").read_bytes() == b"unsent\n"


def test_server_role_exits_4(box, monkeypatch):
    monkeypatch.setenv("NEUROGEN_HOST_FILE", str(box["tmp"] / "no-host"))
    rc, _, err = run_sync()
    assert rc == 4 and "laptop only" in err
    assert tree(box["lap"]) == {}
