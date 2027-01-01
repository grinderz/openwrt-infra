-- Run in a separate Lua process on the router after installing mod_lte_trace.
-- Exercise the installed timers with fake time and no network or file actions.
local prefix = "internet-detector.modules."
local net = require(prefix .. "mod_network_restart")
local hooks = require(prefix .. "mod_user_scripts")
local trace = require(prefix .. "mod_lte_trace")
local tg = require(prefix .. "mod_telegram")
local modules = { trace, net, tg, hooks }
local actions, events, messages = {}, {}, {}
local now, previous = 0, -1
local detach = "Nas detach with reattach, LTE network detach"
local reply, queries, closed = nil, 0, 0

os.execute = function(command)
    actions[#actions + 1] = now .. " " .. command
    return 0
end
io.popen = function(command, mode)
    assert(command == "/usr/bin/lte-sample.sh ceer 2>/dev/null" and mode == "r")
    assert(#actions == 0, "CEER must precede recovery")
    queries = queries + 1
    return {
        read = function(_, format)
            assert(format == "*l")
            return reply and "+CEER: " .. reply
        end,
        close = function() closed = closed + 1; return true end,
    }
end
io.open = function()
    return {
        seek = function() return 0 end,
        write = function(_, _, _, label) events[#events + 1] = label end,
        close = function() end,
    }
end
trace.readValue = function()
    return "2026-01-01T10:01:02+0300 tsens=45 rsrp=-106 snr=5.600000"
end
hooks.runExternalScript = function(_, path) os.execute(path) end
tg.sendMessage = function(_, message)
    messages[#messages + 1] = message
    tg._msgBuffer = {}
    return 0
end
tg._enabled = true
tg.alivePeriod = 60
trace.config = { serviceConfig = { instance = "internet" }, modules = modules }
hooks.config = { configDir = "/etc/internet-detector", serviceConfig = trace.config.serviceConfig }
assert(trace.runPrio < net.runPrio and net.runPrio < tg.runPrio and tg.runPrio < hooks.runPrio)
trace:init()
net:init({ ifaces = { "@modem" }, attempts = 1, dead_period = 15, device_timeout = 0 })
hooks:init({ down_script_attempts = 1, dead_period = 180, up_script_attempts = 1 })

local function tick(status, count)
    for _ = 1, count do
        for _, module in ipairs(modules) do
            module:run(status, previous, 1, now, status ~= previous)
        end
        previous, now = status, now + 1
    end
end
tick(0, 3)
assert(#actions == 0 and #messages == 0 and queries == 0)
trace.config.serviceConfig.instance = "freedom"
trace:run(1, 0, 1, now, true)
assert(queries == 0 and #events == 0 and not trace.started)
trace.config.serviceConfig.instance = "internet"

local function outage(duration, expected, cause, escaped)
    local start = now
    actions, events, messages = {}, {}, {}
    reply, queries, closed = cause, 0, 0
    tick(1, 1)
    assert(queries == 1 and closed == 1 and #actions == 0)
    assert(events[1] == "disconnected ceer=" .. (cause or "unavailable"))
    tick(1, duration - 1)
    assert(#actions == expected)
    if expected >= 2 then
        assert(actions[1] == (start + 15) .. " /sbin/ifdown modem")
        assert(actions[2] == (start + 15) .. " /sbin/ifup modem")
        assert(events[2] == "before-reconnect")
    end
    if expected == 3 then
        assert(actions[3] == (start + 180) .. " /etc/internet-detector/down-script.internet")
        assert(events[3] == "before-reset")
    end
    tick(0, 65)
    assert(queries == 1 and closed == 1)
    assert(#events == 2 + math.max(0, expected - 1))
    assert(events[#events] == "connected duration_s=" .. duration)
    assert(#messages == 1 and messages[1]:find("TSENS 45") and messages[1]:find("SNR 5.6"))
    assert(messages[1]:find("AT+CEER", 1, true))
    assert(messages[1]:find(escaped or cause or "нет данных", 1, true))
    if not cause then assert(not messages[1]:find(detach, 1, true)) end
    if escaped then assert(not messages[1]:find(cause, 1, true)) end
    assert((messages[1]:find("переподключение") ~= nil) == (expected >= 2))
    assert((messages[1]:find("сброс") ~= nil) == (expected == 3))
    print("ok", duration, "seconds down", expected, "simulated down actions")
end
outage(14, 0, detach)
outage(30, 2, nil)
outage(3600, 3, detach)
outage(200, 3, "LTE <lost> & retry", "LTE &lt;lost&gt; &amp; retry")
