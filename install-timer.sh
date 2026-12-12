#!/bin/sh
# Install and start the daily timer as a user unit (the units of systemd/ are linked, so the repository stays the source).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.config/systemd/user"
ln -sf "$here/systemd/upstream-watch.service" "$HOME/.config/systemd/user/upstream-watch.service"
ln -sf "$here/systemd/upstream-watch.timer" "$HOME/.config/systemd/user/upstream-watch.timer"
systemctl --user daemon-reload
systemctl --user enable --now upstream-watch.timer
systemctl --user list-timers upstream-watch.timer --no-pager
