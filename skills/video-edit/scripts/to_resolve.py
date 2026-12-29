#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Нативный проект DaVinci Resolve (.drp) через скриптовый API.

Зачем: FCPXML — «чертёж» (детерминированный, проверяемый, работает без Resolve), но он не умеет
переходы, анимацию титров, кейфреймы трансформа и нативные уровни. `.drp` — родной формат Resolve,
и собрать его можно только скриптовым API (сам `.drp` — zip с внутренней базой проекта, руками его
не пишут). Этот скрипт — «нативный экспортёр»: строит проект из `export/manifest.json` и выгружает `.drp`.

Что делает:
  1. Подключается к запущенному Resolve (или запускает его, если `resolve.auto_launch`).
  2. Создаёт/переоткрывает проект `<episode><project_suffix>`, ставит fps и разрешение таймлайна.
  3. Импортирует исходники, карточки, финальную картинку и FX-вавы (музыка/эмбиент/SFX) в Media Pool.
  4. Собирает таймлайн из сегментов манифеста: V1 — видео (`src`/`insert`/`still`), A2..A4 — FX-подложки.
  5. Ставит маркеры b-roll и растворения (`Cross Dissolve`) на сменах сцены.
  6. Экспортирует `media/resolve/<episode>.drp` + отчёт `export/resolve.json`.

CLI:
  python skills/video-edit/scripts/to_resolve.py <episode> [--no-transitions] [--dry-run]
         [--project-name NAME] [--timeout 180]

Коды возврата: 0 — ок; 2 — Resolve не запущен/недоступен скриптовый API; 1 — ошибка сборки.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

DEFAULTS = {
    "enabled": True,
    "exe": "D:/Program Files/Blackmagic Design/DaVinci Resolve/Resolve.exe",
    "script_api": "C:/ProgramData/Blackmagic Design/DaVinci Resolve/Support/Developer/Scripting",
    "script_lib": "D:/Program Files/Blackmagic Design/DaVinci Resolve/fusionscript.dll",
    "project_suffix": " — modern cut",
    "transition": {"enabled": True, "type": "Cross Dissolve", "category": "simple",
                   "duration_frames": 12, "min_item_frames": 24, "max_count": 16},
    "markers": True,
    "auto_launch": True,
    "timeout_s": 240,
}


LUA_BODY = r'''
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
  if bmd and bmd.writestring then pcall(bmd.writestring, LOG, text) end
end

local okAll, errAll = pcall(function()

local r = resolve or (bmd and bmd.scriptapp and bmd.scriptapp("Resolve"))
if not r then log("[vovs] resolve недоступен — запускай скрипт изнутри Resolve") return end
local pm = r:GetProjectManager()
if not pm then log("[vovs] нет ProjectManager") return end
local proj = pm:LoadProject(PROJECT)
local created = false
if not proj then proj = pm:CreateProject(PROJECT); created = true end
if not proj then log("[vovs] не удалось открыть/создать проект " .. PROJECT) return end
log("[vovs] проект " .. proj:GetName() .. (created and " (создан)" or " (переоткрыт)"))
proj:SetSetting("timelineFrameRate", FPS)
proj:SetSetting("timelinePlaybackFrameRate", FPS)
proj:SetSetting("timelineResolutionWidth", "3840")
proj:SetSetting("timelineResolutionHeight", "2160")

local mp = proj:GetMediaPool()
local paths = {}
for _, s in ipairs(SEGMENTS) do paths[#paths + 1] = s.item end
for _, b in ipairs(BEDS) do paths[#paths + 1] = b.path end
local imported = mp:ImportMedia(paths) or {}
local byPath = {}
for _, it in ipairs(imported) do
  local p = it:GetMediaFilePath()
  if p then byPath[p:gsub("\\", "/")] = it end
end
log(string.format("[vovs] медиа в Media Pool: %d из %d", #imported, #paths))

for i = (proj:GetTimelineCount() or 0), 1, -1 do
  local t = proj:GetTimelineByIndex(i)
  if t and t:GetName() == TIMELINE then mp:DeleteTimelines({t}) end
end
local tl = mp:CreateEmptyTimeline(TIMELINE)
if not tl then log("[vovs] не удалось создать таймлайн") return end
proj:SetCurrentTimeline(tl)
pcall(function() tl:SetStartTimecode("00:00:00:00") end)

local items = {}
local added = 0
for i, s in ipairs(SEGMENTS) do
  local it = byPath[s.item]
  if it then
    local got = mp:AppendToTimeline({{mediaPoolItem=it, startFrame=s.a, endFrame=s.b,
                                     recordFrame=s.rec, trackIndex=1, mediaType=1}})
    if got and got[1] then items[i] = got[1]; added = added + 1 end
  else
    log("[vovs] нет в Media Pool: " .. tostring(s.item))
  end
end
log(string.format("[vovs] клипов: %d/%d", added, #SEGMENTS))

for _, b in ipairs(BEDS) do
  local it = byPath[b.path]
  if it then
    mp:AppendToTimeline({{mediaPoolItem=it, startFrame=0, endFrame=b.frames - 1,
                         recordFrame=0, trackIndex=b.track, mediaType=2}})
  end
end

local mk = 0
for _, m in ipairs(MARKERS) do
  if tl:AddMarker(m.frame, "Blue", m.name, m.note, m.dur) then mk = mk + 1 end
end
log(string.format("[vovs] маркеров: %d/%d", mk, #MARKERS))

local trn = 0
for _, t in ipairs(TRANSITIONS) do
  local item = items[t.index]
  if item then
    local got = item:AddTransition({type="Cross Dissolve", category="simple",
                                    position="end", alignment="center", duration=t.duration})
    if got then trn = trn + 1 end
  end
end
log(string.format("[vovs] растворений: %d/%d", trn, #TRANSITIONS))

local ok = pm:ExportProject(proj:GetName(), DRP)
log(string.format("[vovs] ExportProject -> %s | %s", tostring(ok), DRP))
end)
if not okAll then log("[vovs] ОШИБКА: " .. tostring(errAll)) end
'''


