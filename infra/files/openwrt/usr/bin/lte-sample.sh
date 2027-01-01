#!/bin/sh
# Read-only DW5821e telemetry. Cron runs "pair", the outage hook runs "ceer".
set -u
umask 077
dir=/tmp/run/lte-monitor
if [ "${1:-}" = pair ]; then
    (sleep 30; "$0") &
    "$0"
    wait
    exit
fi

mkdir -p "$dir" || exit 1
exec 9>"$dir/sample.lock"
if ! flock -n 9; then
    # A scheduled sample can start in the same second as a disconnection.
    [ "${1:-}" = ceer ] || exit 0
    sleep 1
    flock -n 9 || exit 0
fi
cd "$dir" || exit 1

# USB port numbers change during a reset. Only query the known AT port
# in the final QMI configuration. ttyUSB0 belongs to smsd.
usb=/sys/class/net/wwan0/device/..
tty=/sys/class/tty/ttyUSB1/device/..
is_dw5821e() {
    [ -d "$usb" ] && [ "$(cat "$usb/idVendor")" = 413c ] &&
        [ "$(cat "$usb/idProduct")" = 81d7 ] && [ "$(cat "$usb/bConfigurationValue")" = 1 ]
}

read_at() {
    [ -c /dev/ttyUSB1 ] && [ "$(readlink -f "$tty/..")" = "$(readlink -f "$usb")" ] &&
        [ "$(cat "$tty/bInterfaceNumber")" = 03 ] || return 1
    # Bound the serial read even when the modem stops answering.
    LTE_QUERY="$1" lua -e '
        local u = require("posix.unistd")
        local query = os.getenv("LTE_QUERY")
        u.alarm(query == "AT+CEER" and 3 or 5)
        u.execp("sms_tool", {"-d", "/dev/ttyUSB1", "at", query})
    ' 2>/dev/null | tr -d '\r'
}

if [ "${1:-}" = ceer ]; then
    is_dw5821e || exit 0
    read_at 'AT+CEER' | sed -n '/^+CEER:/{p;q;}'
    exit
fi

read_field() {
    jsonfilter -e "@.$1" 2>/dev/null
}

at=$(date '+%Y-%m-%dT%H:%M:%S%z')
inet=$(read_field inet < /tmp/run/internet-detector/internet-detector.internet.status)
up=$(ifstatus modem 2>/dev/null | read_field up)
ipv4=$(ifstatus modem_4 2>/dev/null | read_field up)
traffic=$(awk '$1 == "wwan0:" {
    printf "rx=%s tx=%s rx_err=%s tx_err=%s rx_drop=%s tx_drop=%s", $2,$10,$4,$12,$5,$13
}' /proc/net/dev)

pa='' tsens='' data='' registration='' signal=''
if [ "$up" = true ] && is_dw5821e; then
    temp=$(read_at 'AT^TEMP?')
    pa=$(echo "$temp" | sed -n 's/^PA: *\(-*[0-9][0-9]*\)C.*$/\1/p')
    tsens=$(echo "$temp" | sed -n 's/^TSENS: *\(-*[0-9][0-9]*\)C.*$/\1/p')
    if [ -d /sys/class/net/wwan0/device/usbmisc/cdc-wdm0 ]; then
        qmi_read() {
            uqmi -d /dev/cdc-wdm0 -t 1500 "$1" 2>/dev/null
        }
        data=$(qmi_read --get-data-status | sed -n 's/^"\([a-z_-]*\)"$/\1/p')
        registration=$(qmi_read --get-serving-system | read_field registration)
        signal=$(qmi_read --get-signal-info | jsonfilter -e 'rat=@.type' -e 'rssi=@.rssi' \
            -e 'rsrp=@.rsrp' -e 'rsrq=@.rsrq' -e 'snr=@.snr' 2>/dev/null |
            tr '\n' ' ' | sed "s/export //g; s/[;']//g; s/ *$//")
    fi
fi

# Keep a single atomic snapshot and two bounded logs in RAM.
printf '%s inet=%s modem=%s ipv4=%s pa=%s tsens=%s qmi=%s reg=%s %s %s\n' \
    "$at" "${inet:--}" "${up:--}" "${ipv4:--}" "${pa:--}" "${tsens:--}" \
    "${data:--}" "${registration:--}" "${signal:-rat=-}" "${traffic:-wwan0=-}" > latest.new &&
    mv latest.new latest || exit 1
if [ -f samples.log ] && [ "$(wc -c < samples.log)" -ge 524288 ]; then
    mv -f samples.log samples.log.1 || exit 1
fi
cat latest >> samples.log
