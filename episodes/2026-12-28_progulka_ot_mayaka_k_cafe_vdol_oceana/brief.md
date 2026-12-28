---
episode: 2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana
title: "Прогулка от маяка к кафе вдоль океана — черновик (Dec 28)"
language: ru
mode: vlog_keep_air
fps: 30
date: 2026-12-28
sources:
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228121339_0034_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228121604_0035_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228122314_0036_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228122426_0037_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228123304_0038_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228123707_0039_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228123807_0040_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228123911_0041_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228124437_0042_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228125101_0043_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228130649_0044_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228130923_0045_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228131307_0046_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228133653_0047_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228133709_0048_D.MP4
  - media/raw/2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana/DJI_20261228133738_0049_D.MP4
---

# Brief выпуска — 2026-12-28_progulka_ot_mayaka_k_cafe_vdol_oceana

## Цель и идея
Прогулка от маяка к кафе вдоль океана (DJI, 4K 29.97 fps, 16 клипов, ~28.5 мин исходника).
Спокойный лайфстайл-влог: атмосфера побережья, дорога, виды, заход в кафе.

## Что в исходниках
- 16 клипов `DJI_20261228*` (0034–0049), 3840×2160, HEVC, 29.97 fps, суммарно ~1710 с.
- Длительности: 0034 — 9.3 с, 0035 — 29.0 с, 0036 — 49.5 с, 0037 — 311.9 с, 0038 — 106.5 с,
  0039 — 9.0 с, 0040 — 37.6 с, 0041 — 237.9 с, 0042 — 253.7 с, 0043 — 456.8 с, 0044 — 29.7 с,
  0045 — 44.6 с, 0046 — 111.6 с, 0047 — 4.5 с, 0048 — 3.8 с, 0049 — 4.5 с.
- Разбор по кадрам (что в кадре, где речь, где b-roll) — заполняется после прокси и расшифровки.

## Логика монтажа
- Режим по умолчанию `vlog_keep_air`: паузы < 0.8 с не режем, буфер 300 мс, удалено ≤ 35 %.
- Клипы без речи → `broll_candidate` (маркеры в FCPXML), не режутся.

## Что не трогать (must-keep)
- Ключевые виды/атмосферные кадры (маяк, океан, финальный кадр у кафе) — уточняется по контактным листам.

## Что резать (must-cut)
- Дубли, оговорки, «э-э/эм», техбрак, затянутые паузы > 0.8 с.

## Музыка / настроение
- Подложка по умолчанию из `tooling/pipeline.config.json → fx.audio.music.track`
  (`media/music/carefree-sunbeams-dope-cat-main-version-46823-02-30.mp3`), дакинг под речь −7 дБ.

## Прочее
- Черновик нужен в низком качестве (720p, H.264) — для отсмотра перед Resolve.
