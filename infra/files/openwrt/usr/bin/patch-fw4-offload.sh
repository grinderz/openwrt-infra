#!/bin/sh
# Delay offload until 30 original-direction packets for accounting and QoS.
# A sysupgrade restores the stock template. Keep this script in the deploy
# map with @boot@keep so it runs again after upgrades.
set -eu

FW_TPL=/usr/share/firewall4/templates/ruleset.uc
TTL_RULES=/etc/nftables.d/11-fixttl-rtr3.nft
MATCH='meta l4proto { tcp, udp }'
THRESHOLD='ct original packets ge 30 flow offload @ft;'
STOCK="$MATCH flow offload @ft;"
DEFAULT="$MATCH $THRESHOLD"
LTE="$MATCH iifname != \"wwan0\" oifname != \"wwan0\" $THRESHOLD"

log() {
    logger -t fw4-patch "$*"
    echo "$*" >&2
}

[ -f "$FW_TPL" ] || { log "ERROR: $FW_TPL not found (firewall4 not installed?)"; exit 1; }

# A flowtable hit skips both TTL hooks. Either direction can add the flow,
# so exclude both directions on the router that deploys these rules.
desired=$DEFAULT
if [ -f "$TTL_RULES" ]; then
    desired=$LTE
fi

offload_rule() {
    sed -n '/flow offload @ft;/ {
        s/^[[:space:]]*//
        s/[[:space:]]*$//
        p
    }' "$FW_TPL"
}

# Only replace one known rule. The running image may already have the delay.
current=$(offload_rule)
case "$current" in
    "$desired") exit 0 ;;
    "$STOCK"|"$DEFAULT"|"$LTE") ;;
    *) log "ERROR: missing, ambiguous or unknown offload rule in $FW_TPL"; exit 1 ;;
esac

sed -i".fw4-$$" "s/$current/$desired/" "$FW_TPL"
if [ "$(offload_rule)" != "$desired" ] || ! fw4 check || ! fw4 reload; then
    mv -f "$FW_TPL.fw4-$$" "$FW_TPL"
    log "ERROR: offload patch failed, restored $FW_TPL"
    exit 1
fi
rm -f "$FW_TPL.fw4-$$"
log "flow offload patch applied"
