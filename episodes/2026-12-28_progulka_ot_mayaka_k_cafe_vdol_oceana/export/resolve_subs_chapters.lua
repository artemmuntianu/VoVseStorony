-- vovs subs+chapters: 2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana
-- Автосгенерировано skills/video-edit/scripts/subs_chapters.py (2026-12-30T13:06:56+00:00)
-- Запуск: DaVinci Resolve -> Workspace -> Scripts -> Utility -> vovs_subs_2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana
-- ТОЛЬКО ДОБАВЛЯЕТ: жёлтые маркеры-главы на таймлайне + дорожку Subtitle с импортом SRT.
-- Ничего не двигает и не удаляет; синие маркеры b-ролла не трогает.
local SRT = "D:/Work/ВоВсеСтороны/episodes/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/export/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana_subs_ru.srt"
local LOG = "D:/Work/ВоВсеСтороны/episodes/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/export/subs_chapters_apply.log"
local CHAPTERS = {
  {frame=0, dur=10161, name="1. Маяк и океан", note="0:00 · Старт с тизером и началом маршрута к мысу и маяку."},
  {frame=10161, dur=4099, name="2. У маяка", note="5:39 · Подходим к маяку, осматриваем его и окрестности."},
  {frame=14260, dur=6998, name="3. Городок Сан-Педро", note="7:56 · Входим в городок, рассказ о нём и карта маршрута."},
  {frame=21258, dur=6142, name="4. Тропа к берегу", note="11:49 · Спускаемся по тропинке ближе к океану и камням."},
  {frame=27400, dur=6742, name="5. Запахи ресторана", note="15:14 · Чувствуем запах готовящейся рыбы, видим ресторан внизу."},
  {frame=34142, dur=4304, name="6. Улочки и рестораны", note="18:59 · Проходим мимо закрытого ресторана, рассматриваем улочки."},
  {frame=38446, dur=4388, name="7. Обед у океана", note="21:23 · Подходим к главной цели — ресторану, заказываем еду."},
  {frame=42834, dur=2504, name="8. Финал прогулки", note="23:49 · Завершение обеда и прощание со зрителями."},
}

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

local okAll, errAll = pcall(function()
  local r = resolve or (bmd and bmd.scriptapp and bmd.scriptapp("Resolve"))
  if not r then error("нет объекта resolve — запусти из меню Workspace -> Scripts -> Utility") end
  local pm = r:GetProjectManager()
  local proj = pm and pm:GetCurrentProject()
  if not proj then error("нет открытого проекта") end
  local tl = proj:GetCurrentTimeline()
  if not tl then error("нет текущего таймлайна") end
  log("проект: " .. tostring(proj:GetName()) .. " / таймлайн: " .. tostring(tl:GetName()))

  -- 1) МАРКЕРЫ ГЛАВ (жёлтые). Существующие маркеры (синие b-ролл) не трогаем.
  local have = {}
  pcall(function() have = tl:GetMarkers() or {} end)
  local added, skipped = 0, 0
  for _, c in ipairs(CHAPTERS) do
    local m = have[c.frame]
    if m and (m.color == "Yellow" or m.name == c.name) then
      skipped = skipped + 1
    else
      local ok, res = pcall(function() return tl:AddMarker(c.frame, "Yellow", c.name, c.note, c.dur) end)
      if ok and res then
        added = added + 1
      else
        log("маркер НЕ добавлен: " .. tostring(c.name) .. " @ " .. tostring(c.frame) .. " — " .. tostring(res))
      end
    end
  end
  log(string.format("главы-маркеры: добавлено %d, уже были %d, всего %d", added, skipped, #CHAPTERS))

  -- 2) ДОРОЖКА СУБТИТРОВ + импорт SRT (идемпотентно: если субтитры уже лежат — не дублируем)
  local nsub = 0
  pcall(function() nsub = tl:GetTrackCount("subtitle") or 0 end)
  if nsub == 0 then
    local okA, resA = pcall(function() return tl:AddTrack("subtitle") end)
    log("дорожка subtitle создана: " .. tostring(okA) .. " " .. tostring(resA))
  else
    log("дорожка subtitle уже есть: " .. tostring(nsub))
  end
  pcall(function() tl:SetTrackName("subtitle", 1, "RU") end)

  local cnt = 0
  pcall(function() local l = tl:GetItemListInTrack("subtitle", 1); cnt = l and #l or 0 end)
  if cnt > 0 then
    log("субтитры уже на дорожке: " .. tostring(cnt) .. " — импорт пропущен (удалять ничего не будем)")
  else
    local mp = proj:GetMediaPool()
    local srt_item = nil
    local okImp, resImp = pcall(function() return mp:ImportMedia({SRT}) end)
    if okImp and resImp and resImp[1] then
      srt_item = resImp[1]
      log("SRT импортирован в Media Pool: " .. tostring(srt_item:GetName()))
    else
      log("ImportMedia(SRT) не сработал: " .. tostring(resImp))
    end
    if srt_item then
      local ok1, res1 = pcall(function()
        return mp:AppendToTimeline({{mediaPoolItem = srt_item, trackIndex = 1, recordFrame = 0}})
      end)
      log("AppendToTimeline(trackIndex=1, recordFrame=0): " .. tostring(ok1) ..
          " " .. tostring(ok1 and res1 and #res1 or res1))
      pcall(function() local l = tl:GetItemListInTrack("subtitle", 1); cnt = l and #l or 0 end)
      if cnt == 0 then
        local ok2, res2 = pcall(function()
          return mp:AppendToTimeline({{mediaPoolItem = srt_item}})
        end)
        log("AppendToTimeline(без позиции): " .. tostring(ok2) .. " " .. tostring(ok2 and res2 and #res2 or res2))
        pcall(function() local l = tl:GetItemListInTrack("subtitle", 1); cnt = l and #l or 0 end)
      end
    end
    log("субтитров на дорожке: " .. tostring(cnt))
    if cnt == 0 then
      log("СУБТИТРЫ НЕ ВСТАЛИ АВТОМАТИЧЕСКИ. Ручной путь (10 секунд): перетащи файл SRT из проводника")
      log("в окно таймлайна (Resolve положит его на дорожку Subtitle) либо правый клик по дорожке")
      log("Subtitle -> Import Subtitle... Файл: " .. SRT)
    end
  end

  local okS, resS = pcall(function() return pm:SaveProject() end)
  log("проект сохранён: " .. tostring(okS) .. " " .. tostring(resS))
end)
if not okAll then log("ОШИБКА: " .. tostring(errAll)) end
