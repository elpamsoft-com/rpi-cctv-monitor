#!/bin/sh
set -eu

# xinit runs the X server on a private VT and drops privileges for the client.
export XAUTHORITY=/run/cctv-monitor/Xauthority
install -d -m 0755 -o cctv-monitor -g cctv-monitor /run/cctv-monitor/status
install -m 0600 /dev/null "$XAUTHORITY"
printf 'add :1 . %s\n' "$(mcookie)" | xauth -q
chgrp cctv-monitor "$XAUTHORITY"
chmod 0640 "$XAUTHORITY"
export HOME=/run/cctv-monitor/status
export SDL_VIDEODRIVER=x11
exec /usr/bin/xinit /usr/bin/setpriv --reuid=cctv-monitor --regid=cctv-monitor --init-groups --no-new-privs \
    /usr/bin/python3 -I -u /opt/cctv-monitor/current/monitor.py \
    -- /usr/lib/xorg/Xorg :1 vt8 -auth "$XAUTHORITY" -nolisten tcp -noreset -s 0 -dpms
