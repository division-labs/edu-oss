#!/bin/sh
set -eu

EDUOSS_BASE_URL="${EDUOSS_BASE_URL:-https://${EDUOSS_DOMAIN:-localhost}}"
DEX_ISSUER="${DEX_ISSUER_URL:-${OIDC_ISSUER_URL:-${EDUOSS_BASE_URL}/dex}}"
OIDC_CLIENT_ID="${OIDC_CLIENT_ID:-eduoss-portal}"

mkdir -p /var/dex /tmp/dex

sed \
  -e "s|__DEX_ISSUER__|${DEX_ISSUER}|g" \
  -e "s|__EDUOSS_BASE_URL__|${EDUOSS_BASE_URL}|g" \
  -e "s|__OIDC_CLIENT_ID__|${OIDC_CLIENT_ID}|g" \
  /etc/dex/config.yaml.tmpl > /tmp/dex/config.yaml

exec dex serve /tmp/dex/config.yaml
