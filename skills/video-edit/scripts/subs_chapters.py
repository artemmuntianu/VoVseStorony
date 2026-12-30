#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Субтитры (RU) и главы для ТЕКУЩЕГО таймлайна, отредактированного в Resolve.

Пользователь отсмотрел и поправил таймлайн руками в Resolve (двигал куски, добавлял растворения)
и выгрузил проект в `media/resolve/<episode>.drp`. Пересобирать таймлайн из плана нельзя — правки
потерялись бы. Поэтому скрипт ТОЛЬКО ДОБАВЛЯЕТ: дорожку субтитров и маркеры глав.

Шаг 1 (карта таймлайна; in-points есть только у самого Resolve — в .drp их нет):
    python skills/video-edit/scripts/subs_chapters.py <episode> --emit-dump
    → export/resolve_dump_timeline.lua (+ копия в меню Resolve)
    В Resolve (проект открыт): Workspace → Scripts → Utility → vovs_dump_<episode>
    → export/timeline_dump.json (куски, in-points, дорожки, маркеры)

Шаг 2 (субтитры + главы + скрипт применения):
    python skills/video-edit/scripts/subs_chapters.py <episode>
    → export/<episode>_subs_ru.srt     — субтитры по РЕАЛЬНОМУ таймлайну (слова Whisper → время)
    → plan/chapters.json                — главы (границы + названия; 1 вызов DeepSeek)
    → export/chapters_youtube.txt       — блок таймкодов для описания ролика (главы YouTube)
    → export/resolve_subs_chapters.lua (+ копия в меню Resolve)
    В Resolve: Workspace → Scripts → Utility → vovs_subs_<episode>
    → жёлтые маркеры-главы на таймлайне + дорожка Subtitle с импортом SRT (проект сохраняется)

Ничего не двигается и не удаляется: старые файлы (export/<episode>.srt, manifest.json, fcpxml)
остаются как есть, новые пишутся рядом с суффиксами.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402
import to_fcpxml as TF  # noqa: E402

TAG = "[subs]"


def menu_dir() -> Path:
    return (Path(os.environ.get("APPDATA", "")) / "Blackmagic Design" / "DaVinci Resolve"
            / "Support" / "Fusion" / "Scripts" / "Utility")


def put_in_menu(lua: str, name: str) -> Path | None:
    try:
        d = menu_dir()
        d.mkdir(parents=True, exist_ok=True)
        dest = d / name
        dest.write_text(lua, encoding="utf-8", newline="\n")
        return dest
    except Exception as exc:  # noqa: BLE001
        C.log(f"{TAG} не скопировал в меню Resolve: {exc}")
        return None


DUMP_LUA = r'''-- vovs dump timeline: __EPISODE__
-- Автосгенерировано skills/video-edit/scripts/subs_chapters.py (__ISO__)
-- Запуск: DaVinci Resolve -> Workspace -> Scripts -> Utility -> vovs_dump___EPISODE__
-- Только читает: пишет JSON-карту ТЕКУЩЕГО таймлайна (куски, in-points, дорожки, маркеры).
local OUT = "__OUT__"
local LOG = "__LOG__"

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
'''


def emit_dump_lua(episode: str, dirs: dict) -> Path:
    out_json = (dirs["export"] / "timeline_dump.json").as_posix()
    log_path = (dirs["export"] / "dump_timeline.log").as_posix()
    lua = (DUMP_LUA.replace("__EPISODE__", episode).replace("__ISO__", C.now_iso())
           .replace("__OUT__", out_json).replace("__LOG__", log_path))
    path = dirs["export"] / "resolve_dump_timeline.lua"
    path.write_text(lua, encoding="utf-8", newline="\n")
    menu = put_in_menu(lua, f"vovs_dump_{episode}.lua")
    C.log(f"{TAG} Lua-дамп: {C.rel(path)}" + (f" (+ меню: {menu.name})" if menu else ""))
    C.log(f"{TAG} дальше: открой проект в Resolve → Workspace → Scripts → Utility → "
          f"vovs_dump_{episode} → появится export/timeline_dump.json")
    return path


