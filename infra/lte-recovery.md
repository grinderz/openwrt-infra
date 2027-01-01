# LTE recovery on the Almond 3S

The DW5821e uses QMI on `wwan0`, with logical interfaces `modem` and
`modem_4`. Two independent timers on the `internet` instance start when
both TCP/53 probes fail (77.88.8.8 and 195.208.4.1). After about 15 seconds
the network module cycles only `modem`. After about 180 seconds of the same
outage the user scripts module invokes the existing GPIO reset once. A
successful check rearms both timers. Detection and probe time add latency.
Neither action is retried during a continuous outage. In this detector
version an attempt limit of zero means unlimited retries.

## Files and settings

Add these entries to the router's existing deploy list. Keep the existing
modem reset, initialization and USB hotplug files.

```text
usr/bin/lte-sample.sh@keep usr/lib/lua/internet-detector/modules/mod_lte_trace.lua@keep
```

The sampler uses the existing cron daemon and tools. Add this one line to
root's crontab, preserving other jobs.

```cron
* * * * * /usr/bin/lte-sample.sh pair >/dev/null 2>&1
```

These are the relevant options in the existing `internet` instance. Keep
the other settings, including the Telegram configuration. In particular,
keep the target as a **list**. An empty list or a scalar can make the
network module restart the entire network.

```uci
list mod_network_restart_ifaces '@modem'
option mod_network_restart_enabled '1'
option mod_network_restart_dead_period '15'
option mod_network_restart_attempts '1'
option mod_network_restart_device_timeout '0'
option mod_network_restart_disconnected_at_startup '0'
option mod_user_scripts_enabled '1'
option mod_user_scripts_dead_period '180'
option mod_user_scripts_down_script_attempts '1'
option mod_user_scripts_up_script_attempts '1'
option mod_user_scripts_disconnected_at_startup '0'
option mod_user_scripts_connected_at_startup '0'
option mod_lte_trace_enabled '1'
option mod_reboot_enabled '0'
option mod_modem_restart_enabled '0'
```

Check both hooks before enabling user scripts. On this router
`/etc/internet-detector/down-script.internet` invokes only
`/usr/bin/modem-reset.sh`, which stops smstools3 and pulses reset for
10 seconds. USB hotplug handles initialization. The up hook is empty.
The existing interface hotplug hook can restart Clash after LTE returns.

To pick up committed settings, confirm that procd supervises the individual
`internet` instance with respawn enabled. Signal just that instance and
check its new PID, loaded modules and connection status. The init script's
reload function restarts all instances. An enabled startup notification
can send a Telegram message after a monitor restart.

```sh
ubus call service list '{"name":"internet-detector"}'
ubus call service signal '{"name":"internet-detector","instance":"internet","signal":15}'
sleep 7
cat /tmp/run/internet-detector/internet-detector.internet.status
logread | grep -F 'internet: Loaded modules' | tail -1
ifstatus modem_4 | jsonfilter -e '@.up' -e '@.uptime'
```

## Diagnostics and verification

The router keeps two generations of samples (512 KiB each) and events
(64 KiB each) in RAM under `/tmp/run/lte-monitor`. Read `latest`,
`samples.log` and `events.log` before rebooting. The event file appears
on the first detected outage. Each event includes the last complete
sample and its timestamp. A sample can precede detection by about 30
seconds. `inet=0` means reachable, `inet=1` means down and `-` marks a
missing value. Traffic and error counts are cumulative for the lifetime
of the WWAN device. Temperature is in °C, RSRP and RSSI in dBm, RSRQ
and SNR in dB. The sampler uses the AT port only in the final USB
configuration and leaves the SMS port alone.

On a connected-to-disconnected transition the trace module runs
`/usr/bin/lte-sample.sh ceer` once, before the first recovery attempt.
It allows one second for a concurrent sample to finish and limits the
serial read to three seconds. The `disconnected` event stores the first
`+CEER:` report in `ceer=`. The DW5821e reports its last error without a
timestamp, so a report can predate the outage. Long numeric identifiers
are masked. A busy port, timeout, empty or invalid reply produces
`ceer=unavailable` and “нет данных” in Telegram. No cached reply is reused.

The trace module appends outage duration, recovery requests, the last
modem report and the sample at detection to the existing Telegram buffer.
The usual delivery
delay and retry settings still apply. A request does not prove that the
corresponding operation succeeded. Compare the events with netifd,
modem-reset, USB and kernel messages in `logread`.

The module reads internal counters in internet-detector 1.7.4-r2. After
upgrading it, repeat the isolated timer test from the checkout. This
uses the router's Lua interpreter with simulated time, commands, file
writes and Telegram delivery.

```sh
ssh rtr3-almond-s3 'lua -' < infra/scripts/tests/lte-trace.lua
```

On OpenWrt 25.12.6 (kernel 6.12.112), three natural outages with the
original 60-second timer each lasted 76 seconds from detection. All
three recovered after one interface cycle. The 15-second timer was
tested with 14, 30, 200 and 3600 second simulations, including a missing
modem reply and Telegram HTML escaping. No live outage, GPIO reset or
test Telegram message was triggered. Check the new timing and delivery
at the next natural outage.

## Revert

Disable `mod_network_restart_enabled` and `mod_user_scripts_enabled` on
`internet`, restore the network timer and attempts to 900 and 0, restore
the down script timer and attempts to 60 and 0, and remove
`mod_lte_trace_enabled`. Commit only the detector settings and refresh
the monitor as above. Remove just the sampler cron line. The two
diagnostic files can remain inactive or be removed along with their
deploy and sysupgrade entries. Leave the existing reset script, hooks
and unrelated jobs in place.
