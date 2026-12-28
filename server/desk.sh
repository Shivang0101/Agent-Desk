#!/usr/bin/env bash
# Everyday commands on the server. setup.sh makes them available as `desk`.
set -euo pipefail
umask 077
export DOCKER_CLI_HINTS=false
home=${DESK_HOME:-/opt/agent-desk}

usage() {
  cat <<'T'
Usage: desk COMMAND
  status                    which version runs, and whether everything answers
  check                     ask each AI model one tiny question
  key NAME                  enter or change an AI key, for example: desk key GROQ_API_KEY
  person NAME               add someone who can sign in, or give them a new password
  remove-person NAME
  people
  workspace COMPANY NAME    make a workspace, and print the link that makes you its owner
  logs [PART]               follow the logs; stop with Ctrl+C
  start, stop
  back                      go back to the version before
  backup                    save the data now. This also happens every night
  restore FILE              put a backup back
T
}

fail() { echo "$*" >&2; exit 1; }

running() { if [[ -e $home/current ]]; then basename "$(readlink -f "$home/current")"; fi; }

compose() {
  local release
  release=$(readlink -f "$home/current")
  VERSION=$(basename "$release") docker compose --project-name agent-desk --env-file "$home/.env" \
    --file "$release/server/compose.yaml" "$@"
}

one_at_a_time() {
  exec 9>"$home/lock"
  flock --nonblock 9 || fail "Another update, backup or restore is running. Try again in a minute."
}

# Waits until every part answers. Asked from Caddy's container, which reaches each part the way a visitor does.
# The worker has no address: it must have run for ten seconds. A part that keeps crashing ends the wait at once.
answering() { # [SECONDS]
  local until=$((SECONDS + ${1:-120})) part id left state crashed restarts since
  while :; do
    left="" crashed=""
    for part in sign-in:8080/.well-known/jwks.json api:8000/readyz guard:8000/readyz console:3000/healthz; do
      compose exec -T caddy wget -q -T 5 -O /dev/null "http://$part" </dev/null 2>/dev/null || left+=" ${part%%:*}"
    done
    for id in $(compose ps --all --quiet); do
      state=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}} {{.RestartCount}} {{.State.StartedAt}}' "$id")
      read -r part restarts since <<<"$state"
      ((restarts < 3)) || [[ $left != *" $part"* && $part != worker ]] || crashed+=" $part"
      [[ $part != worker || $(($(date +%s) - $(date --date "$since" +%s))) -ge 10 ]] || left+=" worker"
    done
    [[ -z $left ]] && return
    if [[ -n $crashed ]] || ((SECONDS >= until)); then
      echo "Not answering:$left"
      return 1
    fi
    sleep 1
  done
}

switch_to() { # VERSION; the caller decides what to do when it fails
  ln -sfn "releases/$1" "$home/current"
  compose up --detach --remove-orphans --quiet-pull && answering
}

starts() { # the plainest mistakes are found here, before anything that runs is touched
  compose run --rm --no-deps worker python -c "import app.api.app, app.guard.app, app.signin, app.worker"
}

migrate() { # before the new version starts, while the old one still runs: so a migration only ever adds
  compose run --rm --quiet-pull database-roles && compose run --rm migrate
}

update() { # VERSION; the new version arrives on standard input, from .github/workflows/server.yml
  local new=$1 old
  [[ $new =~ ^[0-9a-f]{40}$ ]] || fail "That is not a version."
  trap '' HUP PIPE # finish, also when the connection to GitHub breaks off
  old=$(running)
  if [[ $new == "$old" ]]; then
    cat >/dev/null
    { migrate && switch_to "$new"; } || fail "$new is here already, but does not answer." # the last update may have been cut off
    echo "$new runs already."
    return
  fi
  rm -rf "$home/incoming"
  mkdir -p "$home/incoming" "$home/releases"
  tar -xf - -C "$home/incoming" --no-same-owner
  docker load --quiet <"$home/incoming/images.tar.gz"
  rm "$home/incoming/images.tar.gz"
  chmod -R a+rX "$home/incoming" # Caddy and the queue read their settings from it, and are other users
  rm -rf "$home/releases/$new"
  mv "$home/incoming" "$home/releases/$new"
  if [[ -n $old ]]; then backup before-update; fi

  ln -sfn "releases/$new" "$home/current"
  if starts && migrate && switch_to "$new"; then
    if [[ -n $old ]]; then ln -sfn "releases/$old" "$home/previous"; fi
    tidy
    echo "Live: $new"
    return
  fi
  echo "--- the last lines of the log"
  compose logs --tail 25 --no-color api guard worker console sign-in || true
  [[ -n $old ]] || fail "The first version did not start. The reason is in the lines above."
  switch_to "$old" || fail "The new version did not start, and the old one does not answer either. Look at: desk logs"
  rm -rf "$home/releases/$new"
  tidy
  fail "The new version did not start. The old one, $old, is running again."
}

back() {
  local old new
  [[ -e $home/previous ]] || fail "There is no earlier version here."
  old=$(running)
  new=$(basename "$(readlink -f "$home/previous")")
  if switch_to "$new"; then # the database stays as it is; migrations only add, so the older version can use it
    ln -sfn "releases/$old" "$home/previous"
    echo "Back to $new. The next merge to main puts the newest version here again."
  else
    switch_to "$old" || true
    fail "$new does not answer, so $old stays."
  fi
}