def verify_against_manifest(dirs: dict, segs: list[dict]) -> None:
    """Сверка in-points из дампа с манифестом (до правок) — ловит ручные подрезки кусков."""
    man = C.read_json(dirs["export"] / "manifest.json", {}) or {}
    old = man.get("segments") or []
    if len(old) != len(segs):
        C.log(f"{TAG} сверка с манифестом: кусков {len(segs)} против {len(old)} — структура менялась")
        return
    bad = 0
    for i, (o, s) in enumerate(zip(old, segs), start=1):
        d = abs(float(o.get("src_in_frames") or 0) - float(s.get("src_start_frames") or 0))
        if d > 2:
            bad += 1
            C.log(f"{TAG} кусок {i} ({s['key'][-8:]}): in-point {s.get('src_start_frames'):.0f} "
                  f"vs манифест {o.get('src_in_frames')} (Δ {d:.0f} кадров)")
    C.log(f"{TAG} сверка in-points с манифестом: расхождений {bad} из {len(segs)}")


def clip_key_of(name: str) -> str:
    """'DJI_20261228121339_0034_D.MP4' → 'DJI_20261228121339_0034_D' (ключ клипа в transcript/digest)."""
    return Path(str(name or "")).stem


def segments_from_dump(dump: dict, dirs: dict) -> tuple[list[dict], float]:
    """V1 (видеодорожка 1) → сегменты в формате to_fcpxml (key/a/b/tl_start_s/dur_s/teaser).

    in-point берём из `src_start` (кадры источника, которые отдаёт Resolve API), а не из .drp:
    в XML проекта точка входа не хранится (там только стартовый таймкод файла).
    """
    fps = float(dump.get("fps") or 29.97)
    base = float(dump.get("start_frame") or 0.0)
    items = sorted(dump.get("video_1") or [], key=lambda x: float(x.get("start", 0.0)))
    teaser_shots = []
    tj = C.read_json(dirs["plan"] / "teaser.json", {}) or {}
    for sh in (tj.get("shots") or []):
        teaser_shots.append((clip_key_of(sh.get("clip")), float(sh["start"]), float(sh["end"])))
    segs: list[dict] = []
    for it in items:
        name = str(it.get("name") or it.get("media") or "")
        key = clip_key_of(name)
        st = float(it.get("start", 0.0)) - base
        en = float(it.get("end", 0.0)) - base
        dur = float(it.get("dur") or max(0.0, en - st))
        if dur <= 0:
            continue
        src = float(it.get("src_start", -1.0))
        if src < 0:  # API не отдал исходную точку — карта бесполезна для субтитров
            raise SystemExit(f"{TAG} ПАУЗА: Resolve не вернул src_start для {name} "
                             f"(GetSourceStartFrame) — субтитры по такому таймлайну не построить")
        a = src / fps
        b = a + dur / fps
        teaser = False
        if st / fps < 15.0:
            for tk, ts, te in teaser_shots:
                if tk == key and abs(a - ts) <= 0.4 and abs(b - te) <= 0.4:
                    teaser = True
                    break
        segs.append({"key": key, "name": name, "a": round(a, 3), "b": round(b, 3),
                     "tl_start_frames": st, "tl_start_s": round(st / fps, 3),
                     "dur_s": round(dur / fps, 3), "frames": dur, "kind": "src",
                     "teaser": teaser, "src_start_frames": src})
    return segs, fps


