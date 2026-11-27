# CCLOAD: production first on the CPU (owner step)

Production (the neurogenserver units, Postgres, Redis, the web server) runs in `system.slice`. The Claude sessions
and everything they start run in `user.slice`; slots.py also puts its heavy-work scopes there
(`--slice=user.slice`, `CPUWeight=50`). At the top level both slices have weight 100, so a busy box splits the CPU
half and half.

Owner's choice (2026-11-22): lower `user.slice` so all session work yields to production. Run as root. It takes
effect at once and persists across reboots. No restart is needed:

```
systemctl set-property user.slice CPUWeight=25
```

Check: `cat /sys/fs/cgroup/user.slice/cpu.weight` = 25. Undo: `systemctl set-property user.slice CPUWeight=100`.

Why not `CPUWeight=1000` drop-ins on the neurogenserver units (the prompt's first idea): those only compete
inside `system.slice`. They would put the app ahead of its own Postgres and Redis, and would change nothing
between production and the sessions.

Memory guard: this kernel has no `/proc/pressure/memory` (PSI is off), so slots.py admits on MemAvailable >= 1.5 GB
alone, and `slots.py status` shows `PSI n/a`.

The real capacity fix is RAM (swap 6 of 12 GB used, about 2 GB available on 2026-11-22) or moving tests and
sandboxes to a second box.
