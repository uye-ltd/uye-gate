#!/usr/bin/env bash
# Logins, renewal, outage and logout for two sites against a real Keycloak with the realm files of
# infra-keycloak. Usage: run.sh <checkout of infra-keycloak>
# Own Compose project, ports, random secrets and a throwaway volume.
set -euo pipefail

GATE_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
keycloak_root="$(cd "${1:?usage: run.sh <checkout of infra-keycloak>}" && pwd)"
export GATE_ROOT
export TEST_KEYCLOAK_PORT="${TEST_KEYCLOAK_PORT:-18116}" TEST_MAILPIT_PORT="${TEST_MAILPIT_PORT:-18125}"
export GATE_PORT="${TEST_GATE_PORT:-18117}" GATE_SECOND_PORT="${TEST_GATE_SECOND_PORT:-18118}"

# Provides the secrets, $tmp, step, fail, secret, and the cleanup on exit.
# shellcheck source=/dev/null
. "$keycloak_root/tests/lib.sh"
project="uye-gate-e2e-$$"
files=(-f "$keycloak_root/docker/docker-compose.yml" -f "$GATE_ROOT/tests/e2e/compose.yml")
compose() { docker compose --env-file /dev/null -p "$project" "${files[@]}" "$@"; }
check() { PYTHONPATH="$keycloak_root/tests" python3 "$GATE_ROOT/tests/e2e/check.py" "$@"; }
sql() { compose exec -T postgres psql -qAt -v ON_ERROR_STOP=1 -U keycloak_owner "$@"; }

GATE_ENCRYPTION_KEY="$(secret)"
GATE_APP_PASSWORD="$(secret)"
GATE_OWNER_PASSWORD="$(secret)"
export GATE_ENCRYPTION_KEY GATE_APP_PASSWORD GATE_OWNER_PASSWORD E2E_STATE="$tmp"

step 'build'
docker build -q --target production -t uye-gate:e2e "$GATE_ROOT" >/dev/null &
compose --profile job build -q keycloak config
wait $!

step 'start'
compose up -d --wait keycloak mailpit >/dev/null 2>&1
compose run --rm -T config bootstrap > "$tmp/job.log" 2>&1
# The same two roles as a tenant of infra-postgres: the app role has no DDL.
sql -d postgres <<SQL
CREATE ROLE uye_gate_owner LOGIN PASSWORD '$GATE_OWNER_PASSWORD';
CREATE ROLE uye_gate_app LOGIN PASSWORD '$GATE_APP_PASSWORD';
CREATE DATABASE uye_gate OWNER uye_gate_owner;
SQL
sql -d uye_gate <<SQL
ALTER SCHEMA public OWNER TO uye_gate_owner;
GRANT USAGE ON SCHEMA public TO uye_gate_app;
ALTER DEFAULT PRIVILEGES FOR ROLE uye_gate_owner GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO uye_gate_app;
SQL
compose up -d --wait uye-gate lexikon-api >/dev/null 2>&1
compose up -d --wait uye-gate-second >/dev/null 2>&1

step 'login, while Lexikon is the only site'
check login
step 'registration page'
check register
step 'uploads and streaming'
check streaming
step 'token renewal'
check refresh

step 'expired session'
sql -d uye_gate -c 'UPDATE sessions SET expires_at = now()' >/dev/null
code="$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' -H 'Host: lexikon.uye.rocks' \
  -H "Cookie: __Host-uye-session=$(python3 -c "import json; print(json.load(open('$tmp/cookies.json'))['__Host-uye-session'])")" \
  "http://127.0.0.1:$GATE_PORT/api/whoami")"
[ "$code" = 401 ] || fail "expired session: expected 401, got $code"
echo '  ok: an expired session is anonymous'
check refresh

step 'a second site'
# New containers follow, so keep the logs of these.
compose logs --no-color uye-gate uye-gate-second > "$tmp/gate.log"
files+=(-f "$GATE_ROOT/tests/e2e/uyepress.yml")
compose up -d --wait uye-gate uyepress-server >/dev/null 2>&1
compose up -d --wait uye-gate-second >/dev/null 2>&1
check second-site
step 'a login below the level of the site'
check level

step 'Keycloak down'
compose stop keycloak >/dev/null 2>&1
check outage-begins
compose up -d --wait keycloak >/dev/null 2>&1
check outage-ends

step 'logouts'
check logouts

step 'secrets'
compose logs --no-color uye-gate uye-gate-second >> "$tmp/gate.log"
sql -d uye_gate -c 'SELECT * FROM sessions' > "$tmp/sessions.txt"
[ "$(grep -c '"event": "http_request"' "$tmp/gate.log")" -gt 500 ] || fail 'the gate log is incomplete'
[ -s "$tmp/sessions.txt" ] || fail 'no session is stored'
[ "$(cut -d' ' -f1 "$tmp/secrets" | sort -u | wc -l)" -eq 3 ] || fail 'the list of secrets is incomplete'
cut -d' ' -f2 "$tmp/secrets" | sort -u > "$tmp/values"
printf '%s\n' "$LEXIKON_CLIENT_SECRET" "$UYEPRESS_CLIENT_SECRET" "$GATE_ENCRYPTION_KEY" "$GATE_APP_PASSWORD" "$GATE_OWNER_PASSWORD" >> "$tmp/values"
if grep -qFf "$tmp/values" "$tmp/gate.log"; then fail 'a secret is in the gate log'; fi
if grep -qFf "$tmp/values" "$tmp/sessions.txt"; then fail 'a secret is in the database'; fi
if grep -qE 'code=|state=|unhandled_error|Traceback' "$tmp/gate.log"; then fail 'a query string or an error is in the gate log'; fi
echo '  ok: no code, token, cookie or key in the logs of the gate or in its database'

echo
echo 'end-to-end checks passed'
