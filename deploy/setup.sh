#!/usr/bin/env bash
# First-time setup of an Ubuntu server. Safe to run again.
#   sudo bash /opt/astro-ai/deploy/setup.sh
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Run this with sudo" >&2; exit 1; }
cd "$(dirname "$0")/.."

echo "== 1/4 Swap (4 GB, so 2 GB of memory is enough) =="
if ! swapon --show | grep -q /swapfile; then
  [ -f /swapfile ] || { fallocate -l 4G /swapfile; chmod 600 /swapfile; mkswap /swapfile; }
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "== 2/4 Docker and the AWS tool =="
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q docker.io docker-buildx docker-compose-v2 unattended-upgrades
systemctl enable --now docker
command -v aws >/dev/null || [ -x /snap/bin/aws ] || snap install aws-cli --classic
export PATH="$PATH:/snap/bin"

echo "== 3/4 Secrets =="
bash deploy/fetch-secrets.sh

echo "== 4/4 Build and start (10 to 20 minutes the first time) =="
docker compose up -d --build
docker image prune -f >/dev/null
docker compose ps