def drp_v1_items(drp_path: Path) -> list[dict]:
    """Видеодорожка 1 из .drp: имя клипа, кадр начала, длительность (БЕЗ in-point — их в .drp нет)."""
    import xml.etree.ElementTree as ET
    import zipfile
    if not drp_path.exists():
        raise SystemExit(f"{TAG} нет {C.rel(drp_path)} — выгрузи проект из Resolve "
                         f"(Project Manager → Export Project) или запусти дамп")
    z = zipfile.ZipFile(drp_path)
    names = [n for n in z.namelist() if n.startswith("SeqContainer/")]
    if not names:
        raise SystemExit(f"{TAG} в {drp_path.name} нет SeqContainer — не тот файл?")
    root = ET.fromstring(z.read(names[0]).decode("utf-8", "replace"))
    t1 = [c for c in root.find("VideoTrackVec")][0].find("Sm2TiTrack")
    out: list[dict] = []
    for holder in t1.findall("Items"):
        for el in holder.findall("Element"):
            for ch in el:
                if ch.tag != "Sm2TiVideoClip":  # переходы (Sm2TiTransition) пропускаем
                    continue
                out.append({"name": str(ch.findtext("Name") or ""),
                            "start": float(ch.findtext("Start") or 0),
                            "dur": float(ch.findtext("Duration") or 0)})
    return out


def segments_from_manifest(dirs: dict, items: list[dict], fps: float) -> list[dict] | None:
    """Резерв, если дамп ещё не снят: структура .drp 1:1 с export/manifest.json (до правок),
    in-points берём из манифеста. Возвращает None, если структура разошлась (тогда нужен дамп)."""
    man = C.read_json(dirs["export"] / "manifest.json", {}) or {}
    old = man.get("segments") or []
    if not old or len(old) != len(items):
        C.log(f"{TAG} структура .drp ({len(items)} кусков) ≠ манифест ({len(old)}) — нужен дамп из Resolve")
        return None
    segs: list[dict] = []
    for i, (o, it) in enumerate(zip(old, items), start=1):
        okey = Path(str(o.get("name") or "")).stem
        nkey = clip_key_of(it["name"])
        if okey != nkey and not (o.get("kind") == "still" or "logo" in nkey.lower()):
            C.log(f"{TAG} кусок {i}: {nkey} ≠ {okey} (манифест) — структура изменилась, нужен дамп")
            return None
        src = float(o.get("src_in_frames") or 0)
        if o.get("kind") == "still":
            src = 0.0
        a = src / fps
        b = a + it["dur"] / fps
        segs.append({"key": nkey, "name": it["name"], "a": round(a, 3), "b": round(b, 3),
                     "tl_start_frames": it["start"], "tl_start_s": round(it["start"] / fps, 3),
                     "dur_s": round(it["dur"] / fps, 3), "frames": it["dur"],
                     "kind": "src", "teaser": bool(o.get("teaser")), "src_start_frames": src})
    return segs


CHAP_SYSTEM = """Ты — режиссёр YouTube-влога. Нужно разбить готовый ролик на ГЛАВЫ (chapters), чтобы зритель
по оглавлению понимал, что где, и перематывал осознанно. Ты получаешь расшифровку ролика с таймкодами
(таймкоды ФИНАЛЬНОГО таймлайна) и список КАНДИДАТОВ на начало главы.

Правила YouTube и здравый смысл:
1. Глав 6–9. Первая — обязательно с 00:00 (кандидат b00). Каждая глава — минимум 10 секунд.
2. Границы — только из списка КАНДИДАТОВ (поле `id`). Ставь их там, где меняется сцена/тема:
   приехал к маяку, вышел к океану, зашёл в городок, нашёл кафе, финал и т.п.
3. Названия: 2–5 слов, до 38 символов, по-русски, с заглавной буквы, без нумерации, без эмодзи,
   без кавычек. Название обещает содержание («Маяк на мысу», «Тропа вдоль океана»), а не общее
   слово («Вступление», «Часть 2») — исключение только первая глава.
4. Не дроби на главы реплики одного эпизода; не делай главу из одного b-roll.
5. Первые ~8 секунд — тизер (быстрая нарезка), он входит в первую главу, отдельной главой не выделяй.

Верни JSON:
{
  "summary": "одна фраза о структуре ролика",
  "chapters": [ { "start": "b00", "title": "Маяк и океан", "note": "зачем граница здесь" } ]
}
Только JSON-объект."""