tidy() { # keep this version and the one before
  local keep="" link dir version
  for link in current previous; do
    [[ -e $home/$link ]] && keep+=" $(basename "$(readlink -f "$home/$link")")"
  done
  for dir in "$home"/releases/*/; do
    version=$(basename "$dir")
    [[ " $keep " == *" $version "* ]] || rm -rf "$home/releases/$version"
  done
  docker image ls --format '{{.Repository}}:{{.Tag}}' | { grep '^agent-desk-' || true; } | while read -r image; do
    [[ " $keep " == *" ${image##*:} "* ]] || docker image rm "$image" >/dev/null || true
  done
  docker image prune --force >/dev/null # layers that no version uses any more
}

backup() { # [REASON]
  local reason=${1:-daily} new file
  mkdir -p "$home/backups"
  new=$(mktemp -d "$home/backups/.new.XXXXXX")
  compose exec -T postgres pg_dump --username postgres --format custom app </dev/null >"$new/database.dump"
  compose exec -T postgres pg_restore --list <"$new/database.dump" >/dev/null # is it readable?
  compose exec -T sign-in tar -C /state -cf - . </dev/null >"$new/people.tar"
  file=$home/backups/$(date -u +%Y-%m-%d-%H%M%S)-$reason.tar
  tar -C "$new" -cf "$file" database.dump people.tar
  rm -rf "$new"
  for kind in daily before; do # the newest seven of each
    find "$home/backups" -name "*-$kind*.tar" | sort --reverse | tail -n +8 | xargs --no-run-if-empty rm --
  done
  echo "Saved: $file ($(du -h "$file" | cut -f1))"
}

restore() { # FILE
  local file=$1 answer dir
  [[ -f $file ]] || fail "There is no file $file. The backups are in $home/backups"
  read -rp "This replaces everything on this site with the state in $(basename "$file"). Type yes to go on: " answer
  [[ $answer == yes ]] || fail "Nothing was changed."
  backup before-restore
  dir=$(mktemp -d "$home/backups/.restore.XXXXXX")
  tar -xf "$file" -C "$dir" database.dump people.tar
  compose stop caddy console api guard worker sign-in
  compose run --rm database-roles # on a new server the roles are not there yet
  compose exec -T postgres dropdb --username postgres --if-exists --force app </dev/null
  compose exec -T postgres createdb --username postgres app </dev/null
  compose exec -T postgres pg_restore --username postgres --dbname app --exit-on-error <"$dir/database.dump"
  compose run --rm --no-deps -T sign-in tar -C /state -xf - <"$dir/people.tar"
  rm -rf "$dir"
  migrate || [[ $? == 3 ]] # 3: the backup is from a newer version than the one that runs; an older one can use it
  switch_to "$(running)"
  echo "Restored."
}

key() { # NAME
  local name=$1 value
  if [[ ! $name =~ ^[A-Z]+_API_KEY$ ]] || ! grep -q "^$name=" "$home/.env"; then
    fail "The names are: $(grep -oE '^[A-Z]+_API_KEY' "$home/.env" | xargs)"
  fi
  read -rsp "Paste the key and press Enter (nothing shows while you paste): " value
  echo
  value=${value//[$' \t\r\n']/}
  [[ $value =~ ^[A-Za-z0-9._-]*$ ]] || fail "A key has only letters, digits and . _ - in it. Nothing was changed."
  { grep -vE "^$name=" "$home/.env"; echo "$name=$value"; } >"$home/.env.new" # through a file, so that no program list shows it
  mv "$home/.env.new" "$home/.env"
  if [[ -n $(running) ]]; then compose up --detach; fi
  echo "Saved."
}

status() {
  local site
  site=$(sed -n 's/^SITE=//p' "$home/.env")
  echo "https://$site runs version $(running)"
  if answering 5; then echo "Every part answers."; fi
  if curl --silent --fail --max-time 10 --output /dev/null "https://$site/healthz"; then
    echo "It can be reached over HTTPS."
  else
    echo "It cannot be reached at https://$site from here. Is the address right, and are ports 80 and 443 open?"
  fi
  free --mega | awk '/Mem/ {m=$2; a=$7} /Swap/ {s=$3} END {print "Memory: " a " of " m " MB free, " s " MB moved to disk"}'
  df --output=avail --block-size=G "$home" | awk 'NR==2 {print "Disk: " $1 " free"}'
  # shellcheck disable=SC2012 # the names are ours
  echo "Newest backup: $(ls "$home/backups" 2>/dev/null | tail -1)"
}

remote() { # all that the key on GitHub can ask for; setup.sh ties that key to this command
  local what which
  read -r what which _ <<<"${SSH_ORIGINAL_COMMAND:-}"
  case $what in
    about) echo "$(uname -m) $(sed -n 's/^SITE=//p' "$home/.env")" ;;
    update) one_at_a_time; update "$which" ;;
    back) one_at_a_time; back ;;
    *) fail "This key can only update the site." ;;
  esac
}

command=${1:-help}
shift || true
[[ -n $(running) || $command =~ ^(help|remote|key)$ ]] ||
  fail "Nothing is installed yet. On GitHub: Actions, server, Run workflow."
case $command in
  status) status ;;
  check) compose exec -T worker python -m app.cli check-ai ;;
  key) key "${1:-?}" ;;
  person) compose exec -T sign-in python -m app.signin add "${1:?a name}" ;;
  remove-person) compose exec -T sign-in python -m app.signin remove "${1:?a name}" ;;
  people) compose exec -T sign-in python -m app.signin people ;;
  workspace) compose run --rm migrate python -m app.cli create-workspace "${1:?the company}" "${2:?your name}" --examples ;;
  logs) compose logs --follow --tail 100 "$@" ;;
  start) switch_to "$(running)" && echo "Everything is up." ;;
  stop) compose stop ;;
  back) one_at_a_time; back ;;
  backup) one_at_a_time; backup ;;
  restore) one_at_a_time; restore "${1:?the file}" ;;
  remote) remote ;;
  *) usage ;;
esac
