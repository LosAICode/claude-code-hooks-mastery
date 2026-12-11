"""CC67: the Approval Desk page (docs/pages/cc-approvals.html) puts "Needs you" first. Pure: reads the HTML text, no
browser, no app. The ids, the db names and every write shape stay as CC61-CC66 made them."""
import re
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parent.parent / "docs" / "pages" / "cc-approvals.html"
HTML = PAGE.read_text()
MARKUP, _, SCRIPT = HTML.partition("<script>")
STYLE = HTML.split("<style>", 1)[1].split("</style>", 1)[0]

KEPT_IDS = ("conduct", "pause", "g-working", "g-waiting", "g-blocked", "g-done", "pace-fill", "pace-gone", "pace-stop",
            "pace-text", "notice", "start-sec", "queue-text", "queue-acts", "l-queue", "l-start", "groups", "empty",
            "l-working", "l-next", "l-blocked", "l-done", "foot")


def pos(needle):
    i = MARKUP.find(needle)
    assert i >= 0, needle
    return i


@pytest.mark.parametrize("ident", KEPT_IDS + ("needs", "stale"))
def test_each_id_is_in_the_markup_exactly_once(ident):
    assert MARKUP.count(f'id="{ident}"') == 1


def test_the_change_box_keeps_its_id():
    assert 'ta.id = "change-" + c.id' in SCRIPT


def test_start_next_comes_right_after_the_title_and_its_stats_then_needs_you_and_pipeline():
    # Owner 11-28 (CC68): a long Needs you list buried Start next, so Start next sits above it.
    needs = pos('<section id="needs"')
    assert pos("<h1") < pos('id="g-working"') < pos('id="pace-text"') < pos('id="start-sec"') < needs < pos('id="l-working"') < pos('id="foot"')
    assert needs < pos('id="stale"') < pos('id="groups"') < pos('id="notice"')


def test_the_sticky_header_is_the_title_row_and_the_stats_line():
    # Owner 11-28: the gauges and the week pace sit in the title, so they stay at the very top above Needs you.
    header = MARKUP.split('<header class="strip">', 1)[1].split("</header>", 1)[0]
    assert "<h1>Approval Desk</h1>" in header and 'id="conduct"' in header and 'id="pause"' in header
    for ident in ("g-working", "g-waiting", "g-blocked", "g-done", "pace-fill", "pace-gone", "pace-stop", "pace-text"):
        assert f'id="{ident}"' in header, ident
    assert 'id="notice"' not in header and 'id="groups"' not in header
    assert re.search(r"header\.strip \{[^}]*position: sticky; top: env\(safe-area-inset-top, 0px\)", STYLE)


def test_the_script_reads_needs_blocks_and_at_and_words_the_meta_and_the_empty_line():
    assert "b.needs" in SCRIPT and ".blocks" in SCRIPT and ".at" in SCRIPT
    assert '"holds "' in SCRIPT and '" prompt"' in SCRIPT and '" prompts"' in SCRIPT and '"waited "' in SCRIPT
    assert "held_refs" in SCRIPT and '" more"' in SCRIPT
    assert "Nothing needs you. " in SCRIPT and '" session working."' in SCRIPT and '" sessions working."' in SCRIPT
    assert "Needs you · " in SCRIPT


def test_the_heading_count_and_the_gauge_are_one_number():
    assert re.search(r'\$\("g-waiting"\)\.textContent = waitingCount\(\)', SCRIPT)
    assert re.search(r'"Needs you · " \+ waitingCount\(\)', SCRIPT)


def test_one_primary_approve_per_card_render_path():
    # the answer row, Send in the change box, and CC71's Send in a decision row's answer box
    assert SCRIPT.count('btn("approve"') == 3
    body = SCRIPT.split("function card(c)", 1)[1].split("\n  function ", 1)[0]
    assert body.count('btn("approve"') == 2


def test_every_button_has_visible_text_or_an_aria_label():
    for m in re.finditer(r"<button\b[^>]*>(.*?)</button>", MARKUP, re.S):
        assert m.group(1).strip() or "aria-label" in m.group(0)
    for m in re.finditer(r'el\("button", [^,)]+\)', SCRIPT):  # no text argument
        raise AssertionError(f"button without text: {m.group(0)}")
    assert '"Copy the resume line for "' in SCRIPT and '"Copy the line for "' in SCRIPT


