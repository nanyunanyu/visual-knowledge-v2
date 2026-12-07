#!/bin/sh
set -eu

CONF_OUT="/etc/nginx/conf.d/default.conf"
HTPASSWD_FILE="/etc/nginx/.htpasswd"

if [ -n "${AUTH_BASIC_USERS:-}" ]; then
    : > "$HTPASSWD_FILE"
    OLD_IFS="$IFS"
    IFS=',
'
    for pair in $AUTH_BASIC_USERS; do
        pair_trimmed=$(printf '%s' "$pair" | xargs)
        [ -z "$pair_trimmed" ] && continue
        user=${pair_trimmed%%:*}
        pass=${pair_trimmed#*:}
        if [ -n "$user" ] && [ "$user" != "$pair_trimmed" ]; then
            htpasswd -bB "$HTPASSWD_FILE" "$user" "$pass" >/dev/null 2>&1
        fi
    done
    IFS="$OLD_IFS"
    AUTH_BLOCK='auth_basic "Visual Knowledge V2";
    auth_basic_user_file /etc/nginx/.htpasswd;'
    USER_HEADER='proxy_set_header X-Forwarded-User $remote_user;'
else
    rm -f "$HTPASSWD_FILE"
    AUTH_BLOCK=''
    USER_HEADER='proxy_set_header X-Forwarded-User "";'
fi

sed -e "s|__AUTH_BLOCK__|$AUTH_BLOCK|g" \
    -e "s|__USER_HEADER__|$USER_HEADER|g" \
    /etc/nginx/templates/default.conf.template > "$CONF_OUT"
