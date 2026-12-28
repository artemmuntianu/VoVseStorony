# Импорт в DaVinci Resolve — test_smoke

1. Resolve → **File → Import → Timeline…** (или перетащи `test_smoke.fcpxml` в Media Pool).
   Если Resolve спросит версию FCPXML — выбирай **1.9**.
2. Появится проект **test_smoke — rough cut**: таймлайн 30.000 fps,
   4 клип(ов), длительность **0:29.57**
   (исходно 0:34.23, удалено 4.67 с /
   13.6 %).
3. Исходники линкуются по абсолютным путям `media/raw/...` (URI percent-encoded, кириллица поддержана).
   Если Resolve переспросит путь — укажи корень `D:\Work\ВоВсеСтороны`.
4. **B-roll маркеры**: 1 шт. внутри клипов (дубль — `markers.csv`).
   Полный список сцен и причин резов — `../plan/edit-plan.md`.
5. **Звук**: цель −14 LUFS, true peak ≤ −1.5 dBTP; на склейках Resolve сам ставит
   1-кадровый аудиокроссфейд (в плане заложены микрофейды 4 мс).
6. **Субтитры**: `test_smoke.srt` (6 реплик) — загрузить в YouTube Studio.
7. Проверка после импорта: длительность таймлайна должна быть **0:29.57**;
   если отличается — смотри `manifest.json → verify.problems`.

8. **Пуш-ин на b-roll**: 1 сегмент(ов) с `adjust-transform scale="1.06"` — уже внутри FCPXML (если Resolve не понял — FX → Transform вручную или `fx.video.broll_zoom.enabled=false`).
9. **Музыкальная подложка** (трек `carefree-sunbeams-dope-cat-main-version-46823-02-30.mp3`, gain -18.0 дБ, дакинг под речь −7.0 дБ, петля ×1): `test_smoke_music_bed.wav` → на аудиодорожку **A2**, с 0:00 таймлайна.
10. **SFX-дорожка** (2 шт.: whoosh на смене сцены, pop на старте, ручные акценты из `fx.json`): `test_smoke_sfx.wav` → на **A3**, с 0:00. Таймкоды — `export/fx.json`.

## Громкость исходников (для сведения в Resolve)

| клип | LUFS (I) | true peak, dBFS |
|---|---:|---:|
| smoke_01.mp4 | -27.5 | -8.5 |
| smoke_02.mp4 | -16.3 | -9.1 |

Разброс между клипами: **11.2 dB** (в FCPXML громкость не задаётся). Цель микса: −14 LUFS, true peak ≤ −1.5 dBTP — выровняйте гейном клипов в Resolve до общего уровня, иначе b-roll будет звучать заметно тише/громче речи.