def mmss(sec: float) -> str:
    s = max(0, int(round(sec)))
    return f"{s // 60}:{s % 60:02d}"


def chapter_candidates(cues: list[dict]) -> list[dict]:
    """Кандидаты на начало главы: 0:00 + начала фраз после паузы ≥ 0.6 с."""
    cands: list[dict] = []
    prev_end = None
    for c in cues:
        t = float(c["start"])
        if prev_end is None or (t - prev_end) >= 0.6:
            cands.append({"t": round(t, 2), "text": str(c["text"]).replace("\n", " ")[:70]})
        prev_end = float(c["end"])
    if not cands:
        cands = [{"t": 0.0, "text": ""}]
    cands[0]["t"] = 0.0
    for i, c in enumerate(cands):
        c["id"] = f"b{i:02d}"
    return cands


def chapters_user(episode: str, cues: list[dict], cands: list[dict], total_s: float) -> str:
    lines = [f"episode: {episode}", f"длина ролика: {mmss(total_s)} ({total_s:.0f} с)", "",
             "КАНДИДАТЫ (id  таймкод  первые слова):"]
    for c in cands:
        lines.append(f"{c['id']}  {mmss(c['t'])}  {c['text']}")
    lines += ["", "РАСШИФРОВКА (таймкод | текст):"]
    for c in cues:
        lines.append(f"[{mmss(c['start'])}] {str(c['text']).replace(chr(10), ' ')}")
    lines += ["", "Выбери 6–9 глав из КАНДИДАТОВ. Верни только JSON-объект."]
    return "\n".join(lines)


def resolve_chapters(data: dict, cands: list[dict], total_s: float, fps: float) -> list[dict]:
    """Ответ LLM → главы: границы только из кандидатов, ≥ 10 с, первая с 0:00."""
    import re
    by_id = {c["id"]: c for c in cands}
    picked: list[dict] = []
    for ch in (data.get("chapters") or []):
        if not isinstance(ch, dict):
            continue
        sid = str(ch.get("start") or "").strip()
        cand = by_id.get(sid)
        if cand is None:
            m = re.match(r"^b?(\d{1,2})$", sid)
            cand = by_id.get(f"b{int(m.group(1)):02d}") if m else None
        if cand is None:
            try:
                t = float(sid)
            except (TypeError, ValueError):
                continue
            cand = min(cands, key=lambda c: abs(c["t"] - t))
        title = " ".join(str(ch.get("title") or "").split())
        title = re.sub(r"^\s*\d+[.)\-\s]+", "", title).strip(" \"'«»").replace("\n", " ")
        if not title:
            continue
        picked.append({"t": float(cand["t"]), "title": title[:40],
                       "note": str(ch.get("note") or "")[:160]})
    picked.sort(key=lambda x: x["t"])
    out: list[dict] = []
    for ch in picked:
        if out and ch["t"] - out[-1]["t"] < 10.0:
            C.log(f"{TAG} глава «{ch['title']}» ближе 10 с к предыдущей — пропущена")
            continue
        if ch["t"] > total_s - 12.0:
            C.log(f"{TAG} глава «{ch['title']}» у самого конца — пропущена")
            continue
        if not out:
            ch["t"] = 0.0  # первая глава всегда с 00:00 (требование YouTube)
        if out and ch["title"].lower() == out[-1]["title"].lower():
            continue
        out.append(ch)
    for i, ch in enumerate(out):
        ch["n"] = i + 1
        ch["start_s"] = round(ch["t"], 2)
        ch["start_frame"] = int(round(ch["t"] * fps))
    for i, ch in enumerate(out):
        nxt = out[i + 1]["start_s"] if i + 1 < len(out) else round(total_s, 2)
        ch["end_s"] = round(nxt, 2)
        ch["end_frame"] = int(round(nxt * fps))
        ch["length_s"] = round(nxt - ch["start_s"], 2)
    return out


