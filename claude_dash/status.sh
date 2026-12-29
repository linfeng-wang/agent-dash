#!/bin/sh
# Claude Code's status line. Claude tells only its status line how much of your plan is left,
# so this keeps what it says for the dashboard, then shows your own status line if you had one.
dir=$(dirname "$0")
input=$(cat)
id=$(printf '%s' "$input" | sed -n 's/.*"session_id" *: *"\([A-Za-z0-9_-]*\)".*/\1/p' | head -n 1)
if [ -n "$id" ]; then
  mkdir -p "$dir/status"
  printf '%s' "$input" > "$dir/status/$id.tmp" && mv "$dir/status/$id.tmp" "$dir/status/$id.json"
fi
if [ -s "$dir/status-line.sh" ]; then
  printf '%s' "$input" | sh "$dir/status-line.sh"
fi
exit 0
