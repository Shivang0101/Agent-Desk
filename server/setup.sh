#!/usr/bin/env bash
# Prepares a new Ubuntu server, once: Docker, room for memory peaks, made-up passwords, a nightly backup and a
# key for GitHub. Running it again changes no password. docs/server.md says how to get here.
#
#   sudo bash server/setup.sh
set -euo pipefail
home=/opt/agent-desk
from=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
user=${SUDO_USER:-}

[[ $EUID == 0 && -n $user && $user != root ]] || { echo "Run it as your normal user, with sudo in front."; exit 1; }
command -v apt-get >/dev/null || { echo "This script is for Ubuntu."; exit 1; }

echo "1/5 Docker"
export DEBIAN_FRONTEND=noninteractive
if ! docker compose version >/dev/null 2>&1; then
  apt-get update -qq
  apt-get install -qq --yes docker.io docker-compose-v2 cron curl >/dev/null
fi
systemctl enable --now docker cron >/dev/null 2>&1
usermod --append --groups docker "$user"

echo "2/5 Room for memory peaks"
if [[ -z $(swapon --noheadings) ]]; then
  fallocate --length 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
fi

echo "3/5 Settings and passwords"
install --directory --owner "$user" --group "$user" --mode 700 "$home" "$home/first" "$home/first/server"
install --owner "$user" --group "$user" --mode 600 "$from"/* "$home/first/server/"
env=$home/.env
if [[ ! -f $env ]]; then
  echo "    The address of your site, without https://, for example my-desk.centralindia.cloudapp.azure.com"
  while :; do
    read -rp "    Address: " site
    site=${site#https://} site=${site%%/*} site=${site,,}
    [[ $site =~ ^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$ ]] && break
    echo "    That does not look like an address."
  done
  getent hosts "$site" >/dev/null || echo "    Note: $site does not lead anywhere yet. The site needs that before it can open."
  secret() { openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n'; }
  umask 077
  cat >"$env" <<T
# Made by setup.sh. Keep a copy of this file somewhere safe: without MASTER_KEY, saved keys of apps are lost.
SITE=$site
MASTER_KEY=$(secret)=
INTERNAL_TOKEN=$(secret)
POSTGRES_PASSWORD=$(secret)
APP_OWNER_PASSWORD=$(secret)
APP_API_PASSWORD=$(secret)
APP_WORKER_PASSWORD=$(secret)
APP_GUARD_PASSWORD=$(secret)
# Gmail, Drive and Calendar (docs/google.md): desk key GOOGLE_CLIENT_ID, desk key GOOGLE_CLIENT_SECRET
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
# AI keys: enter them with "desk key NAME"
ANTHROPIC_API_KEY=
OPENAI_API_KEY=
GEMINI_API_KEY=
XAI_API_KEY=
GROQ_API_KEY=
NVIDIA_API_KEY=
OPENROUTER_API_KEY=
MODEL_MAIN=
# What visitors play with. Groq's terms allow visitors on a free key; Google's do not for Europe, and NVIDIA's do not at all.
ROBBERY_MODEL=groq:openai/gpt-oss-120b
ROBBERY_SPARE_MODELS=groq:openai/gpt-oss-20b
ROBBERY_GAME=true
APP_NAME=Agent Desk
# Shown to visitors as "Read the code". Empty: the repository that this came from
REPO_URL=
T
  chown "$user:$user" "$env"
fi

echo "4/5 The desk command and the nightly backup"
cat >/usr/local/bin/desk <<'T'
#!/bin/sh
d=/opt/agent-desk
[ -e $d/current/server/desk.sh ] && exec bash $d/current/server/desk.sh "$@"
exec bash $d/first/server/desk.sh "$@"
T
chmod 755 /usr/local/bin/desk
echo "17 21 * * * $user /usr/local/bin/desk backup >/dev/null" >/etc/cron.d/agent-desk # 21:17 UTC, 2:47 in India

echo "5/5 A key for GitHub"
ssh_dir=$(getent passwd "$user" | cut -d: -f6)/.ssh
if grep -qs 'agent-desk-github$' "$ssh_dir/authorized_keys"; then
  echo "    There is one already. For a new one, delete the line that ends in agent-desk-github from $ssh_dir/authorized_keys"
  echo "    and run this again."
  exit 0
fi
site=$(sed -n 's/^SITE=//p' "$env")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
ssh-keygen -q -t ed25519 -N '' -C agent-desk-github -f "$tmp/key"
install --directory --owner "$user" --group "$user" --mode 700 "$ssh_dir"
# "restrict": no terminal and no tunnels. This key can run one command, which accepts a new version of the site.
echo "restrict,command=\"/usr/local/bin/desk remote\" $(cat "$tmp/key.pub")" >>"$ssh_dir/authorized_keys"
chown "$user:$user" "$ssh_dir/authorized_keys"
chmod 600 "$ssh_dir/authorized_keys"
{
  echo "$user@$site"
  echo "$site $(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)" # so that GitHub can tell this server from an impostor
  cat "$tmp/key"
} >"$tmp/all"
cat <<T

Ready. The long line below lets GitHub put new versions on this server. Copy it whole:

$(base64 --wrap 0 "$tmp/all")

On GitHub, open the repository, then Settings, Secrets and variables, Actions, New repository secret.
Name: SERVER      Secret: the long line
It is shown only now, and is as good as a password. Paste it nowhere else.
T