def test_the_confirm_button_is_green_and_its_label_starts_with_its_text():
    assert re.search(r'button\("go", "Confirm: start anything in cc next", "Confirm: start anything in cc next', SCRIPT)
    assert re.search(r"#queue-acts \.go[^{]*\{[^}]*background: var\(--go\)", STYLE)


def test_the_stale_warning_is_a_status_region_with_its_words():
    tag = re.search(r'<[^>]*id="stale"[^>]*>', MARKUP).group(0)
    assert 'role="status"' in tag and "hidden" in tag
    assert "has not been picked up. The sync may have stopped: run cc doctor in the terminal." in SCRIPT
    assert "35 * 60000" in SCRIPT


def test_answered_cards_fold_into_one_details_line():
    assert "Answered, waiting for pickup · " in SCRIPT


def test_live_regions_and_touch_sizes():
    assert re.search(r'id="notice"[^>]*aria-live="polite"|aria-live="polite"[^>]*id="notice"', MARKUP)
    assert re.search(r'id="conduct"[^>]*aria-live="polite"|aria-live="polite"[^>]*id="conduct"', MARKUP)
    assert re.search(r"details summary \{[^}]*min-height: 44px", STYLE)
    assert re.search(r"details img \{[^}]*max-width: 100%; height: auto", STYLE)


def test_a_retry_says_retry_sent_but_still_writes_approve():
    assert "Retry sent" in SCRIPT
    assert 'send(c, "approve", "")' in SCRIPT


def test_a_cc131_stalled_card_is_adopt_or_stop_with_no_reply():
    assert 'c.kind === "stalled"' in SCRIPT
    assert 'return ["Adopt", null, "Stop"]' in SCRIPT
    assert "if (chg) row.append(b2)" in SCRIPT  # no reply box for it
    assert '"stalled"' in re.search(r"const KNOWN = new Set\(\[[^\]]*\]\)", SCRIPT).group(0)


@pytest.mark.parametrize("shape", [
    'db.doc("answers/" + c.id).set({ kind, text: text || "", at: new Date().toISOString(), prompt: c.ref })',
    'db.doc("starts/" + startId(r.ref)).set({ ref: r.ref, at: new Date().toISOString(), op })',
    'db.doc("control/pause").set({ paused: true, at: new Date().toISOString() })',
    'db.doc("state/board").onSnapshot(', 'db.collection("answers").onSnapshot(',
    'db.doc("control/pause").onSnapshot(', 'db.collection("starts").onSnapshot(',
])
def test_the_db_names_and_write_shapes_are_unchanged(shape):
    assert SCRIPT.count(shape) == 1


def test_only_the_three_known_writes():
    assert SCRIPT.count(".set(") == 4  # answers/, starts/, control/pause and CC71's needs/


def test_no_internal_codename_and_the_fonts_and_viewport_stay():
    assert "magnus" not in HTML.lower()
    assert '<meta name="claude:viewport-fit-sides" content="cover">' in HTML
    assert "Bricolage+Grotesque" in HTML and "Atkinson+Hyperlegible" in HTML and "JetBrains+Mono" in HTML
    assert "padding-left: max(16px, env(safe-area-inset-left, 0px)); padding-right: max(16px, env(safe-area-inset-right, 0px))" in STYLE


# --- contrast (WCAG 2) -----------------------------------------------------------------------------------------------

def tokens(block):
    return dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6})", block))


def themes():
    light = STYLE.split(":root {", 1)[1].split("}", 1)[0]
    dark_media = STYLE.split(':root:not([data-theme="light"]) {', 1)[1].split("}", 1)[0]
    dark_attr = STYLE.split(':root[data-theme="dark"] {', 1)[1].split("}", 1)[0]
    return {"light": tokens(light), "dark": tokens(dark_media), "dark-attr": tokens(dark_attr)}


