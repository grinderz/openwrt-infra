-- Observe internet-detector recovery. The existing modules own both actions
-- and Telegram delivery. Run before their counters are cleared on recovery.
local trace = { name = "mod_lte_trace", runPrio = 20 }
local dir = "/tmp/run/lte-monitor/"

function trace:init()
    self.started = nil
end

-- Read the last modem report before ifdown can replace it. The modem
-- supplies no timestamp, so a report can predate the observed outage.
local function readCeer()
    local pipe = io.popen("/usr/bin/lte-sample.sh ceer 2>/dev/null", "r")
    if not pipe then return nil end
    local line = pipe:read("*l")
    pipe:close()
    local report = line and line:match("^%+CEER:%s*(.-)%s*$")
    if not report or report == "" or #report > 200 or report:find("%c") then return nil end
    -- Retain short cause codes, omit long identifiers from both outputs.
    return (report:gsub("%d%d%d%d%d%d%d+", "[redacted]"))
end

local function event(self, label)
    local path = dir .. "events.log"
    local file = io.open(path, "a")
    if not file then return end
    if file:seek("end") >= 65536 then
        file:close()
        if not os.rename(path, path .. ".1") then return end
        file = io.open(path, "a")
        if not file then return end
    end
    local latest = self.readValue(dir .. "latest") or "unavailable"
    file:write(os.date("%Y-%m-%dT%H:%M:%S%z"), " ", label, " sample=", latest, "\n")
    file:close()
end

local function summary(seconds, soft, hard, sample, ceer)
    local parts = { string.format("Перерыв %d мин %d с", math.floor(seconds / 60), seconds % 60) }
    if soft then parts[#parts + 1] = "запрошено переподключение LTE" end
    if hard then parts[#parts + 1] = "запрошен сброс модема" end
    local function metric(key, label, unit)
        local value = tonumber(sample:match(" " .. key .. "=([%d.%-]+)"))
        if value then parts[#parts + 1] = label .. " " .. value .. unit end
    end
    local stamp = sample:match("T(%d%d:%d%d:%d%d)")
    if stamp then parts[#parts + 1] = "замер " .. stamp end
    metric("tsens", "TSENS", " °C")
    metric("rsrp", "RSRP", " дБм")
    metric("snr", "SNR", " дБ")
    local report = (ceer or "нет данных"):gsub("&", "&amp;"):gsub("<", "&lt;"):gsub(">", "&gt;")
    parts[#parts + 1] = "AT+CEER (последний ответ модема) — " .. report
    return table.concat(parts, ", ")
end

function trace:run(current, last, _, now, checked)
    if self.config.serviceConfig.instance ~= "internet" then return end
    if checked and current == 1 and last == 0 then
        self.started = now
        self.sample = self.readValue(dir .. "latest") or ""
        local ok, report = pcall(readCeer)
        self.ceer = ok and report or nil
        event(self, "disconnected ceer=" .. (self.ceer or "unavailable"))
    end
    if not self.started then return end

    local soft, hard, telegram
    for _, m in ipairs(self.config.modules) do
        if m.name == "mod_network_restart" then soft = m end
        if m.name == "mod_user_scripts" then hard = m end
        if m.name == "mod_telegram" then telegram = m end
    end
    if current == 1 then
        -- Snapshot the last complete sample before each native action.
        if soft and soft._attemptsCounter == 0 and soft._deadCounter >= soft.deadPeriod then
            event(self, "before-reconnect")
        end
        if hard and hard._downScriptAttemptsCounter == 0 and hard._deadCounter >= hard.deadPeriod then
            event(self, "before-reset")
        end
    elseif checked and current == 0 and last == 1 then
        local seconds = now - self.started
        self.started = nil
        event(self, "connected duration_s=" .. seconds)
        if telegram and telegram.appendNotice then
            telegram:appendNotice(summary(seconds, soft and soft._attemptsCounter > 0,
                hard and hard._downScriptAttemptsCounter > 0, self.sample, self.ceer))
        end
    end
end

function trace:onExit() end

return trace
