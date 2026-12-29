#!/usr/bin/env bash
# Gets the newest robot code from GitHub, restarts, and goes back if the new version doesn't start.
#   robot update           stops if code on the robot was edited by hand
#   robot update --force   replaces hand edits (a copy is kept)
# Everything is inside main() so that replacing this file while it runs is safe.
main() {
  set -euo pipefail
  local repo="${ROBOT_REPO:-https://github.com/5SeanSean/Conqueror.git}" branch="${ROBOT_BRANCH:-robot-link}"
  local root="${ROBOT_ROOT:-$HOME/robot}" files="app tests README.md install.sh requirements.txt robot update.sh"
  [ "$(id -u)" -ne 0 ] || { echo "Run this without sudo."; exit 1; }
  command -v git >/dev/null || { echo "Installing git"; sudo apt-get install -y -qq git; }
  mkdir -p "$root/.update"; cd "$root"
  local up="$root/.update" src="$root/.update/repo"
  exec 9>"$up/lock"; flock -n 9 || { echo "An update is already running."; exit 1; }

  # Once robot-link is merged and deleted, follow main.
  git ls-remote --exit-code --heads "$repo" "$branch" >/dev/null 2>&1 || branch=main
  echo "Checking $branch on GitHub"
  if [ ! -d "$src/.git" ]; then
    rm -rf "$src"
    git clone -q --depth 1 --filter=blob:none --sparse --branch "$branch" "$repo" "$src"
    git -C "$src" sparse-checkout set Jetson
  fi
  git -C "$src" fetch -q --depth 1 origin "$branch"
  git -C "$src" reset -q --hard FETCH_HEAD
  [ -f "$src/Jetson/app/server.py" ] || { echo "No robot code on $branch. Nothing changed."; exit 1; }
  local new old; new=$(git -C "$src" log -1 --format='%h %s'); old=$(cat "$up/version" 2>/dev/null || true)

  # Hand edits since the last update
  local f edited=""
  if [ -d "$up/installed" ]; then
    for f in $files; do
      edited+=$(diff -rq -x __pycache__ "$up/installed/$f" "$root/$f" 2>&1 || true)
    done
  fi
  if [ -n "$edited" ] && [ "${1:-}" != "--force" ]; then
    echo "Code on this robot was edited since the last update, so I stopped:"; echo "$edited"
    echo "To replace it anyway (a copy is kept): robot update --force"; exit 1
  fi
  if [ "$new" = "$old" ] && [ -z "$edited" ]; then echo "Already up to date: $new"; exit 0; fi

  # Fresh robot: put the code in place and let the installer do the rest
  if [ ! -x "$root/.venv/bin/python" ]; then
    copy "$src/Jetson" "$root"; copy "$src/Jetson" "$up/installed"; echo "$new" > "$up/version"
    exec 9>&-; exec ./install.sh
  fi

  echo "Installing: $new"
  if ! cmp -s "$src/Jetson/requirements.txt" requirements.txt; then .venv/bin/pip install -q -r "$src/Jetson/requirements.txt"; fi
  (cd "$src/Jetson" && PYTHONDONTWRITEBYTECODE=1 "$root/.venv/bin/python" -c 'import app.server') \
    || { echo "The new version has an error, so nothing was changed."; exit 1; }
  local keep="$up/previous"
  [ -z "$edited" ] && [ -d "$up/installed" ] || keep="$up/edited-$(date +%Y%m%d-%H%M%S)"
  copy "$root" "$keep"
  copy "$src/Jetson" "$root"
  if restart; then
    copy "$src/Jetson" "$up/installed"; echo "$new" > "$up/version"
    echo "Updated and running."
    [ "$keep" = "$up/previous" ] || echo "Your old code is in $keep"
  else
    echo "The new version didn't start. Going back to the old one."
    copy "$keep" "$root"
    if restart; then echo "The old version is running again."; else echo "The old version isn't starting either. See: robot logs"; fi
    exit 1
  fi
}

copy() {   # copy <from> <to>: only the robot's code, never its data, models or settings
  local f; mkdir -p "$2"
  for f in $files; do
    rm -rf "$2/$f.new"
    if [ -e "$1/$f" ]; then cp -a "$1/$f" "$2/$f.new"; rm -rf "$2/$f"; mv "$2/$f.new" "$2/$f"; else rm -rf "$2/$f"; fi
  done
}

restart() {
  local port i ok=0
  sudo systemctl restart robot || return 1
  port=$(cd "$root" && .venv/bin/python -c 'from app.config import load; print(load()["port"])') || return 1
  for i in $(seq 1 25); do     # it has to answer several times in a row, not just start and crash
    sleep 1
    if curl -fs -m 2 -o /dev/null "http://127.0.0.1:$port/"; then ok=$((ok+1)); [ $ok -ge 4 ] && return 0; else ok=0; fi
  done
  return 1
}

main "$@"; exit
