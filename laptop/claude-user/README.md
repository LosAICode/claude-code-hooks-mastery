# User-level Claude files for the laptop (CC114)

`scripts/laptop/setup-cc.sh` (NeuroGenServer) copies this folder into the laptop's `/root/.claude/`
(`commands/` → `/root/.claude/commands/`, `skills/` → `/root/.claude/skills/`). The laptop cannot read the server's
`/root/.claude` (the CC111 gateway allows git and a fixed input list only), so the copies travel in this repo, and
`laptop_sync.py` keeps them current.

**The source is the server's `/root/.claude`.** A session that edits `/root/.claude/commands/verify.md` or
`/root/.claude/skills/fable-plans-opus-codes/` copies the new file here in the same session. This repo is public:
never put a secret, a key or a customer detail in these files.