def resolve_cfg(cfg: dict) -> dict:
    out = dict(DEFAULTS)
    out.update(cfg.get("resolve") or {})
    tr = dict(DEFAULTS["transition"])
    tr.update((cfg.get("resolve") or {}).get("transition") or {})
    out["transition"] = tr
    return out


def connect(rcfg: dict, log, timeout_s: float) -> object | None:
    """Подключение к Resolve через скриптовый модуль. None — если API недоступен."""
    os.environ.setdefault("RESOLVE_SCRIPT_API", str(rcfg["script_api"]))
    os.environ.setdefault("RESOLVE_SCRIPT_LIB", str(rcfg["script_lib"]))
    # fusionscript.dll тянет зависимые DLL из папки Resolve — без add_dll_directory
    # Windows отвечает «The specified module could not be found»
    if sys.platform.startswith("win") and hasattr(os, "add_dll_directory"):
        for d in {str(Path(str(rcfg["script_lib"])).parent), str(Path(str(rcfg["exe"])).parent)}:
            try:
                os.add_dll_directory(d)
            except Exception:  # noqa: BLE001
                pass
    mod_dir = str(Path(str(rcfg["script_api"])) / "Modules")
    if mod_dir not in sys.path:
        sys.path.append(mod_dir)
    try:
        import DaVinciResolveScript as dvr  # type: ignore  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        log(f"[resolve] ⚠️ не импортируется DaVinciResolveScript: {type(exc).__name__}: {exc}")
        return None
    res = dvr.scriptapp("Resolve")
    if res is not None:
        return res
    if not rcfg.get("auto_launch", True):
        return None
    exe = Path(str(rcfg["exe"]))
    if not exe.exists():
        log(f"[resolve] ⚠️ Resolve.exe не найден: {exe}")
        return None
    log(f"[resolve] Resolve не запущен — стартую {exe.name} (ожидание до {timeout_s:.0f} с)")
    subprocess.Popen([str(exe)])
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        time.sleep(5)
        res = dvr.scriptapp("Resolve")
        if res is not None:
            log(f"[resolve] подключился через {time.time() - t0:.0f} с")
            return res
    return None


