#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Прямая правка таймлайна в .drp (проект DaVinci Resolve) — без FCPXML и без Resolve-скриптов.

.drp — это zip: `project.xml`, `MediaPool/Master/MpFolder.xml`, `SeqContainer/<uuid>.xml`, `Gallery.xml`.
Таймлайн лежит в SeqContainer: `<VideoTrackVec>`/`<AudioTrackVec>` → дорожки (`Sm2TiTrack`) → `<Items>` →
`<Element>` → `<Sm2TiVideoClip|Sm2TiAudioClip|Sm2TiTransition>` с полями `Name`, `Start`, `Duration`, `In`.

Главное, что нужно знать (выяснено разбором и сверкой с манифестом):
  * `Start`/`Duration` — кадры таймлайна (0 = начало таймлайна);
  * `<In>N|HEX</In>` — точка входа в источнике: N — целая часть кадра, HEX — 8 байт little-endian double
    с ДРОБНОЙ частью (у обычных кусков там ~1e-10, т.е. ровно N кадров; у куска с «856» пишется
    855|0.99999994). Пустой `<In/>` = вход с нулевого кадра;
  * `MediaStartTime` — стартовый ТАЙМКОД ФАЙЛА (одинаков для всех кусков клипа), а не точка входа;
  * переходы (`Sm2TiTransition`) — отдельные элементы с `Start`/`Duration`, лежат вперемешку с кусками.

Что умеет:
  list                      — показать дорожки/куски (кадры, секунды, in-point, файл)
  cut --from T --to T       — вырезать отрезок таймлайна (ripple): куски обрезаются/удаляются, кусок,
                              попавший под рез серединой, режется на два (клон с новым DbId),
                              пересекающиеся переходы снимаются, всё правее сдвигается влево
  selftest                  — round-trip: чтение → запись → сверка XML байт-в-байт и инварианты реза

CLI:
  python skills/video-edit/scripts/drp_edit.py <episode> list
  python skills/video-edit/scripts/drp_edit.py <episode> cut --from 12:31.2 --to 12:48.0 [--out PATH] [--dry-run]
  python skills/video-edit/scripts/drp_edit.py <episode> selftest

