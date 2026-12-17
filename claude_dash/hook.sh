#!/bin/sh
# Sends one Claude Code event to the dashboard. Must never slow down or break
# Claude, so it gives up quickly and always succeeds.
#   hook.sh         frequent events; skipped for a minute after a failure
#   hook.sh always  events that matter most (a turn starting or ending)
#   hook.sh ask     a permission prompt; waits for an answer from the dashboard,
#                   while the normal prompt in the terminal keeps working
dir=$(dirname "$0")
down="$dir/unreachable"
. "$dir/target"   # sets DASH_URL

if [ -z "$1" ] && [ -n "$(find "$down" -mmin -1 2>/dev/null)" ]; then
  cat >/dev/null
  exit 0
fi

where= title=
if [ -n "$TMUX_PANE" ]; then
  where=$(tmux display-message -p -t "$TMUX_PANE" \
    '#{pane_id}:#{session_name}:#{window_index}.#{pane_index}:#{window_name}' \
    2>/dev/null | tr -d '\r\n')
  # Whether you named the window yourself, the machine, and the pane's title.
  title=$(tmux display-message -p -t "$TMUX_PANE" \
    '#{?automatic-rename,0,1}:#{host}:#{pane_title}' 2>/dev/null | tr -d '\r\n')
fi

mode=$1
set -- -K "$dir/curl.conf" -H "X-Dash-Tmux: $where" -H "X-Dash-Title: $title" -H "X-Dash-Socket: ${TMUX%%,*}" \
  --data-binary @-

if [ "$mode" = ask ]; then
  # exec: the wait must end as soon as Claude ends this hook.
  exec curl "$@" -m 86000 "$DASH_URL/api/ask" 2>/dev/null
fi

if curl "$@" "$DASH_URL/api/event" >/dev/null 2>&1; then
  [ -e "$down" ] && rm -f "$down"
else
  touch "$down" 2>/dev/null
fi
exit 0