def ensure_project(res, name: str, fps: str, log):
    """Проект с именем name (создаём или переоткрываем) + настройки fps/разрешения таймлайна."""
    pm = res.GetProjectManager()
    existing = [p for p in (pm.GetProjectListInCurrentFolder() or []) if p == name]
    proj = pm.LoadProject(name) if existing else pm.CreateProject(name)
    if proj is None:
        raise RuntimeError(f"не удалось открыть/создать проект {name!r}")
    for key, val in (("timelineFrameRate", fps), ("timelinePlaybackFrameRate", fps),
                     ("timelineResolutionWidth", "3840"), ("timelineResolutionHeight", "2160")):
        try:
            proj.SetSetting(key, val)
        except Exception:  # noqa: BLE001
            pass
    log(f"[resolve] проект: {name} ({'переоткрыт' if existing else 'создан'})")
    return proj, pm


def import_media(proj, paths: list[Path], log) -> dict:
    """Импорт файлов в Media Pool → {abs_path: MediaPoolItem}."""
    mp = proj.GetMediaPool()
    items = mp.ImportMedia([str(p) for p in paths]) or []
    out: dict[str, object] = {}
    for p in paths:
        for it in items:
            try:
                if Path(it.GetMediaFilePath()).resolve() == p.resolve():
                    out[str(p)] = it
                    break
            except Exception:  # noqa: BLE001
                continue
    missing = [p.name for p in paths if str(p) not in out]
    if missing:
        log(f"[resolve] ⚠️ не импортированы: {missing}")
    log(f"[resolve] медиа: {len(out)}/{len(paths)}")
    return out


def prepare_timeline(proj, name: str, log):
    """Пустой таймлайн с именем name (старый с тем же именем удаляем), старт 00:00:00:00."""
    mp = proj.GetMediaPool()
    try:
        old = [proj.GetTimelineByIndex(i + 1) for i in range(proj.GetTimelineCount())]
    except Exception:  # noqa: BLE001
        old = []
    for tl in old:
        if tl is not None and tl.GetName() == name:
            mp.DeleteTimelines([tl])
            log(f"[resolve] старый таймлайн {name!r} удалён")
    tl = mp.CreateEmptyTimeline(name)
    if tl is None:
        raise RuntimeError(f"не удалось создать таймлайн {name!r}")
    proj.SetCurrentTimeline(tl)
    try:
        tl.SetStartTimecode("00:00:00:00")
    except Exception:  # noqa: BLE001
        pass
    return tl


def append_segments(mp, media: dict, manifest: dict, log) -> tuple[list, int]:
    """Сегменты манифеста → V1 таймлайна. Возвращает (список TimelineItem, число ошибок)."""
    assets = {a["key"]: a for a in (manifest.get("assets") or [])}
    appended: list = []
    errors = 0
    for i, seg in enumerate(manifest.get("segments") or []):
        key = seg["key"]
        a = assets.get(key) or {}
        item = media.get(str(a.get("abs_path") or ""))
        if item is None:
            log(f"[resolve] ⚠️ сегмент {i} ({key}): нет в Media Pool ({a.get('name')})")
            errors += 1
            continue
        frames = max(1, int(seg.get("frames") or 1))
        rec = int(seg.get("tl_start_frames") or 0)
        still = (a.get("kind") == "still")
        src_in = 0 if still else int(seg.get("src_in_frames") or 0)
        info = {"mediaPoolItem": item, "startFrame": src_in, "endFrame": src_in + frames - 1,
                "recordFrame": rec, "trackIndex": 1, "mediaType": 1}
        got = mp.AppendToTimeline([info]) or []
        if not got:
            log(f"[resolve] ⚠️ сегмент {i} ({key}) не добавлен")
            errors += 1
            continue
        appended.append(got[0])
    return appended, errors


