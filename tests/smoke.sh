#!/bin/sh
# Smoke test of the dry-run paths: everything that needs neither ssh nor a
# device. Configs are generated in a temp dir; the scripts must plan the
# right actions, refuse broken input and leave the filesystem alone.
#
# Usage: tests/smoke.sh    (from any cwd; make test)
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

fail() {
    echo "FAIL: $*" >&2
    exit 1
}

# $1 = file, $2 = expected count, $3 = grep pattern
expect_count() {
    n=$(grep -c -- "$3" "$1" || :)
    [ "$n" = "$2" ] || fail "expected $2 lines matching '$3', got $n:
$(cat "$1")"
}

# Each dry run puts the current time in archive names. Use one timestamp
# so the full plans can be compared even across a second boundary.
mkdir -p "$TMP/bin"
cat > "$TMP/bin/date" <<'STUB'
#!/bin/sh
[ "$*" = '+%Y%m%d-%H%M%S' ] || exit 1
echo 20260101-000000
STUB
chmod +x "$TMP/bin/date"
export PATH="$TMP/bin:$PATH"

echo "== backup-openwrt.sh -n"
mkdir -p "$TMP/bk/router-a"
for t in 20250101-000000 20250201-000000 20250301-000000; do
    : > "$TMP/bk/router-a/router-a-sysupgrade-$t.tar.gz"
done
printf 'HOSTS="router-a root@router-b"\nBACKUP_DIR="%s"\nTYPES="sysupgrade packages"\nKEEP=2\n' "$TMP/bk" > "$TMP/backup.conf"
"$ROOT/backup-openwrt.sh" -n -c "$TMP/backup.conf" > "$TMP/backup.out" || fail "backup-openwrt.sh -n exited $?"
expect_count "$TMP/backup.out" 4 '^would back up: '
expect_count "$TMP/backup.out" 2 '^would back up: root@router-b .* -> .*/bk/router-b/router-b-'
# KEEP=2 with three old archives plus the planned one: the two oldest go
expect_count "$TMP/backup.out" 2 '^would prune: '
expect_count "$TMP/backup.out" 1 '^would prune: .*/router-a-sysupgrade-20250101-000000.tar.gz$'
expect_count "$TMP/backup.out" 1 '^would prune: .*/router-a-sysupgrade-20250201-000000.tar.gz$'
[ -e "$TMP/bk/router-a/router-a-sysupgrade-20250101-000000.tar.gz" ] || fail "dry run pruned a file"
[ ! -e "$TMP/bk/router-b" ] || fail "dry run created a host directory"
"$ROOT/backup-openwrt.sh" -n -t bogus -c "$TMP/backup.conf" >/dev/null 2>&1 && fail "backup-openwrt.sh -n accepted an unknown type"

echo "== default client paths"
export HOME="$TMP/home"
unset XDG_CONFIG_HOME
mkdir -p "$HOME/.config/openwrt-infra/scripts"
cp "$TMP/backup.conf" "$HOME/.config/openwrt-infra/scripts/backup-openwrt.conf"
"$ROOT/backup-openwrt.sh" -n > "$TMP/home.out"
cmp "$TMP/backup.out" "$TMP/home.out" || fail "default backup configuration"

export XDG_CONFIG_HOME="$TMP/custom"
mkdir -p "$XDG_CONFIG_HOME/openwrt-infra/scripts"
cp "$TMP/backup.conf" "$XDG_CONFIG_HOME/openwrt-infra/scripts/backup-openwrt.conf"
"$ROOT/backup-openwrt.sh" -n > "$TMP/xdg.out"
cmp "$TMP/backup.out" "$TMP/xdg.out" || fail "XDG backup configuration"
# Read the helper directly. The OpenVPN script contacts the router even with -n.
vpn_config=$(sh -c '. "$1"; default_config update-openvpn-password' sh "$ROOT/lib.sh")
[ "$vpn_config" = "$XDG_CONFIG_HOME/openwrt-infra/scripts/update-openvpn-password.conf" ] \
    || fail "XDG OpenVPN configuration"