def lum(hexc):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hexc[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def ratio(a, b):
    x, y = sorted((lum(a), lum(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


def test_the_two_dark_blocks_match():
    t = themes()
    assert t["dark"] == t["dark-attr"]


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_cost_and_warn_text_reach_4_5_and_button_borders_3(theme):
    t = themes()[theme]
    assert ratio(t["cost"], t["chip"]) >= 4.5 and ratio(t["cost"], t["panel"]) >= 4.5
    assert ratio(t["warn"], t["panel"]) >= 4.5
    assert ratio(t["line"], t["panel"]) >= 3 and ratio(t["line"], t["bg"]) >= 3


def test_one_ranked_list_blocks_before_age_and_no_group_headings():
    """Owner 11-28: a session holding 7 prompts sat in a last "In a terminal" group. One list: deploy window, then what
    it holds back, then the oldest; any kind (a hand card too)."""
    rank = re.search(r"const rank = \(x\) => \[(.*?)\];", SCRIPT).group(1)
    # owner 11-28: a card answered on this page (buttons) comes before every read-only row (hand card, terminal item);
    # CC71: a decision row (answered here) and an artifact row count as answerable
    able = re.search(r"const answerable = \(x\) => (.*?);\n", SCRIPT).group(1)
    assert "x._card" in able and 'x.kind !== "hand"' in able and 'x.answer === "here"' in able
    assert rank.index("answerable(x)") < rank.index("x.ready")
    assert rank.index("x.ready") < rank.index("blocks_window")  # CC68: then ready, waits on you
    assert rank.index("blocks_window") < rank.index("x.blocks)") < rank.index("x.at")
    assert "In a terminal" not in SCRIPT and "GROUPS" not in SCRIPT
    body = SCRIPT.split("function drawCards()", 1)[1].split("\n  }\n", 1)[0]
    assert 'el("h2"' not in body and "openCards()" in body and "needItems()" in body
    assert body.count('el("h3", "divider"') == 1  # CC71: the one split, "Do elsewhere"


def test_rows_are_compact_a_two_line_preview_and_one_row_copy_lines():
    """CC67 add-on: the owner sees what waits without scrolling: a card's preview is 2 lines (CSS, not a JS cut), a line
    to copy sits beside its Copy button, the answer buttons fit one row at phone width."""
    assert re.search(r"\.preview \{[^}]*-webkit-line-clamp: 2;", STYLE)
    assert re.search(r"\.resume \{[^}]*flex-wrap: nowrap", STYLE)
    assert re.search(r"\.resume code \{[^}]*flex: 1 1 auto;[^}]*overflow: auto", STYLE)
    assert re.search(r"\.actions button \{[^}]*padding: 0 12px", STYLE)


def test_a_hand_row_keeps_its_details_folded():
    body = SCRIPT.split("function handCard(c)", 1)[1].split("\n  function ", 1)[0]
    assert "showMe(c.id" in body
    for what in ('"Last message"', '"Started in "', '"Session "', '"Its terminal hung up and the session stopped."'):
        assert all("more.append(" in x for x in body.splitlines() if what in x), what
    assert "art.append(copyRow(c.resume" in body  # the /resume line stays visible
    assert "copyRow(c.adopt" in body and 'c.id + ":adopt"' in body  # CC65: the adopt line, its own key
    assert 'head.append(el("span", "ref", c.name' not in body  # no separate sid chip


# --- round 4: the UX review ------------------------------------------------------------------------------------------

def fn_body(name):
    return SCRIPT.split(f"function {name}(", 1)[1].split("\n  function ", 1)[0]


def test_focus_survives_a_rerender_by_a_stable_key():
    assert "function keepFocus(" in SCRIPT and "[data-k=" in SCRIPT
    for k in ('":approve"', '":change"', '":hold"', '":send"', '":cancel"', '":text"', '":more"', '":copy"'):
        assert k in SCRIPT, k
    assert '"start:" + startId(r.ref)' in SCRIPT and '"queue:' in SCRIPT
    assert "const render = () => keepFocus(" in SCRIPT


def test_every_card_action_names_its_card_and_show_me_is_one_word():
    assert "Show me the plan" not in SCRIPT
    body = fn_body("card")
    for v in ("yes", "chg", "hold", '"Send"', '"Cancel"'):
        assert f'named({v}, c.ref)' in body, v
    assert 'setAttribute("aria-label", "Show me " +' in SCRIPT


def test_titles_and_reasons_clamp_at_two_lines_and_are_h3():
    for sel in (r"\.card \.title", r"\.card \.line1"):
        assert re.search(sel + r" \{[^}]*-webkit-line-clamp: 2;[^}]*overflow-wrap: anywhere", STYLE), sel
    assert 'el("h3", "title"' in SCRIPT and 'el("div", "title"' not in SCRIPT


def test_the_primary_does_not_stretch_on_a_wide_screen():
    assert re.search(r"@media \(min-width: 600px\) \{ \.actions \.approve \{ flex: 0 0 auto; min-width: 10rem; \} \}", STYLE)


def test_live_regions_change_only_when_their_words_do():
    assert "const setText = " in SCRIPT
    assert 'setText($("conduct")' in SCRIPT and 'setText(st,' in SCRIPT
    assert 'id="last-sync"' in MARKUP and "Last sync " in fn_body("renderStrip")
    notice = MARKUP.split('id="notice"', 1)[1].split("</div>", 1)[0]
    assert "last-sync" not in notice
    assert re.search(r'<div id="say" class="sr-only" aria-live="polite"></div>', MARKUP)
    assert ". The next sync carries it." in SCRIPT and "say(errs[c.id])" in SCRIPT


def test_the_stale_box_names_what_was_not_picked_up():
    for lead in ("An answer you sent", "A Start you sent", "The Pause you sent"):
        assert lead in SCRIPT


def test_copy_says_what_it_did_and_hand_rows_put_show_me_before_the_copy_line():
    assert 'label.replace(/^Copy/, "Copied")' in SCRIPT
    body = fn_body("handCard")
    assert body.index("art.append(more)") < body.index("art.append(copyRow(c.resume")


def test_round_4_css():
    assert re.search(r"article\.card > details\.more > summary \{[^}]*top: 6px", STYLE)
    assert re.search(r"\.card \.meta \{[^}]*flex-wrap: wrap", STYLE)
    assert re.search(r":root \{[^}]*color-scheme: light", STYLE)
    assert ".card-head .age" not in STYLE
    code = re.search(r"\.resume code \{([^}]*)\}", STYLE).group(1)
    assert code.count("overflow-wrap") == 1 and "max-height" not in code


# --- CC68: Enhanced Auto Mode ----------------------------------------------------------------------------------------

def test_the_pill_reads_auto_n_of_max_m_and_fixed_stays_running_cap_n():
    assert '"Auto · " + (c.cap ?? "?") + " of max " + (c.cap_max ?? "?")' in SCRIPT
    assert '"Running · cap " + (c.cap ?? "?")' in SCRIPT and 'c.mode === "auto"' in SCRIPT


def test_ready_rows_get_the_badge_and_the_heading_counts_them():
    assert '"ready, waits on you"' in SCRIPT
    assert '" could run now if you answer"' in SCRIPT
    assert "const k = readyCount();" in SCRIPT
    assert re.search(r"\(k \? .*could run now if you answer", SCRIPT)  # no clause when 0


def test_the_open_auto_queue_says_a_start_oks_a_paid_prompt():
    assert '(b.conduct || {}).mode === "auto"' in SCRIPT
    assert "A prompt that costs credits starts only when you press Start." in SCRIPT


# --- CC69: every live session in Working now -------------------------------------------------------------------------

def test_working_now_reads_origin_state_tty_since_and_words_each_state():
    body = fn_body("workingRow")
    for field in ("r.origin", "r.state", "r.tty", "r.since", "r.what", "r.task"):
        assert field in body, field
    for words in ('"waiting on you"', '"needs permission"', '"background"', '" in stage"', '"on "', '"background session"'):
        assert words in SCRIPT, words
    assert 'list("l-working", b.working, workingRow)' in SCRIPT


def test_working_now_says_how_many_more_and_where():
    assert '" more: /sessions"' in SCRIPT and "b.working_total" in SCRIPT
    assert "$(\"g-working\").textContent = (b.working || []).length;" in SCRIPT  # the gauge counts the rows shown


# --- CC71: decisions answered here, links as buttons, proofs owed and the last deploy in the strip ----------------

def test_a_decision_row_writes_a_needs_doc_with_ref_text_and_at():
    assert re.search(r'db\.doc\("needs/" \+ [^)]*\)\.set\(\{ ref: [^,]+, text[^,]*, at: new Date\(\)\.toISOString\(\) \}\)', SCRIPT)
    assert 'db.collection("needs").onSnapshot' in SCRIPT


def test_a_decision_row_has_the_answer_box_quick_replies_and_no_longer_needed():
    assert "function needAnswer(" in SCRIPT and 'n.kind === "decision"' in SCRIPT
    assert '"No longer needed"' in SCRIPT and '"no longer needed (owner, page)"' in SCRIPT
    assert "n.quick" in SCRIPT and 'el("textarea")' in SCRIPT.split("function needAnswer(", 1)[1]


def test_links_are_anchors_built_through_safe_url_never_inner_html():
    body = SCRIPT.split("function linkButton(", 1)[1].split("\n  }", 1)[0]
    assert "safeLink(" in body and 'el("a"' in body
    assert 'rel = "noopener noreferrer"' in body and 'target = "_blank"' in body
    assert "innerHTML" not in SCRIPT and "insertAdjacentHTML" not in SCRIPT and "outerHTML" not in SCRIPT
    assert '"Open the 21 questions ↗"' not in SCRIPT  # the label comes from the row, not a fixed string
    assert "↗" in body


def test_safe_url_links_are_https_only():
    assert 'const safeLink = (u) => typeof u === "string" && /^https:\\/\\/[^\\s]+$/.test(u) ? u : null;' in SCRIPT


def test_rows_answered_here_come_before_rows_done_elsewhere_and_a_failed_deploy_leads():
    rank = SCRIPT.split("const rank = (x) => [", 1)[1].split("];", 1)[0]
    assert rank.startswith('x.kind === "deploy" ? 0 : 1, answerable(x) ? 0 : 1')
    assert '"Do elsewhere"' in SCRIPT


def test_the_strip_shows_proofs_owed_and_the_last_deploy():
    header = MARKUP.split('<header class="strip">', 1)[1].split("</header>", 1)[0]
    assert 'id="g-proofs"' in header and 'id="g-deploy"' in header
    assert "b.proofs_owed" in SCRIPT and "b.last_deploy" in SCRIPT


# --- CC70: Stuck, no session: Adopt an on-branch prompt whose session is gone --------------------------------------

@pytest.mark.parametrize("ident", ["stuck-box", "l-stuck"])
def test_the_stuck_block_ids_are_in_the_markup_once_under_working_now(ident):
    assert MARKUP.count(f'id="{ident}"') == 1
    assert pos('id="l-working"') < pos('id="stuck-box"') < pos('id="l-next"')


def test_adopt_writes_the_same_starts_doc_with_op_adopt_and_says_adopt_sent():
    body = fn_body("stuckRow")
    assert 'startPrompt(r, "adopt")' in body and 'startPrompt(r, "cancel")' in body
    assert 'adopt: "Adopt sent"' in SCRIPT
    assert '"Adopt", "Adopt " + r.ref' in body  # visible text and a label naming the prompt
    for field in ("r.ref", "r.title", "r.since", "r.branch", "r.queued"):
        assert field in body, field
    assert "b.adoptable" in SCRIPT and "b.adoptable_total" in SCRIPT
    assert '"idle "' in body


def test_a_pointer_board_is_fetched_from_its_blob_and_an_inline_one_still_renders():
    """CC71b: state/board holds {asset_url, asset_id, n}; the page fetches the board JSON from that /_blob/ url only,
    keeps an inline board working, ignores a stale fetch, and says so when the fetch fails."""
    assert "asset_url" in SCRIPT and "fetch(" in SCRIPT
    i = SCRIPT.index('db.doc("state/board")')
    handler = SCRIPT[i:i + 900]
    assert "loadBoard(" in handler
    fn = SCRIPT[SCRIPT.index("function loadBoard"):][:1200]
    assert 'startsWith("/_blob/")' in fn and "boardSeq" in fn and "The board did not load" in fn
    assert "innerHTML" not in fn