def append_beds(mp, media: dict, manifest: dict, log) -> list[dict]:
    """FX-подложки (музыка A2, эмбиент A3, SFX A4) — с 0-го кадра на всю длину таймлайна."""
    fx_audio = ((manifest.get("fx") or {}).get("audio") or {})
    total = int((manifest.get("fcpxml") or {}).get("duration_frames") or 0)
    out: list[dict] = []
    for name, track in (("music", 2), ("ambience", 3), ("sfx", 4)):
        info = fx_audio.get(name) or {}
        f = info.get("file")
        if not f or total <= 0:
            continue
        p = C.ROOT / str(f)
        item = media.get(str(p))
        if item is None:
            log(f"[resolve] ⚠️ подложка {name}: {p.name} не в Media Pool")
            continue
        got = mp.AppendToTimeline([{"mediaPoolItem": item, "startFrame": 0, "endFrame": total - 1,
                                    "recordFrame": 0, "trackIndex": track, "mediaType": 2}]) or []
        if got:
            out.append({"name": name, "track": track, "file": str(f), "ok": True})
        else:
            log(f"[resolve] ⚠️ подложка {name} не добавлена")
            out.append({"name": name, "track": track, "file": str(f), "ok": False})
    return out


def add_markers(tl, manifest: dict, log) -> int:
    """Маркеры b-roll (абсолютные кадры таймлайна)."""
    n = 0
    for m in (manifest.get("markers") or []):
        try:
            ok = tl.AddMarker(int(m["timeline_frames"]), "Blue", f"B-roll {m.get('broll_id', '')}".strip(),
                              str(m.get("value") or ""), int(m.get("duration_frames") or 1), None)
            n += 1 if ok else 0
        except Exception as exc:  # noqa: BLE001
            log(f"[resolve] ⚠️ маркер {m.get('broll_id')}: {exc}")
    log(f"[resolve] маркеров: {n}/{len(manifest.get('markers') or [])}")
    return n


def add_transitions(appended: list, manifest: dict, rcfg: dict, log) -> int:
    """Растворения на сменах сцены (между соседними видео-сегментами разных клипов)."""
    tr = rcfg.get("transition") or {}
    if not tr.get("enabled", True):
        return 0
    segs = manifest.get("segments") or []
    assets = {a["key"]: a for a in (manifest.get("assets") or [])}
    made = 0
    for i in range(len(segs) - 1):
        if made >= int(tr.get("max_count", 16)):
            break
        a, b = segs[i], segs[i + 1]
        if a["key"] == b["key"]:
            continue
        ka, kb = (assets.get(a["key"]) or {}).get("kind"), (assets.get(b["key"]) or {}).get("kind")
        if ka == "still" and kb == "still":
            continue
        if int(a.get("frames") or 0) < int(tr.get("min_item_frames", 24)):
            continue
        if int(b.get("frames") or 0) < int(tr.get("min_item_frames", 24)):
            continue
        item = appended[i] if i < len(appended) else None
        if item is None:
            continue
        try:
            got = item.AddTransition({"type": tr.get("type", "Cross Dissolve"),
                                      "category": tr.get("category", "simple"),
                                      "position": "end", "alignment": "center",
                                      "duration": int(tr.get("duration_frames", 12))})
        except Exception as exc:  # noqa: BLE001
            log(f"[resolve] ⚠️ переход {i}: {exc}")
            continue
        if got:
            made += 1
    log(f"[resolve] растворений: {made}")
    return made


def _lua_body() -> str:
    """Тело Lua-скрипта сборки из шаблона (skills/video-edit/templates/resolve_build.lua)."""
    tmpl = Path(C.SCRIPTS_DIR).parent / "templates" / "resolve_build.lua"
    if tmpl.exists():
        return tmpl.read_text(encoding="utf-8")
    return LUA_BODY


def _lua(s: str) -> str:
    """Строка для Lua-литерала (обратные слэши, кавычки, переводы строк)."""
    return (str(s).replace("\\", "/").replace('"', '\\"')
            .replace("\n", "\\n").replace("\r", ""))


