#!/usr/bin/env bash
# Checks that this host can run the stack. Changes nothing. Exit code 1 if a hard requirement is missing.
set -u
fail=0; warn=0
ok()   { printf '  [ ok ] %s\n' "$*"; }
bad()  { printf '  [FAIL] %s\n' "$*"; fail=1; }
note() { printf '  [warn] %s\n' "$*"; warn=1; }

echo "Host"
if [ -r /etc/os-release ]; then . /etc/os-release; ok "OS: ${PRETTY_NAME:-unknown} (family: ${ID_LIKE:-$ID})"; else note "cannot read /etc/os-release"; fi
case "$(uname -m)" in x86_64|aarch64) ok "architecture $(uname -m)";; *) note "untested architecture $(uname -m)";; esac

echo "Docker"
if ! command -v docker >/dev/null 2>&1; then
  bad "docker is not installed. Install Docker Engine for your distribution: https://docs.docker.com/engine/install/"
else
  v=$(docker version --format '{{.Server.Version}}' 2>/dev/null) || v=""
  if [ -z "$v" ]; then bad "cannot talk to the Docker daemon (not running, or this user is not in the 'docker' group)"
  else
    major=${v%%.*}; [ "$major" -ge 24 ] 2>/dev/null && ok "Docker Engine $v" || note "Docker Engine $v is older than 24"
  fi
  cv=$(docker compose version --short 2>/dev/null) || cv=""
  if [ -z "$cv" ]; then bad "the 'docker compose' v2 plugin is missing"
  else
    IFS=. read -r a b _ <<<"${cv#v}"
    if [ "$a" -gt 2 ] || { [ "$a" -eq 2 ] && [ "$b" -ge 24 ]; }; then ok "Docker Compose $cv"
    else bad "Docker Compose $cv is too old; 2.24 or newer is needed (the production override uses !override)"; fi
  fi
fi

echo "Resources"
free_kb=$(df -Pk . | awk 'NR==2{print $4}'); [ "${free_kb:-0}" -ge 5242880 ] && ok "free disk here: $((free_kb/1024)) MiB" || bad "less than 5 GiB free on this filesystem"
if [ -r /proc/meminfo ]; then mem=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo); [ "$mem" -ge 3500 ] && ok "memory: ${mem} MiB" || note "memory ${mem} MiB; 4 GiB or more recommended"; fi

echo "Network"
for p in "${HTTP_PORT:-8080}" 443; do
  if (command -v ss >/dev/null 2>&1) && ss -ltn "( sport = :$p )" 2>/dev/null | grep -q LISTEN; then note "port $p is already in use on this host"; else ok "port $p is free"; fi
done

echo "Time"
if command -v timedatectl >/dev/null 2>&1; then
  [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" = "yes" ] && ok "clock is NTP-synchronised" || note "clock is not reported as NTP-synchronised (TLS validation and token expiry depend on it)"
else note "timedatectl not available; make sure the clock is synchronised"; fi

echo "Files"
[ -f .env ] && ok ".env exists" || note ".env missing: run deploy/init-env.sh"
[ -f certs/ad-ca.pem ] && ok "certs/ad-ca.pem present" || note "certs/ad-ca.pem missing (needed for LDAPS with certificate verification)"
if [ -f .env ]; then
  m=$(stat -c '%a' .env 2>/dev/null); [ "$m" = "600" ] && ok ".env permissions 600" || note ".env permissions are $m; run: chmod 600 .env"
fi

echo
if [ "$fail" -eq 1 ]; then echo "Preflight FAILED."; exit 1; fi
[ "$warn" -eq 1 ] && echo "Preflight passed with warnings." || echo "Preflight passed."