Безопасность: перед записью в исходный .drp делается `.bak`; пишем только в media/resolve/<id>.drp
(или в --out). Медиа не трогаем.
"""
from __future__ import annotations

import copy
import re
import shutil
import struct
import sys
import uuid
import zipfile
from pathlib import Path

import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

TAG = "[drp]"
CLIP_TAGS = ("Sm2TiVideoClip", "Sm2TiAudioClip")


def parse_time(s: str) -> float:
    """'12:31.2' | '1:02:03' | '751.2' → секунды."""
    s = str(s).strip()
    if ":" in s:
        total = 0.0
        for p in s.split(":"):
            total = total * 60 + float(p)
        return total
    return float(s)


def _frac_to_hex(frac: float) -> str:
    return struct.pack("<d", float(frac)).hex()


def _hex_to_frac(h: str) -> float:
    b = bytes.fromhex(h)
    return struct.unpack("<d", b)[0] if len(b) == 8 else 0.0


def _set_num(el: ET.Element, tag: str, value: int) -> None:
    node = el.find(tag)
    if node is None:
        node = ET.SubElement(el, tag)
    node.text = str(int(value))


class Item:
    __slots__ = ("wrap", "el", "track_type", "track_idx", "tag", "dbid")

    def __init__(self, wrap, el, track_type, track_idx):
        self.wrap, self.el = wrap, el
        self.track_type, self.track_idx = track_type, track_idx
        self.tag = el.tag
        self.dbid = el.get("DbId") or ""

    @property
    def name(self) -> str:
        return (self.el.findtext("Name") or "").strip()

    @property
    def path(self) -> str:
        return (self.el.findtext("MediaFilePath") or "").strip()

    @property
    def is_clip(self) -> bool:
        return self.tag in CLIP_TAGS

    @property
    def is_transition(self) -> bool:
        return self.tag == "Sm2TiTransition"

    @property
    def start(self) -> int:
        return int(float(self.el.findtext("Start") or 0))

    @start.setter
    def start(self, v: int) -> None:
        _set_num(self.el, "Start", v)

    @property
    def dur(self) -> int:
        return int(float(self.el.findtext("Duration") or 0))

    @dur.setter
    def dur(self, v: int) -> None:
        _set_num(self.el, "Duration", v)

    @property
    def end(self) -> int:
        return self.start + self.dur

    @property
    def in_frames(self) -> float:
        """Точка входа в источнике, кадры (целая + дробная часть)."""
        node = self.el.find("In")
        if node is None or not (node.text or "").strip():
            return 0.0
        txt = node.text.strip()
        if "|" in txt:
            a, b = txt.split("|", 1)
            return float(int(a)) + _hex_to_frac(b.strip())
        return float(txt)

    @in_frames.setter
    def in_frames(self, v: float) -> None:
        node = self.el.find("In")
        if node is None:
            node = ET.SubElement(self.el, "In")
        v = float(v)
        whole = int(v + 1e-6)
        frac = v - whole
        if abs(frac) < 1e-6:
            frac = 0.0
        node.text = None if (whole == 0 and frac == 0.0) else f"{whole}|{_frac_to_hex(frac)}"


class Drp:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.entries: dict[str, bytes] = {}
        self.order: list[str] = []
        with zipfile.ZipFile(self.path) as z:
            for info in z.infolist():
                self.entries[info.filename] = z.read(info.filename)
                self.order.append(info.filename)
        self.seq_name = next(n for n in self.order if n.startswith("SeqContainer/"))
        raw = self.entries[self.seq_name].decode("utf-8", "replace")
        self.header_lines: list[str] = []
        for line in raw.split("\n"):
            if line.lstrip().startswith("<Sm2"):
                break
            self.header_lines.append(line.rstrip("\r"))
        self.root = ET.fromstring(raw)
        self.tracks: list[tuple[str, int, ET.Element]] = []
        for vec, ty in (("VideoTrackVec", "video"), ("AudioTrackVec", "audio")):
            node = self.root.find(vec)
            if node is None:
                continue
            for i, holder in enumerate(node.findall("Element"), start=1):
                tr = holder.find("Sm2TiTrack")
                if tr is not None:
                    self.tracks.append((ty, i, tr))

    def items(self, track_type: str | None = None, track_idx: int | None = None) -> list[Item]:
        out: list[Item] = []
        for ty, i, tr in self.tracks:
            if track_type and ty != track_type:
                continue
            if track_idx and i != track_idx:
                continue
            for holder in tr.findall("Items"):
                for wrap in holder.findall("Element"):
                    if len(wrap):
                        out.append(Item(wrap, wrap[0], ty, i))
        return out

    def total_frames(self) -> int:
        return max((it.end for it in self.items()), default=0)

    def serialize(self) -> str:
        body = ET.tostring(self.root, encoding="unicode")
        body = re.sub(r"\s*/>", "/>", body)              # <In /> → <In/>
        body = body.replace("\r\n", "\n").replace("\n", "\r\n")
        head = "".join(ln + "\r\n" for ln in self.header_lines)
        return head + body

    def save(self, out_path: str | Path | None = None, backup: bool = True) -> Path:
        out_path = Path(out_path) if out_path else self.path
        if backup and out_path.resolve() == self.path.resolve():
            shutil.copy2(out_path, out_path.with_suffix(out_path.suffix + ".bak"))
        self.entries[self.seq_name] = self.serialize().encode("utf-8")
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for name in self.order:
                z.writestr(name, self.entries[name])
        return out_path

    def cut(self, t0: int, t1: int) -> dict:
        """Ripple-удаление отрезка [t0, t1) (кадры таймлайна)."""
        t0, t1 = int(t0), int(t1)
        if t1 <= t0:
            raise SystemExit(f"{TAG} пустой диапазон: {t0}..{t1}")
        delta = t1 - t0
        st = {"trimmed": 0, "removed": 0, "shifted": 0, "split": 0, "transitions": 0}
        for ty, idx, tr in self.tracks:
            for holder in tr.findall("Items"):
                for wrap in list(holder.findall("Element")):
                    if not len(wrap):
                        continue
                    it = Item(wrap, wrap[0], ty, idx)
                    s, e = it.start, it.end
                    if e <= t0:
                        continue
                    if s >= t1:
                        it.start = s - delta
                        st["shifted"] += 1
                        continue
                    if it.is_transition:
                        holder.remove(wrap)
                        st["transitions"] += 1
                        continue
                    if s >= t0 and e <= t1:                 # кусок целиком внутри реза
                        holder.remove(wrap)
                        st["removed"] += 1
                        continue
                    if s < t0 and e <= t1:                   # срезан хвост
                        it.dur = t0 - s
                        st["trimmed"] += 1
                        continue
                    if s >= t0 and e > t1:                   # срезана голова (in-point уезжает)
                        it.in_frames = it.in_frames + (t1 - s)
                        it.start = t0
                        it.dur = e - t1
                        st["trimmed"] += 1
                        continue
                    # рез строго внутри куска → два куска (клон с новыми DbId/GUID)
                    new_wrap = clone_wrap(wrap)
                    clone = Item(new_wrap, new_wrap[0], ty, idx)
                    clone.in_frames = it.in_frames + (t1 - s)
                    clone.start = t0
                    clone.dur = e - t1
                    it.dur = t0 - s
                    kids = list(holder)
                    holder.insert(kids.index(wrap) + 1, new_wrap)
                    st["split"] += 1
                    st["trimmed"] += 1
        return st


GUID16_RE = re.compile(
    rb"(?:[0-9a-f]\x00){8}-\x00(?:[0-9a-f]\x00){4}-\x00(?:[0-9a-f]\x00){4}-\x00"
    rb"(?:[0-9a-f]\x00){4}-\x00(?:[0-9a-f]\x00){12}")


def clone_wrap(wrap: ET.Element) -> ET.Element:
    """Клон куска с новыми идентификаторами: DbId + GUID внутри zstd-блоба FieldsBlob."""
    new_wrap = copy.deepcopy(wrap)
    el = new_wrap[0]
    new_id = str(uuid.uuid4())
    el.set("DbId", new_id)
    node = el.find("FieldsBlob")
    if node is not None and (node.text or "").strip():
        try:
            from compression import zstd
            raw = bytes.fromhex(node.text.strip())
            off = raw.find(b"\x28\xb5\x2f\xfd")
            if off >= 0:
                dec = zstd.decompress(raw[off:])
                m = GUID16_RE.search(dec)
                if m:
                    dec = dec[:m.start()] + new_id.encode("utf-16-le") + dec[m.end():]
                    node.text = (raw[:off] + zstd.compress(dec)).hex()
        except Exception as exc:  # noqa: BLE001
            C.log(f"{TAG} ⚠️ не перепаковал FieldsBlob клона: {exc}")
    return new_wrap


def drp_path_of(episode: str) -> Path:
    return C.ROOT / "media" / "resolve" / f"{episode}.drp"


def cmd_list(episode: str, argv: list[str]) -> int:
    drp = Drp(drp_path_of(episode))
    fps = float((C.read_json(C.episode_dirs(episode)["export"] / "manifest.json", {}) or {})
                .get("fcpxml", {}).get("fps") or 29.97)
    only = None
    if "--track" in argv:
        only = argv[argv.index("--track") + 1].upper()
    C.log(f"{TAG} {drp.path.name}: кадров {drp.total_frames()} ({drp.total_frames() / fps:.1f} с), "
          f"дорожек: видео {sum(1 for t in drp.tracks if t[0] == 'video')}, "
          f"аудио {sum(1 for t in drp.tracks if t[0] == 'audio')}")
    for ty, idx, tr in drp.tracks:
        tag = ("V" if ty == "video" else "A") + str(idx)
        if only and tag != only:
            continue
        its = drp.items(ty, idx)
        clips = [it for it in its if it.is_clip]
        trans = [it for it in its if it.is_transition]
        C.log(f"{TAG} {tag}: кусков {len(clips)}, переходов {len(trans)}, "
              f"конец {max((it.end for it in its), default=0)} кадров")
        for it in its:
            if it.is_transition:
                C.log(f"{TAG}   {tag}  ~переход {it.name} {it.start}..{it.end} ({it.dur})")
                continue
            C.log(f"{TAG}   {tag}  {it.start / fps:7.2f}s ({it.start:6d}) dur={it.dur:5d} "
                  f"in={it.in_frames:8.1f}  {Path(it.name).name}")
    return 0


def cmd_cut(episode: str, argv: list[str]) -> int:
    t_from = t_to = out = None
    for i, a in enumerate(argv):
        if a == "--from" and i + 1 < len(argv):
            t_from = parse_time(argv[i + 1])
        elif a == "--to" and i + 1 < len(argv):
            t_to = parse_time(argv[i + 1])
        elif a == "--out" and i + 1 < len(argv):
            out = Path(argv[i + 1])
    if t_from is None or t_to is None:
        raise SystemExit(f"{TAG} нужно --from и --to (например --from 12:31.2 --to 12:48.0)")
    dry = "--dry-run" in argv
    drp = Drp(drp_path_of(episode))
    fps = float((C.read_json(C.episode_dirs(episode)["export"] / "manifest.json", {}) or {})
                .get("fcpxml", {}).get("fps") or 29.97)
    f0 = int(round(t_from * fps))
    f1 = min(int(round(t_to * fps)), drp.total_frames())
    before = drp.total_frames()
    C.log(f"{TAG} рез {t_from:.2f}–{t_to:.2f} с = кадры {f0}..{f1} ({(f1 - f0) / fps:.2f} с); "
          f"таймлайн {before} кадров ({before / fps:.1f} с) → станет {before - (f1 - f0)} "
          f"({(before - (f1 - f0)) / fps:.1f} с)")
    st = drp.cut(f0, f1)
    C.log(f"{TAG} сделано: обрезано {st['trimmed']}, удалено {st['removed']}, сдвинуто {st['shifted']}, "
          f"разрезано на два {st['split']}, снято переходов {st['transitions']}")
    if dry:
        C.log(f"{TAG} --dry-run: файл не тронут")
        return 0
    p = drp.save(out)
    C.log(f"{TAG} записано: {C.rel(p)}" + ("" if out else f" (бэкап: {C.rel(p)}.bak)"))
    chk = Drp(p)
    C.log(f"{TAG} проверка: кадров {chk.total_frames()} (ожидали {before - (f1 - f0)}), "
          f"кусков V1 {len([it for it in chk.items('video', 1) if it.is_clip])}")
    return 0


def cmd_selftest(episode: str, argv: list[str]) -> int:
    import tempfile
    src = drp_path_of(episode)
    tmp = Path(tempfile.gettempdir()) / f"vovs_drp_selftest_{episode}.drp"
    # 1) round-trip без изменений: XML должен совпасть канонически
    a = Drp(src)
    orig_xml = ET.canonicalize(a.entries[a.seq_name].decode("utf-8", "replace"))
    a.save(tmp, backup=False)
    b = Drp(tmp)
    new_xml = ET.canonicalize(b.entries[b.seq_name].decode("utf-8", "replace"))
    ok_rt = orig_xml == new_xml
    C.log(f"{TAG} round-trip XML: {'OK (канонически идентично)' if ok_rt else 'РАЗЛИЧАЕТСЯ'}")
    if not ok_rt:
        C.log(f"{TAG} длины: {len(orig_xml)} vs {len(new_xml)}")
    # 2) тестовый рез в середине таймлайна: 40 кадров внутри одного куска
    c = Drp(tmp)
    total = c.total_frames()
    cut_frames = 40
    f0 = total // 2
    st = c.cut(f0, f0 + cut_frames)
    p2 = tmp.with_name(tmp.stem + "_cut.drp")
    c.save(p2, backup=False)
    d = Drp(p2)
    got = d.total_frames()
    ok_len = got == total - cut_frames
    neg = [it for it in d.items() if it.start < 0 or it.dur <= 0]
    C.log(f"{TAG} тестовый рез 40 кадров: {st}")
    C.log(f"{TAG} длина после реза: {got} (ожидали {total - cut_frames}) — {'OK' if ok_len else 'ПЛОХО'}; "
          f"битых кусков: {len(neg)}")
    for ty, idx, _ in d.tracks:
        its = d.items(ty, idx)
        cuts = sorted((it for it in its if it.is_transition), key=lambda x: x.start)
        C.log(f"{TAG}   {'V' if ty == 'video' else 'A'}{idx}: кусков {sum(1 for i in its if i.is_clip)}, "
              f"переходов {len(cuts)}, конец {max((i.end for i in its), default=0)}")
    try:
        tmp.unlink(missing_ok=True)
        p2.unlink(missing_ok=True)
    except OSError:
        pass
    return 0 if (ok_rt and ok_len and not neg) else 1


def main() -> int:
    C.setup_stdout()
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        C.log(__doc__)
        return 0
    episode = args[0]
    cmd = args[1] if len(args) > 1 else "list"
    argv = args[2:]
    if cmd == "list":
        return cmd_list(episode, argv)
    if cmd == "cut":
        return cmd_cut(episode, argv)
    if cmd == "selftest":
        return cmd_selftest(episode, argv)
    raise SystemExit(f"{TAG} неизвестная команда {cmd} (list | cut | selftest)")


if __name__ == "__main__":
    raise SystemExit(main())