def transition_candidates(manifest: dict, rcfg: dict) -> list[dict]:
    """Смены сцены (по индексу сегмента) — куда ставить Cross Dissolve.

    Учитываем «хендлы»: у исходящего куска должен быть запас исходника после его конца,
    у входящего — до его начала (иначе Resolve переход не поставит)."""
    tr = rcfg.get("transition") or {}
    out: list[dict] = []
    if not tr.get("enabled", True):
        return out
    segs = manifest.get("segments") or []
    assets = {a["key"]: a for a in (manifest.get("assets") or [])}
    fps = float((manifest.get("fcpxml") or {}).get("fps") or 29.97)
    dur_f = int(tr.get("duration_frames", 12))
    need = max(1, dur_f // 2 + 1)

    def handles(seg: dict) -> tuple[int, int]:
        a = assets.get(seg["key"]) or {}
        if (a.get("kind") or "source") == "still":
            return 0, 0
        total = int(round(float(a.get("duration") or 0.0) * fps))
        src_in = int(seg.get("src_in_frames") or 0)
        frames = int(seg.get("frames") or 0)
        return src_in, max(0, total - (src_in + frames))

    for i in range(len(segs) - 1):
        if len(out) >= int(tr.get("max_count", 16)):
            break
        a, b = segs[i], segs[i + 1]
        if a["key"] == b["key"]:
            continue
        ka, kb = (assets.get(a["key"]) or {}).get("kind"), (assets.get(b["key"]) or {}).get("kind")
        if ka == "still" and kb == "still":
            continue
        if int(a.get("frames") or 0) < int(tr.get("min_item_frames", 24)):
            continue
        if int(b.get("frames") or 0) < int(tr.get("min_item_frames", 24)):
            continue
        _, out_h = handles(a)  # хендл ПОСЛЕ конца исходящего куска
        in_h, _ = handles(b)   # хендл ДО начала входящего куска
        if out_h < need and (ka or "source") != "still":
            continue
        if in_h < need and (kb or "source") != "still":
            continue
        out.append({"index": i + 1, "duration": dur_f})
    return out


STILL_PAD_FRAMES = 15  # хендл (0.5 с) до и после стоп-кадра: без него Resolve не ставит растворение


def still_to_mp4(still: Path, frames: int, fps: float, cards_dir: Path, log=None) -> Path | None:
    """mp4-дубль стоп-кадра нужной длины + хендлы по краям (для Resolve).

    Зачем: скриптовый `ImportMedia` не берёт PNG, а картинку (JPEG/PNG) Resolve кладёт
    на таймлайн «стандартной длительностью проекта» (5 с) — длительность куска теряется.
    Плюс `AddTransition` требует запас исходника с обеих сторон склейки, поэтому дубль
    длиннее куска на `2 * STILL_PAD_FRAMES` (кусок берётся с `src_in = STILL_PAD_FRAMES`).
    """
    if not still.exists() or frames <= 0 or fps <= 0:
        return None
    cards_dir.mkdir(parents=True, exist_ok=True)
    mp4 = cards_dir / (still.stem + "_resolve.mp4")
    try:
        if (mp4.exists() and mp4.stat().st_size > 20000
                and mp4.stat().st_mtime >= still.stat().st_mtime):
            return mp4
    except OSError:
        pass
    total_s = (frames + 2 * STILL_PAD_FRAMES) / fps
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-loop", "1", "-t", f"{total_s + 0.2:.3f}", "-i", str(still),
           "-r", "30000/1001", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-pix_fmt", "yuv420p", "-an", str(mp4)]
    cp = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if cp.returncode != 0 or not mp4.exists():
        if log:
            log(f"[resolve] ⚠️ не сделал mp4-дубль для {still.name}: "
                f"{(cp.stderr or '').strip()[:200]}")
        return None
    if log:
        log(f"[resolve] стоп-кадр {still.name} → mp4-дубль {C.rel(mp4)} "
            f"({frames} кадров + хендлы {STILL_PAD_FRAMES}×2)")
    return mp4


def emit_lua(episode: str, manifest: dict, dirs: dict, rcfg: dict) -> Path:
    """Самодостаточный Lua-скрипт для запуска ВНУТРИ Resolve (Workspace → Scripts или Console).

    Внешний скриптовый API в бесплатной версии Resolve закрыт (`scriptapp` → nil), поэтому нативный
    проект собирает внутренний скрипт: он видит глобальный `resolve` и повторяет сборку to_resolve.py
    (медиа → таймлайн → подложки → маркеры → растворения → `.drp`).
    """
    assets = {a["key"]: a for a in (manifest.get("assets") or [])}
    segs = manifest.get("segments") or []
    total = int((manifest.get("fcpxml") or {}).get("duration_frames") or 0)
    fps_float = float((manifest.get("fcpxml") or {}).get("fps") or 29.97)
    fps = fps_to_setting((manifest.get("fcpxml") or {}).get("fps_frac") or "")
    pname = safe_project_name(episode + str(rcfg.get("project_suffix") or ""))
    drp = C.ROOT / "media" / "resolve" / f"{episode}.drp"
    drp_alt = Path("C:/Temp/vovs_build") / f"{episode}.drp"
    log_path = Path(dirs["export"]) / "resolve_lua.log"
    for d in (drp.parent, drp_alt.parent):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception:  # noqa: BLE001
            pass

    mk_ranges = [(int(m["timeline_frames"]),
                  int(m["timeline_frames"]) + int(m.get("duration_frames") or 0))
                 for m in (manifest.get("markers") or [])]
    seg_lua = []
    for s in segs:
        a = assets.get(s["key"]) or {}
        still = a.get("kind") == "still"
        path = a.get("abs_path") or ""
        mp4 = a.get("mp4_abs_path")
        frames = max(1, int(s.get("frames") or 1))
        src_in = 0 if still else int(s.get("src_in_frames") or 0)
        if still:
            # картинки (карточки фактов, финальный логотип) идут в Resolve только mp4-дублями:
            # PNG/JPEG скриптовый ImportMedia не берёт, а картинка получает «стандартную
            # длительность проекта» вместо нашей; дубль длиннее куска на 2 хендла —
            # только тогда Resolve ставит растворение на входе/выходе карточки
            src = Path(path)
            if not src.exists() and mp4 and Path(str(mp4)).exists():
                src = Path(str(mp4))
            twin = still_to_mp4(src, frames, fps_float,
                                Path(dirs["export"]).parent / "cards", C.log)
            if twin:
                path = str(twin)
                src_in = STILL_PAD_FRAMES
        rec = int(s.get("tl_start_frames") or 0)
        br = 1 if any(a0 <= rec < b0 for a0, b0 in mk_ranges) else 0
        seg_lua.append('  {item="%s", a=%d, b=%d, rec=%d, br=%d},' % (
            _lua(path), src_in, src_in + frames - 1, rec, br))

    beds_lua = []
    fx_audio = ((manifest.get("fx") or {}).get("audio") or {})
    audio_tracks = 0  # сколько ДОП. аудиодорожек создать: A2..; пустых дорожек в таймлайне не держим
    for name in ("music", "ambience", "sfx"):
        f = (fx_audio.get(name) or {}).get("file")
        if f and total > 0:
            audio_tracks += 1
            beds_lua.append('  {path="%s", track=%d, frames=%d},'
                            % (_lua(C.ROOT / str(f)), audio_tracks + 1, total))

    mk_lua = []
    for m in (manifest.get("markers") or []):
        mk_lua.append('  {frame=%d, dur=%d, name="%s", note="%s"},' % (
            int(m["timeline_frames"]), int(m.get("duration_frames") or 1),
            _lua(("B-roll " + str(m.get("broll_id") or "")).strip()), _lua(m.get("value") or "")))

    tr_lua = ['  {index=%d, duration=%d},' % (t["index"], t["duration"])
              for t in transition_candidates(manifest, rcfg)]

    ov_lua = []
    for ov in (manifest.get("overlays") or []):
        a = assets.get(ov.get("key") or "") or {}
        png = Path(str(a.get("abs_path") or ""))
        mov = png.with_name(png.stem + "_alpha.mov")
        if not mov.exists():
            C.log(f"[resolve] ⚠️ оверлей {ov.get('id')}: нет {mov.name} — пропуск "
                  f"(перезапусти make_cards.py)")
            continue
        ov_lua.append('  {item="%s", rec=%d, frames=%d},' % (
            _lua(mov), int(ov.get("start_frames") or 0), max(1, int(ov.get("frames") or 1))))
    video_tracks = 1 if ov_lua else 0

    head = (
        f"-- vovs build: {episode}\n"
        f"-- Автосгенерировано skills/video-edit/scripts/to_resolve.py ({C.now_iso()})\n"
        f"-- Запуск: DaVinci Resolve -> Workspace -> Scripts -> Utility -> vovs_build_<episode>\n"
        f"-- (в Console Lua нет dofile/io — скрипт рассчитан на запуск из меню Scripts)\n"
        f'local PROJECT = "{_lua(pname)}"\n'
        f'local TIMELINE = "{_lua(episode)}"\n'
        f'local FPS = "{fps}"\n'
        f'local DRP = "{_lua(drp)}"\n'
        f'local DRP_ALT = "{_lua(drp_alt)}"\n'
        f'local BC = "{_lua(Path("C:/Temp/vovs_build"))}"\n'
        f'local LOG = "{_lua(log_path)}"\n'
        f'local AUDIO_TRACKS = {audio_tracks}\n'
        f'local VIDEO_TRACKS = {video_tracks}\n'
        "local SEGMENTS = {\n" + "\n".join(seg_lua) + "\n}\n"
        "local BEDS = {\n" + "\n".join(beds_lua) + "\n}\n"
        "local OVERLAYS = {\n" + "\n".join(ov_lua) + "\n}\n"
        "local MARKERS = {\n" + "\n".join(mk_lua) + "\n}\n"
        "local TRANSITIONS = {\n" + "\n".join(tr_lua) + "\n}\n"
    )
    lua = head + _lua_body()
    out = Path(dirs["export"]) / "resolve_build.lua"
    out.write_text(lua, encoding="utf-8", newline="\n")
    try:  # копия в меню Resolve (Workspace → Scripts → Utility → vovs_build_<episode>)
        menu = (Path(os.environ.get("APPDATA", "")) / "Blackmagic Design" / "DaVinci Resolve"
                / "Support" / "Fusion" / "Scripts" / "Utility")
        menu.mkdir(parents=True, exist_ok=True)
        dest = menu / f"vovs_build_{episode}.lua"
        dest.write_text(lua, encoding="utf-8", newline="\n")
        C.log(f"[resolve] Lua для меню Resolve: {dest}")
    except Exception as exc:  # noqa: BLE001
        C.log(f"[resolve] ⚠️ не скопировал в меню Resolve: {exc}")
    C.log(f"[resolve] Lua-скрипт сборки: {C.rel(out)} ({out.stat().st_size // 1024} КБ)")
    return out


def collect_media_paths(manifest: dict) -> list[Path]:
    """Все файлы, которые нужны таймлайну: ассеты (исходники/карточки/бренд) + FX-вавы."""
    paths: list[Path] = []
    for a in (manifest.get("assets") or []):
        p = Path(str(a.get("abs_path") or ""))
        if str(a.get("abs_path") or "") and p.exists() and p not in paths:
            paths.append(p)
    fx_audio = ((manifest.get("fx") or {}).get("audio") or {})
    for name in ("music", "ambience", "sfx"):
        f = (fx_audio.get(name) or {}).get("file")
        if f:
            p = C.ROOT / str(f)
            if p.exists() and p not in paths:
                paths.append(p)
    return paths


def fps_to_setting(frac: str, fallback: float = 29.97) -> str:
    """'30000/1001' → '29.97' (значение для project.SetSetting('timelineFrameRate'))."""
    try:
        if "/" in str(frac):
            a, b = str(frac).split("/", 1)
            v = float(a) / float(b)
        else:
            v = float(frac)
    except Exception:  # noqa: BLE001
        v = fallback
    return f"{v:.3f}".rstrip("0").rstrip(".")


def safe_project_name(name: str) -> str:
    bad = '\\/:*?"<>|'
    return "".join(ch for ch in name if ch not in bad).strip()


def main() -> int:
    C.setup_stdout()
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = argv[0]
    no_tr = "--no-transitions" in argv
    dry = "--dry-run" in argv
    timeout = None
    project_name = None
    for i, a in enumerate(argv):
        if a == "--timeout" and i + 1 < len(argv):
            timeout = float(argv[i + 1])
        if a == "--project-name" and i + 1 < len(argv):
            project_name = argv[i + 1]

    cfg = C.load_config()
    rcfg = resolve_cfg(cfg)
    if not rcfg.get("enabled", True):
        C.log("[resolve] выключено в конфиге (resolve.enabled=false) — пропуск")
        return 0
    dirs = C.episode_dirs(episode)
    man_path = dirs["export"] / "manifest.json"
    if not man_path.exists():
        raise SystemExit(f"[resolve] нет {C.rel(man_path)} — сначала шаг export (to_fcpxml.py)")
    manifest = C.read_json(man_path, {}) or {}
    segs = manifest.get("segments") or []
    if not segs:
        raise SystemExit("[resolve] в manifest.json нет segments")
    paths = collect_media_paths(manifest)
    fps = fps_to_setting((manifest.get("fcpxml") or {}).get("fps_frac") or "")
    pname = safe_project_name(project_name or (episode + str(rcfg.get("project_suffix") or "")))
    tname = episode
    tl_frames = int((manifest.get("fcpxml") or {}).get("duration_frames") or 0)

    C.log(f"[resolve] проект {pname!r} / таймлайн {tname!r}: сегментов {len(segs)}, медиа {len(paths)}, "
          f"fps {fps}, {tl_frames} кадров")
    if dry:
        C.log("[resolve] --dry-run: Resolve не запускаю/не трогаю")
        return 0
    if "--emit-lua" in argv:
        emit_lua(episode, manifest, dirs, rcfg)
        C.log("[resolve] готово: запусти скрипт внутри Resolve — Workspace → Scripts → Utility → "
              "vovs_build_<episode> (в Console Lua нет dofile — только меню Scripts)")
        return 0

    res = connect(rcfg, C.log, float(timeout or rcfg.get("timeout_s", 240)))
    if res is None:
        C.log("[resolve] внешний скриптовый API недоступен (в бесплатной версии Resolve он закрыт) — "
              "генерирую внутренний Lua-скрипт сборки")
        emit_lua(episode, manifest, dirs, rcfg)
        C.log("[resolve] ПАУЗА: запусти сборку внутри Resolve — Workspace → Scripts → Utility → "
              "vovs_build_<episode> (Resolve должен быть перезапущен после генерации). "
              ".drp появится в media/resolve/.")
        return 2

    proj, pm = ensure_project(res, pname, fps, C.log)
    media = import_media(proj, paths, C.log)
    tl = prepare_timeline(proj, tname, C.log)
    mp = proj.GetMediaPool()
    appended, errors = append_segments(mp, media, manifest, C.log)
    beds = append_beds(mp, media, manifest, C.log)
    nmark = add_markers(tl, manifest, C.log) if rcfg.get("markers", True) else 0
    ntr = 0 if no_tr else add_transitions(appended, manifest, rcfg, C.log)

    ends = None
    try:
        ends = int(tl.GetEndFrame()) - int(tl.GetStartFrame())
    except Exception:  # noqa: BLE001
        pass

    out_dir = C.ROOT / "media" / "resolve"
    out_dir.mkdir(parents=True, exist_ok=True)
    drp = out_dir / f"{episode}.drp"
    ok = bool(pm.ExportProject(proj.GetName(), str(drp)))
    report = {
        "episode": episode, "generated_at": C.now_iso(),
        "project": proj.GetName(), "timeline": tname, "fps": fps,
        "segments_planned": len(segs), "segments_added": len(appended), "errors": errors,
        "markers": nmark, "transitions": ntr, "beds": beds,
        "timeline_frames_expected": tl_frames, "timeline_frames_resolve": ends,
        "drp": {"path": C.rel(drp) if ok else None,
                "size": drp.stat().st_size if drp.exists() else None,
                "sha256": C.sha256_file(drp)[:16] if drp.exists() else None},
        "ok": bool(ok and errors == 0),
    }
    C.write_json(dirs["export"] / "resolve.json", report)
    if ok:
        C.log(f"[resolve] DRP: {C.rel(drp)} ({drp.stat().st_size / (1024 * 1024):.1f} МБ), "
              f"клипов {len(appended)}/{len(segs)}, маркеров {nmark}, растворений {ntr}, "
              f"кадров {ends} (ожидалось {tl_frames})")
    else:
        C.log("[resolve] ⚠️ ExportProject вернул false — DRP не записан")
    if ends and tl_frames and abs(ends - tl_frames) > 2:
        C.log(f"[resolve] ⚠️ длительность в Resolve {ends} кадров != манифест {tl_frames} "
              f"(переходы/стиллы могли сдвинуть; проверь таймлайн глазами)")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

