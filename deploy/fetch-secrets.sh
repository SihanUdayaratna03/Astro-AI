#!/usr/bin/env bash
# Reads the four secrets from AWS Parameter Store into .env, readable by root only.
# The server's IAM role gives access, so no AWS key is stored here.
set -euo pipefail
cd "$(dirname "$0")/.."

region="${AWS_REGION:-ap-southeast-2}"
names=(GEMINI_API_KEY JWT_SECRET_KEY MYSQL_PASSWORD ORIGIN_SECRET)

umask 077
tmp="$(mktemp .env.XXXXXX)"
trap 'rm -f "$tmp"' EXIT

for name in "${names[@]}"; do
  value="$(aws ssm get-parameter --region "$region" --with-decryption \
    --name "/astro-ai/$name" --query Parameter.Value --output text)"
  value="$(printf '%s' "$value" | tr -d '[:space:]')"
  [ -n "$value" ] || { echo "/astro-ai/$name is empty" >&2; exit 1; }
  printf "%s='%s'\n" "$name" "$value" >> "$tmp"
done

# Keep the choices made by hand, such as ALLOW_REGISTRATION=false.
[ -f .env ] && grep -E '^(ALLOW_REGISTRATION|UNLIMITED_USERS|(SITE_)?DAILY_[A-Z_]+)=' .env >> "$tmp" || true

mv "$tmp" .env
echo "Saved ${#names[@]} secrets to .env"