echo "== OpenVPN profile transport"
cat > "$TMP/bin/ssh" <<'STUB'
#!/bin/sh
cat > "$HOME/remote.sh"
STUB
chmod +x "$TMP/bin/ssh"
cat > "$TMP/vpn.conf" <<'CONF'
HOST=router
IFACE="vpn'1"
USERNAME='name$HOME'
DRYRUN=0
PASSWORD=profile
USERNAME_ARG=profile
CONF
HOME="$TMP" "$ROOT/update-openvpn-password.sh" -n -p dummy -u cli -c "$TMP/vpn.conf"
sh -n "$TMP/remote.sh"
# Read only the preamble of the synthetic payload, never the router commands.
sed '/^vlog()/,$d' "$TMP/remote.sh" > "$TMP/preamble"
[ "$(sh -ec '. "$1"; printf "%s/%s" "$HOST" "$IFACE"' sh "$TMP/preamble")" = "router/vpn'1" ] \
    || fail "OpenVPN interface was changed in transit"
[ "$(sh -ec '. "$1"; printf "%s/%s/%s" "$DRYRUN" "$PW_B64" "$USER_B64"' sh "$TMP/preamble")" = "1/ZHVtbXk=/Y2xp" ] \
    || fail "OpenVPN config overrode explicit preview or credentials"
rm "$TMP/remote.sh"
printf '%s\n' '#!/bin/sh' 'echo Zg==' 'exit 1' > "$TMP/bin/base64"
chmod +x "$TMP/bin/base64"
if HOME="$TMP" "$ROOT/update-openvpn-password.sh" -n -p dummy -c "$TMP/vpn.conf"; then
    fail "OpenVPN accepted partial encoder output"
fi
[ ! -e "$TMP/remote.sh" ] || fail "OpenVPN contacted SSH after encoder failure"

echo "== firewall offload and LTE TTL"
(
    cd "$TMP"
    sed -e 's|^FW_TPL=.*|FW_TPL=./ruleset.uc|' -e 's|^TTL_RULES=.*|TTL_RULES=./ttl.nft|' \
        "$ROOT/infra/files/openwrt/usr/bin/patch-fw4-offload.sh" > patch.sh
    printf '%s\n' '#!/bin/sh' 'exit 0' > bin/logger
    cat > bin/fw4 <<'STUB'
#!/bin/sh
echo "$1" >> calls
[ "$1" != "${FAIL_AT:-}" ]
STUB
    chmod +x bin/logger bin/fw4
    stock='meta l4proto { tcp, udp } flow offload @ft;'
    delay='meta l4proto { tcp, udp } ct original packets ge 30 flow offload @ft;'
    lte='meta l4proto { tcp, udp } iifname != "wwan0" oifname != "wwan0" ct original packets ge 30 flow offload @ft;'
    printf '  %s\n' "$stock" > ruleset.uc
    sh patch.sh
    grep -Fxq "  $delay" ruleset.uc || fail "unexpected change on router without TTL rules"
    touch ttl.nft
    for rule in "$delay" "$stock"; do
        printf '  %s\n' "$rule" > ruleset.uc
        : > calls
        sh patch.sh
        sh patch.sh
        grep -Fxq "  $lte" ruleset.uc || fail "missing bidirectional LTE exclusion"
        [ "$(cat calls)" = "$(printf 'check\nreload')" ] || fail "expected one checked reload"
    done
    for step in check reload; do
        printf '%s\n' "$delay" > ruleset.uc
        : > calls
        if FAIL_AT="$step" sh patch.sh 2>error; then fail "ignored fw4 $step failure"; fi
        grep -q 'restored' error || fail "missing rollback report"
        [ "$(cat ruleset.uc)" = "$delay" ] || fail "lost original template on $step failure"
        if [ "$step" = check ]; then expect_count calls 0 reload; fi
    done
    printf '%s\n%s\n' "$stock" "$delay" > ruleset.uc
    : > calls
    if sh patch.sh 2>error; then fail "accepted two offload rules"; fi
    grep -q 'ambiguous' error || fail "missing offload rule warning"
    [ ! -s calls ] || fail "reloaded ambiguous template"
)

echo "== usage errors"
"$ROOT/unpack-firmware.sh" -n >/dev/null 2>&1 && fail "unpack-firmware.sh -n ran without an image"
"$ROOT/list-user-packages.sh" >/dev/null 2>&1 && fail "list-user-packages.sh ran without -m"
"$ROOT/backup-openwrt.sh" -c "$TMP/does-not-exist.conf" >/dev/null 2>&1 && fail "backup-openwrt.sh ran with a missing config"

echo "OK"