APPLY_LUA = r'''-- vovs subs+chapters: __EPISODE__
-- Автосгенерировано skills/video-edit/scripts/subs_chapters.py (__ISO__)
-- Запуск: DaVinci Resolve -> Workspace -> Scripts -> Utility -> vovs_subs___EPISODE__
-- ТОЛЬКО ДОБАВЛЯЕТ: жёлтые маркеры-главы на таймлайне + дорожку Subtitle с импортом SRT.
-- Ничего не двигает и не удаляет; синие маркеры b-ролла не трогает.
local SRT = "__SRT__"
local LOG = "__LOG__"
local CHAPTERS = {
__CHAPTERS__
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
'''


def lua_str(s) -> str:
    return str(s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def emit_apply_lua(episode: str, dirs: dict, srt_path: Path, chapters: list[dict]) -> Path:
    rows = []
    for ch in chapters:
        dur = max(1, int(ch["end_frame"]) - int(ch["start_frame"]))
        rows.append('  {frame=%d, dur=%d, name="%s", note="%s"},' % (
            int(ch["start_frame"]), dur, lua_str(f"{ch['n']}. {ch['title']}"),
            lua_str(f"{mmss(ch['start_s'])} · {ch.get('note', '')}")))
    lua = (APPLY_LUA.replace("__EPISODE__", episode).replace("__ISO__", C.now_iso())
           .replace("__SRT__", srt_path.as_posix())
           .replace("__LOG__", (dirs["export"] / "subs_chapters_apply.log").as_posix())
           .replace("__CHAPTERS__", "\n".join(rows)))
    path = dirs["export"] / "resolve_subs_chapters.lua"
    path.write_text(lua, encoding="utf-8", newline="\n")
    menu = put_in_menu(lua, f"vovs_subs_{episode}.lua")
    C.log(f"{TAG} Lua-применение: {C.rel(path)}" + (f" (+ меню: {menu.name})" if menu else ""))
    return path


def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    emit_dump = "--emit-dump" in args
    force = "--force" in args
    cfg = C.load_config()
    dirs = C.episode_dirs(episode)
    if emit_dump:
        emit_dump_lua(episode, dirs)
        return 0

    dump_path = dirs["export"] / "timeline_dump.json"
    dump = C.read_json(dump_path, None)
    if dump:
        segs, fps = segments_from_dump(dump, dirs)
        src_kind = "дамп из Resolve"
        verify_against_manifest(dirs, segs)
    else:
        man = C.read_json(dirs["export"] / "manifest.json", {}) or {}
        fps = float((man.get("fcpxml") or {}).get("fps") or 29.97)
        items = drp_v1_items(C.ROOT / "media" / "resolve" / f"{episode}.drp")
        segs = segments_from_manifest(dirs, items, fps) or []
        if not segs:
            C.log(f"{TAG} ПАУЗА: карта таймлайна по .drp+манифесту не сошлась. Сделай дамп: "
                  f"subs_chapters.py {episode} --emit-dump → в Resolve меню vovs_dump_{episode}")
            return 1
        src_kind = "media/resolve/*.drp + manifest.json (in-points из манифеста)"
        C.log(f"{TAG} ⚠️ дампа из Resolve нет — карта собрана по .drp+манифесту. Для точной сверки in-points: "
              f"subs_chapters.py {episode} --emit-dump → меню vovs_dump_{episode} → повторить")
    if not segs:
        C.log(f"{TAG} пустая видеодорожка 1 — нечего субтитрировать")
        return 1
    total_f = max(float(s["tl_start_frames"]) + float(s["frames"]) for s in segs)
    total_s = round(total_f / fps, 2)
    teaser_n = sum(1 for s in segs if s.get("teaser"))
    C.log(f"{TAG} таймлайн ({src_kind}): {len(segs)} кусков, {total_s:.1f} с ({mmss(total_s)}), "
          f"fps {fps:.3f}, тизерных кусков {teaser_n}: субтитры на них не ставим")

    transcript = C.read_json(dirs["transcript"] / "transcript.json", {}) or {}
    clips = transcript.get("clips") or {}
    timeline = {"segments": segs}
    cues = TF.build_srt(timeline, transcript, cfg) if transcript else []
    if not cues:
        C.log(f"{TAG} ПАУЗА: субтитры пусты — нет transcript.json или слова не легли на таймлайн")
        return 1
    # проверка карты: доля слов, попавших в оставленные отрезки (у клипа может быть несколько кусков)
    keep_ranges: dict[str, list[tuple[float, float]]] = {}
    for s in segs:
        keep_ranges.setdefault(s["key"], []).append((float(s["a"]), float(s["b"])))
    words_all, words_used = 0, 0
    for key, ranges in keep_ranges.items():
        for w in ((clips.get(key) or {}).get("words") or []):
            words_all += 1
            ws, we = float(w["start"]), float(w["end"])
            if any(we > a + 0.02 and ws < b - 0.02 for a, b in ranges):
                words_used += 1
    ratio = words_used / words_all if words_all else 0.0
    C.log(f"{TAG} слова: в оставленных кусках {words_used} из {words_all} ({ratio * 100:.0f} %) "
          f"→ cues {len(cues)}")
    if ratio < 0.5:
        C.log(f"{TAG} ⚠️ в куски легло меньше половины слов — проверь карту таймлайна (in-points)")

    srt_path = dirs["export"] / f"{episode}_subs_ru.srt"
    srt_path.write_text(TF.srt_text(cues), encoding="utf-8", newline="\n")
    C.log(f"{TAG} субтитры RU: {C.rel(srt_path)} ({len(cues)} реплик, {srt_path.stat().st_size // 1024} КБ)")

    # --- главы: 1 вызов DeepSeek (LLM — редактор), границы только из кандидатов
    chap_path = dirs["plan"] / "chapters.json"
    chapters: list[dict] = []
    prev = C.read_json(chap_path, {}) or {}
    if prev.get("chapters") and not force:
        chapters = prev["chapters"]
        C.log(f"{TAG} главы уже есть ({len(chapters)}) — беру из plan/chapters.json (--force переделать)")
    else:
        from brainstorm import deepseek_json
        cands = chapter_candidates(cues)
        user = chapters_user(episode, cues, cands, total_s)
        C.log(f"{TAG} главы: кандидатов {len(cands)}, промпт {len(CHAP_SYSTEM) + len(user)} символов")
        data, usage = deepseek_json(CHAP_SYSTEM, user, cfg, TAG, 0.2)
        chapters = resolve_chapters(data, cands, total_s, fps)
        if len(chapters) < 3:
            C.log(f"{TAG} ПАУЗА: LLM вернул {len(chapters)} глав (< 3) — нужен ещё заход")
            return 1
        C.write_json(chap_path, {
            "episode": episode, "generated_at": C.now_iso(), "model": cfg["llm"]["model"],
            "timeline_source": "media/resolve (правки пользователя в Resolve)",
            "total_s": total_s, "summary": str(data.get("summary") or ""),
            "chapters": chapters, "usage": usage, "raw": data,
        })

    yt = "\n".join(f"{mmss(c['start_s'])} {c['title']}" for c in chapters)
    yt_path = dirs["export"] / "chapters_youtube.txt"
    yt_path.write_text(yt + "\n", encoding="utf-8", newline="\n")
    C.log(f"{TAG} главы ({len(chapters)}) → {C.rel(chap_path)} и {C.rel(yt_path)}:")
    for c in chapters:
        C.log(f"{TAG}   {mmss(c['start_s'])}  {c['title']}  ({c['length_s']:.0f} с)")

    emit_apply_lua(episode, dirs, srt_path, chapters)
    C.log(f"{TAG} дальше: в Resolve (проект открыт) → Workspace → Scripts → Utility → "
          f"vovs_subs_{episode} (жёлтые маркеры глав + импорт субтитров, проект сохранится сам)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
