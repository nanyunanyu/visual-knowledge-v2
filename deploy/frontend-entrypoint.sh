#!/bin/sh
set -eu

CONF_OUT="/etc/nginx/conf.d/default.conf"

if [ -n "${AUTH_PASSWORD:-}" ]; then
    API_AUTH='auth_request /api/v1/auth/verify;'
else
    API_AUTH=''
fi

sed -e "s|__API_AUTH__|$API_AUTH|g" \
    /etc/nginx/templates/default.conf.template > "$CONF_OUT"
