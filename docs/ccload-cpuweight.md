# CCLOAD: production CPUWeight drop-in (owner step)

Sessions' heavy work runs at `CPUWeight=50` (slots.py). Give production 20x that share. Install as root; it takes
effect at each unit's next restart (a deploy window), so no restart is needed for it alone:

```
for u in neurogenserver neurogenserver-web@ neurogenserver-celery neurogenserver-celery-magnus \
         neurogenserver-celery-beat neurogenserver-channels neurogenserver-voice; do
  mkdir -p /etc/systemd/system/$u.service.d
  printf '[Service]\nCPUWeight=1000\n' > /etc/systemd/system/$u.service.d/cpuweight.conf
done
systemctl daemon-reload
```

Check after the next window: `systemctl show -p CPUWeight neurogenserver` = 1000.
Undo: remove the `cpuweight.conf` files and `systemctl daemon-reload`.

The real capacity fix is RAM (swap is full at 7 GB) or moving tests and sandboxes to a second box.
