-- vovs dump timeline: 2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana
-- Автосгенерировано skills/video-edit/scripts/subs_chapters.py (2026-12-30T13:03:19+00:00)
-- Запуск: DaVinci Resolve -> Workspace -> Scripts -> Utility -> vovs_dump_2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana
-- Только читает: пишет JSON-карту ТЕКУЩЕГО таймлайна (куски, in-points, дорожки, маркеры).
local OUT = "D:/Work/ВоВсеСтороны/episodes/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/export/timeline_dump.json"
local LOG = "D:/Work/ВоВсеСтороны/episodes/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/export/dump_timeline.log"

local LOGLINES = {}
local function log(msg)
  local s = tostring(msg)
  LOGLINES[#LOGLINES + 1] = s
  print(s)
  if type(io) == "table" and io.open then
    local ok, f = pcall(io.open, LOG, "w")
    if ok and f then f:write(table.concat(LOGLINES, "\n") .. "\n"); f:close() end
  end
end

local function esc(s)
  s = tostring(s == nil and "" or s)
  s = s:gsub("\\", "\\\\"):gsub('"', '\\"'):gsub("\n", "\\n"):gsub("\r", "\\r"):gsub("\t", "\\t")
  return s
end

local function num(v)
  local n = tonumber(v)
  if not n then return "0" end
  return string.format("%.4f", n)
end

local function item_json(it)
  local name, mname, mpath, ty = "", "", "", ""
  local ok, v = pcall(function() return it:GetName() end); if ok and v then name = v end
  local ok2, mi = pcall(function() return it:GetMediaPoolItem() end)
  if ok2 and mi then
    local o3, v3 = pcall(function() return mi:GetName() end); if o3 and v3 then mname = v3 end
    local o4, v4 = pcall(function() return mi:GetMediaFilePath() end); if o4 and v4 then mpath = v4 end
  end
  local o12, v12 = pcall(function() return it:GetType() end); if o12 and v12 then ty = v12 end
  local s, e, d, ss, se, lo, ro = -1, -1, -1, -1, -1, 0, 0
  local o5, v5 = pcall(function() return it:GetStart() end); if o5 and v5 then s = v5 end
  local o6, v6 = pcall(function() return it:GetEnd() end); if o6 and v6 then e = v6 end
  local o7, v7 = pcall(function() return it:GetDuration() end); if o7 and v7 then d = v7 end
  local o8, v8 = pcall(function() return it:GetSourceStartFrame() end); if o8 and v8 then ss = v8 end
  local o9, v9 = pcall(function() return it:GetSourceEndFrame() end); if o9 and v9 then se = v9 end
  local o10, v10 = pcall(function() return it:GetLeftOffset() end); if o10 and v10 then lo = v10 end
  local o11, v11 = pcall(function() return it:GetRightOffset() end); if o11 and v11 then ro = v11 end
  return string.format(
    '{"name":"%s","media":"%s","path":"%s","type":"%s","start":%s,"end":%s,"dur":%s,' ..
    '"src_start":%s,"src_end":%s,"left":%s,"right":%s}',
    esc(name), esc(mname), esc(mpath), esc(ty), num(s), num(e), num(d),
    num(ss), num(se), num(lo), num(ro))
end

local okAll, errAll = pcall(function()
  local r = resolve or (bmd and bmd.scriptapp and bmd.scriptapp("Resolve"))
  if not r then error("нет объекта resolve — запусти из меню Workspace -> Scripts -> Utility") end
  local pm = r:GetProjectManager()
  local proj = pm and pm:GetCurrentProject()
  if not proj then error("нет открытого проекта") end
  local tl = proj:GetCurrentTimeline()
  if not tl then error("нет текущего таймлайна") end
  local st = tl:GetSettings() or {}
  local parts = {}
  parts[#parts + 1] = '{"project":"' .. esc(proj:GetName()) .. '"'
  parts[#parts + 1] = ',"timeline":"' .. esc(tl:GetName()) .. '"'
  parts[#parts + 1] = ',"fps":' .. num(st.timelineFrameRate or st.frameRate or 0)
  parts[#parts + 1] = ',"start_frame":' .. num(tl:GetStartFrame())
  parts[#parts + 1] = ',"end_frame":' .. num(tl:GetEndFrame())
  parts[#parts + 1] = ',"start_tc":"' .. esc(tl:GetStartTimecode()) .. '"'
  for _, ty in ipairs({"video", "audio", "subtitle"}) do
    local n = 0
    pcall(function() n = tl:GetTrackCount(ty) or 0 end)
    parts[#parts + 1] = ',"' .. ty .. '_tracks":' .. tostring(n)
    if ty ~= "subtitle" then
      for ti = 1, n do
        local items = {}
        pcall(function() items = tl:GetItemListInTrack(ty, ti) or {} end)
        local arr = {}
        for _, it in ipairs(items) do arr[#arr + 1] = item_json(it) end
        parts[#parts + 1] = string.format(',"%s_%d":[%s]', ty, ti, table.concat(arr, ","))
      end
    end
  end
  local mk = {}
  pcall(function() mk = tl:GetMarkers() or {} end)
  local marr = {}
  for frame, m in pairs(mk) do
    marr[#marr + 1] = string.format('{"frame":%s,"color":"%s","name":"%s","note":"%s","duration":%s}',
      num(frame), esc(m.color or ""), esc(m.name or ""), esc(m.note or ""), num(m.duration or 1))
  end
  table.sort(marr)
  parts[#parts + 1] = ',"markers":[' .. table.concat(marr, ",") .. ']'
  parts[#parts + 1] = '}\n'
  local text = table.concat(parts)
  if type(io) == "table" and io.open then
    local ok, f = pcall(io.open, OUT, "w")
    if not ok or not f then error("не смог открыть " .. OUT) end
    f:write(text); f:close()
  else
    error("нет io — запусти из меню Scripts, а не из Console")
  end
  log("dump: " .. OUT .. " (" .. tostring(#text) .. " байт)")
  log("дорожки: video=" .. tostring(tl:GetTrackCount("video")) ..
      " audio=" .. tostring(tl:GetTrackCount("audio")) ..
      " subtitle=" .. tostring(tl:GetTrackCount("subtitle")))
  log("маркеров уже: " .. tostring(#marr))
  log("кадры: " .. tostring(tl:GetStartFrame()) .. ".." .. tostring(tl:GetEndFrame()) ..
      " fps=" .. tostring(st.timelineFrameRate))
end)
if not okAll then log("ОШИБКА: " .. tostring(errAll)) end
