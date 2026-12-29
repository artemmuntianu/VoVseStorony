-- Тело внутреннего скрипта сборки (шапку с данными генерирует to_resolve.py).
-- Запуск: Workspace -> Scripts -> Utility -> vovs_build_<episode>.
-- Отладка: на каждом шаге выгружается промежуточный .drp в C:/Temp/vovs_build/bc_<шаг>.drp —
-- по наличию этих файлов видно, до какого шага дошёл скрипт (print в Console может не доходить).
local LOGLINES = {}
local function log(msg)
  local s = tostring(msg)
  LOGLINES[#LOGLINES + 1] = s
  print(s)
  local text = table.concat(LOGLINES, "\n") .. "\n"
  if type(io) == "table" and io.open then
    local ok, f = pcall(io.open, LOG, "w")
    if ok and f then f:write(text); f:close(); return end
  end
  if type(bmd) == "table" and bmd.writestring then pcall(bmd.writestring, LOG, text) end
end

local function stage(name, fn)
  local ok, res = pcall(fn)
  if ok then
    log("[vovs] " .. name .. " -> ok" .. (res and (" (" .. tostring(res) .. ")") or ""))
  else
    log("[vovs] " .. name .. " -> ОШИБКА: " .. tostring(res))
  end
  return ok, res
end

local breadcrumb = nil

local okAll, errAll = pcall(function()
  log("[vovs] старт: resolve=" .. type(resolve) .. ", bmd=" .. type(bmd) .. ", io=" .. type(io))
  local r = resolve or (bmd and bmd.scriptapp and bmd.scriptapp("Resolve"))
  if not r then log("[vovs] resolve недоступен — запускай из меню Scripts") return end
  local pm = r:GetProjectManager()
  if not pm then log("[vovs] нет ProjectManager") return end

  local proj = pm:LoadProject(PROJECT)
  if not proj then proj = pm:CreateProject(PROJECT) end
  if not proj then log("[vovs] не удалось открыть/создать проект: " .. PROJECT) return end
  log("[vovs] проект: " .. tostring(proj:GetName()))

  breadcrumb = function(tag)
    local path = BC .. "/bc_" .. tag .. ".drp"
    local ok, res = pcall(function() return pm:ExportProject(proj:GetName(), path) end)
    log("[vovs] крошка " .. tag .. " -> " .. tostring(res) .. " | " .. path)
  end
  breadcrumb("01_project")

  stage("settings", function()
    proj:SetSetting("timelineFrameRate", FPS)
    proj:SetSetting("timelinePlaybackFrameRate", FPS)
    proj:SetSetting("timelineResolutionWidth", "3840")
    proj:SetSetting("timelineResolutionHeight", "2160")
  end)

  local mp = proj:GetMediaPool()
  log("[vovs] MediaPool: " .. tostring(mp))
  local paths = {}
  for _, s in ipairs(SEGMENTS) do paths[#paths + 1] = s.item end
  for _, b in ipairs(BEDS) do paths[#paths + 1] = b.path end
  for _, o in ipairs(OVERLAYS) do paths[#paths + 1] = o.item end

  local imported = {}
  stage("import " .. tostring(#paths) .. " файлов", function()
    imported = mp:ImportMedia(paths) or {}
  end)
  log("[vovs] в Media Pool: " .. tostring(#imported) .. " из " .. tostring(#paths))
  breadcrumb("02_import_" .. tostring(#imported) .. "_of_" .. tostring(#paths))

  local function norm(p)
    return tostring(p):gsub("\\", "/"):lower()
  end
  local function base(p)
    local s = tostring(p):gsub("\\", "/")
    return (s:match("([^/]+)$") or s):lower()
  end
  local byPath, byName = {}, {}
  for _, it in ipairs(imported) do
    local ok, p = pcall(function() return it:GetMediaFilePath() end)
    if ok and p and p ~= "" then byPath[norm(p)] = it end
    local ok2, n = pcall(function() return it:GetName() end)
    if ok2 and n then byName[tostring(n):lower()] = it end
  end
  local clips_list = {}
  pcall(function() clips_list = mp:GetRootFolder():GetClipList() or {} end)
  for _, it in ipairs(clips_list) do
    local ok2, n = pcall(function() return it:GetName() end)
    if ok2 and n then byName[tostring(n):lower()] = it end
  end

  local function find_item(path)
    local it = byPath[norm(path)]
    if it then return it, "path" end
    it = byName[base(path)]
    if it then return it, "name" end
    return nil, "miss"
  end
  local probe, how = find_item(SEGMENTS[1] and SEGMENTS[1].item or "")
  log("[vovs] поиск медиа: byPath=" .. tostring(next(byPath) ~= nil) ..
      ", byName=" .. tostring(#clips_list) .. ", probe=" .. tostring(probe ~= nil) .. " (" .. tostring(how) .. ")")
  breadcrumb("03_lookup_" .. tostring(next(byPath) ~= nil) .. "_" .. tostring(#clips_list))

  stage("чистка старых таймлайнов", function()
    local n = proj:GetTimelineCount() or 0
    for i = n, 1, -1 do
      local t = proj:GetTimelineByIndex(i)
      if t and t:GetName() == TIMELINE then mp:DeleteTimelines({t}) end
    end
    return n
  end)

  local tl = nil
  stage("CreateEmptyTimeline", function()
    tl = mp:CreateEmptyTimeline(TIMELINE)
    return tl and tl:GetName() or "nil"
  end)
  if not tl then
    log("[vovs] таймлайн не создан — дальше некуда")
    breadcrumb("03_no_timeline")
    return
  end
  stage("SetCurrentTimeline", function() return proj:SetCurrentTimeline(tl) end)
  pcall(function() tl:SetStartTimecode("00:00:00:00") end)
  stage("AddTrack audio x" .. tostring(AUDIO_TRACKS), function()
    local n = 0
    for _ = 1, (AUDIO_TRACKS or 0) do
      if tl:AddTrack("audio", "stereo") then n = n + 1 end
    end
    return n
  end)
  stage("AddTrack video x" .. tostring(VIDEO_TRACKS) .. " (V2 — оверлеи карточек)", function()
    local n = 0
    for _ = 1, (VIDEO_TRACKS or 0) do
      if tl:AddTrack("video") then n = n + 1 end
    end
    return n
  end)
  breadcrumb("04_timeline")

  local items = {}
  local added_n, missed_n = 0, 0
  stage("клипы V1 (видео+звук, последовательно)", function()
    for i, s in ipairs(SEGMENTS) do
      local it = find_item(s.item)
      if it then
        -- mediaType НЕ задаём: тогда Resolve тянет и видео (V1), и звук клипа (A1)
        local got = mp:AppendToTimeline({{mediaPoolItem=it, startFrame=s.a, endFrame=s.b,
                                          trackIndex=1}})
        if got and got[1] then
          items[i] = got[1]; added_n = added_n + 1
          -- фолбэк для b-roll: цвет клипа виден в таймлайне, даже если маркеры не сохранятся
          if s.br == 1 then pcall(function() got[1]:SetClipColor("Blue") end) end
        end
      else
        missed_n = missed_n + 1
      end
    end
    return tostring(added_n) .. "/" .. #SEGMENTS .. ", без медиа: " .. missed_n
  end)
  local v1n = -1
  pcall(function() v1n = #(tl:GetItemListInTrack("video", 1) or {}) end)
  log("[vovs] клипов на V1: " .. tostring(v1n))
  breadcrumb("05_clips_" .. tostring(added_n) .. "_of_" .. tostring(#SEGMENTS) ..
             "_v1_" .. tostring(v1n) .. "_miss" .. tostring(missed_n))

  local beds_n = 0
  stage("подложки", function()
    for _, b in ipairs(BEDS) do
      local it = find_item(b.path)
      if it then
        local got = mp:AppendToTimeline({{mediaPoolItem=it, startFrame=0, endFrame=b.frames - 1,
                                         recordFrame=0, trackIndex=b.track, mediaType=2}})
        if got and got[1] then beds_n = beds_n + 1 end
      end
    end
    return tostring(beds_n) .. "/" .. #BEDS
  end)
  local a2n, a2st, a3st = -1, -1, -1
  pcall(function()
    local l2 = tl:GetItemListInTrack("audio", 2) or {}
    a2n = #l2
    if l2[1] then a2st = l2[1]:GetStart() end
    local l3 = tl:GetItemListInTrack("audio", 3) or {}
    if l3[1] then a3st = l3[1]:GetStart() end
  end)
  log("[vovs] подложек на A2: " .. tostring(a2n) .. ", старт A2=" .. tostring(a2st) ..
      ", A3=" .. tostring(a3st))
  breadcrumb("06_beds_" .. tostring(beds_n) .. "_a2_" .. tostring(a2n) ..
             "_st" .. tostring(a2st) .. "_" .. tostring(a3st))

  -- Карточки-факты — оверлеи поверх кадра: V2, клип с альфой (ProRes 4444), таймлайн не режут
  local ov_n = 0
  stage("оверлеи-карточки на V2", function()
    for _, o in ipairs(OVERLAYS) do
      local it = find_item(o.item)
      if it then
        local got = mp:AppendToTimeline({{mediaPoolItem=it, startFrame=0, endFrame=o.frames - 1,
                                          recordFrame=o.rec, trackIndex=2, mediaType=1}})
        if got and got[1] then ov_n = ov_n + 1 end
      else
        log("[vovs] нет в Media Pool оверлея: " .. tostring(o.item))
      end
    end
    return tostring(ov_n) .. "/" .. #OVERLAYS
  end)
  breadcrumb("06b_overlays_" .. tostring(ov_n) .. "_of_" .. tostring(#OVERLAYS))

  local mk_n = 0
  local function count_markers()
    local ok, g = pcall(function() return tl:GetMarkers() end)
    if ok and type(g) == "table" then
      local k = 0
      for _ in pairs(g) do k = k + 1 end
      return k
    end
    return -1
  end

  local trn_n = 0
  stage("растворения", function()
    for _, t in ipairs(TRANSITIONS) do
      local item = items[t.index]
      if item then
        local got = item:AddTransition({type="Cross Dissolve", category="simple",
                                        position="end", alignment="center", duration=t.duration})
        if got then trn_n = trn_n + 1 end
      end
    end
    return tostring(trn_n) .. "/" .. #TRANSITIONS
  end)
  -- Маркеры ставим ПОСЛЕ растворений: AddTransition перестраивает элементы таймлайна
  -- и (по наблюдениям) может сбрасывать маркеры, если они уже стояли.
  stage("маркеры", function()
    for _, m in ipairs(MARKERS) do
      local ok, res = pcall(function()
        return tl:AddMarker(math.floor(m.frame), "Blue", m.name, m.note, math.floor(m.dur))
      end)
      if ok and res then mk_n = mk_n + 1 end
    end
    return tostring(mk_n) .. "/" .. #MARKERS .. ", в памяти: " .. tostring(count_markers())
  end)
  stage("SaveProject", function() return tostring(pm:SaveProject()) end)
  breadcrumb("08_tr" .. tostring(trn_n) .. "_mk" .. tostring(mk_n) .. "_mem" .. tostring(count_markers()))

  -- Проверка: остались ли маркеры после переоткрытия проекта.
  local reopen_mk = -1
  stage("переоткрыть проект (маркеры после LoadProject)", function()
    pcall(function() return pm:CloseProject(proj) end)
    local p2 = pm:LoadProject(PROJECT)
    if not p2 then return "LoadProject -> nil" end
    proj = p2
    local t2 = p2:GetTimelineByIndex(1)
    if t2 then
      local ok, g = pcall(function() return t2:GetMarkers() end)
      if ok and type(g) == "table" then
        reopen_mk = 0
        for _ in pairs(g) do reopen_mk = reopen_mk + 1 end
      end
    end
    return "timeline=" .. tostring(t2 ~= nil) .. ", маркеров: " .. tostring(reopen_mk)
  end)
  breadcrumb("09_reopen_mk" .. tostring(reopen_mk))

  stage("экспорт DRP", function()
    local ok1 = pm:ExportProject(proj:GetName(), DRP)
    log("[vovs] ExportProject -> " .. tostring(ok1) .. " | " .. DRP)
    local ok2 = pm:ExportProject(proj:GetName(), DRP_ALT)
    log("[vovs] ExportProject (alt) -> " .. tostring(ok2) .. " | " .. DRP_ALT)
    return tostring(ok1) .. " / " .. tostring(ok2)
  end)
  log("[vovs] готово")
end)

if not okAll then
  log("[vovs] ИСКЛЮЧЕНИЕ: " .. tostring(errAll))
  if breadcrumb then pcall(breadcrumb, "99_error") end
end
