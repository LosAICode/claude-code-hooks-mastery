# CC131: the conductor's stalled cards of 2026-12-08, traced (Do 1)

Read only, 2026-12-08 22:55 to 2026-12-09 03:50. Sources: `cc asks --open`, `~/.claude/session-tracker/conductor.json`,
each session's transcript (`~/.claude/projects/-opt-claude-code-hooks-mastery/<sid>.jsonl`) and `jobs/<sid8>/state.json`,
`/var/log/cc-conduct.log`, `git -C <worktree> log -1`. Every card carried `cause: cause not known` (CC91 finds only
hook failures, don't-ask refusals and refused claims). Context = input + cache_read + cache_creation of the last
real assistant record. All build turns ran on claude-opus-5-5.

| ref | ask | card (filed) | sid8 | cause found | last commit | context | status now |
|---|---|---|---|---|---|---|---|
| engine/R16 | ef0bcd | ended turn, no ask (12-03 20:34) | 1da83293 | ended on a "next session: run …" handoff (its text says context limit; it was 92k) | 21c32c080 | 92k | on-branch |
| documents/DOC2 | 86ae19 | busy 192 min (12-04 23:58) | 5e2e5e5b | weekly usage limit ("You've hit your weekly limit · resets 3am", 12-05 05:28) | b2e22f0b3 | 189k | on-branch |
| social-media/SM4 | 7dbb3a | ended turn, no ask (12-08 12:50) | 9d12d884 | ended on a handoff; now held by live 290c97e5 | 7f784d832 | 75k | on-branch |
| apps/APP2 | 76212f | ended turn, no ask (13:16) | 364b6a38 | ended its turn while its builder teammate was still running; the teammate never reported | a024af23e | 166k | on-branch |
| engine/R10 | 0d435b | busy 182 min (15:38) | c8b62d4d | still working at the card; landed later (836a6c7aa) | 19c5f89ef | 110k | on-main |
| comms/30 | 2413ce | ended turn, no ask (16:50) | f1fd2653 | gave the prompt back (waits on 14, 17, 19) | none | 93k | pending |
| assets/AS14 | 9a5073 | ended turn, no ask (18:34) | 4fb47a7a | ended on a handoff with work left (one Websites test red, org-access tests not rerun) | e7d183c28 | 100k | on-branch |
| ads-manager/AM5 | fbd2e3 | ended turn, no ask (18:38) | 9de941f7 | done with its tests, ended on a handoff at the context ceiling | 047a94ff5 | 263k | on-branch |
| ads-manager/AM7 | 268e55 | busy 180 min (19:36) | d7649d92 | still working at the card; landed later (297fee241) | ebeefd417 | 183k | on-main |
| ads-manager/AM9 | 745e08 | busy 180 min (19:38) | 678a63c1 | still working (rerunning its test at 02:48) | e185845b4 | 192k | on-branch |
| affiliate/AFF14 | dd2111 | busy 180 min (19:44) | c27ebe4a | working at the card, landed (6bfaaa479), then ended at the context ceiling | 4c1c51063 | 262k | on-main |
| connections/CA13 | 9c594e | busy 182 min (19:52) | abe238a1 | working at the card, then ended at the context ceiling ("hit its context limit at a clean point") | c1b2a2d06 | 263k | on-branch |
| connections/CA6 | 9c9cb6 | busy 182 min (19:54) | 7c93f237 | still working at the card; landed later (f1c34a012) | 4f04b07aa | 219k | on-main |
| funnels/FN14 | ef7216 | busy 180 min (19:54) | 512a8536 | still working (affected rerun after 4 fixes) | 98b5f6ba8 | 201k | on-branch |
| org-roles/ORG8 | cd59db | busy 180 min (19:58) | 2113e55e | still working at the card; landed later (4c50e3757) | 79d2147c0 | 209k | on-main |
| websites/W38 | be7d82 | busy 180 min (21:34) | 573e8dce | still working (rerun after a fix) | f2a14f0e4 | 249k | on-branch |
| org-roles/ORG2 | ca6ad3 | ended turn, no ask (20:48) | 4a758d22 | ended on a handoff (affected run, /verify, land left) | 5de31f267 | 81k | on-branch |
| org-roles/ORG5 | 7a35f5 | plan busy 46 min (21:16) | 26f57806 | still working (now building, tests running) | 96f7ca788 | 131k | on-branch |
| funnels/FN20 | 70ee6e | ended turn, no ask (21:52) | 1cac65fd | ended its turn while its builder was still running two test runs | 441a1836b | 126k | running |

The three "waiting on permission prompt" cards (FN16 6c61aa, comms/22 d88320, AFF17 28106d) were not blocked at
03:50: FN16 and AFF17 were working, comms/22 waits on the owner's migration (its own card c0558f). Not in scope.

## Causes, counted

| Cause | Cards | What CC131 does |
|---|---|---|
| Busy past the limit but still working (the limit is wall time, not a stall test) | 11: R10, AM7, AM9, CA6, FN14, ORG8, W38, ORG5, plus AFF14, CA13 until they hit the ceiling | no card while the transcript moves or something is in flight |
| Ended its turn on a "next session" handoff | 4: R16, SM4, AS14, ORG2 | one resume telling it to carry on; the build note says not to end on a handoff |
| Ended at the context ceiling (~262k, all three within 500 tokens) | 3: AM5, AFF14, CA13 | over 250k: a handoff note, then a fresh session |
| Ended its turn while its own builder still ran | 2: APP2, FN20 | in flight = not stalled; once quiet, one resume |
| Gave the prompt back (`pending`) | 1: comms/30 | parked, no card |
| Weekly usage limit | 1: DOC2 | no card and no resume while the usage limit holds; one resume after |

One cause explains most: the busy limit counts minutes, so 11 of 19 cards were filed on sessions doing their work.
Six of them landed on main afterwards.
