from __future__ import annotations

import html
import json
import re
import uuid
from pathlib import Path

from .storage import atomic_json, read_json, timestamp


def transcript(session):
    return read_json(session.path / "transcript.json", {"segments": []})


def draft(session):
    """Extractive suggestions only. Keywords never approve decisions or tasks."""
    data = transcript(session)
    rows = data.get("segments", [])
    ranked = sorted(rows, key=lambda row: (
        -sum(word in row["text"] for word in ["決定", "確認", "需要", "問題", "下次", "負責", "完成"]),
        row["start"]))
    return {"schema": 1, "method": "extractive_candidates_with_manual_review",
            "candidates": [{"id": uuid.uuid4().hex, "text": row["text"], "start": row["start"],
                            "end": row["end"], "source": row.get("source", "未指定"),
                            "evidence_id": row["id"]} for row in ranked[:12]],
            "items": []}


def save_draft(session):
    path = session.path / "notes.json"
    previous = read_json(path, {})
    value = draft(session)
    value["items"] = previous.get("items", [])
    atomic_json(path, value)
    return value


def validate_item(item, rows):
    if item.get("kind") not in ("summary", "decision", "action"):
        raise ValueError("未知紀錄類型")
    if not item.get("text", "").strip():
        raise ValueError("請填寫內容")
    if item.get("kind") in ("decision", "action") and not item.get("reviewed"):
        raise ValueError("決議與待辦必須由使用者確認")
    source = next((row for row in rows if row["id"] == item.get("evidence_id")), None)
    if source is None:
        raise ValueError("請選取一段逐字稿作為依據")
    return {**item, "id": item.get("id") or uuid.uuid4().hex,
            "owner": item.get("owner", "").strip() or "未指定",
            "deadline": item.get("deadline", "").strip() or "未指定",
            "start": source["start"], "end": source["end"],
            "source": source.get("source", "未指定"), "quote": source["text"]}


def add_item(session, item):
    item = validate_item(item, transcript(session).get("segments", []))
    path = session.path / "notes.json"
    notes = read_json(path) or draft(session)
    notes["items"].append(item)
    atomic_json(path, notes)
    return item


def import_srt(session, path: Path):
    from opencc import OpenCC
    converter = OpenCC("s2twp")
    raw = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    pattern = re.compile(r"(\d{2,}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2,}):(\d{2}):(\d{2})[,.](\d{3})\s*\n(.*?)(?=\n\s*\n|\Z)", re.S)
    rows = []
    duration = session.meta.get("duration", 0)
    for match in pattern.finditer(raw):
        values = [int(x) for x in match.groups()[:8]]
        start = values[0] * 3600 + values[1] * 60 + values[2] + values[3] / 1000
        end = values[4] * 3600 + values[5] * 60 + values[6] + values[7] / 1000
        if end <= start or end > duration + 1:
            raise ValueError("SRT 時間超過會議長度或起訖不合法；請確認使用同一場會議。")
        rows.append({"id": uuid.uuid4().hex, "start": start, "end": end,
                     "source": "匯入逐字稿", "text": converter.convert(match.group(9).replace("\n", " ").strip())})
    if not rows:
        raise ValueError("沒有找到可讀取的 UTF-8 SRT 字幕")
    # Preserve approved notes by preventing silent replacement of their evidence.
    if (session.path / "transcript.json").exists():
        raise ValueError("已有逐字稿。為保留已確認紀錄的依據，請先備份並另建會議再匯入。")
    data = {"method": "user_imported_srt", "segments": rows, "verified": False}
    atomic_json(session.path / "transcript.json", data)
    return data


def export_notes(session):
    notes = read_json(session.path / "notes.json") or save_draft(session)
    rows = transcript(session).get("segments", [])
    pictures = [e for e in session.events() if e["kind"] == "screenshot"]
    title = session.meta["title"]
    md = [f"# {title}", "", "逐字稿與重點需回聽核對。畫面僅供定位，不代表方案已通過。", "",
          "系統聲音／麥克風是收音來源，不代表已辨識出發言人。", ""]
    blocks = []
    def reference(row):
        source = {"system": "系統聲音", "microphone": "麥克風"}.get(row.get('source'), row.get('source', '未指定'))
        return f"{timestamp(row['start'])} · {source}"
    def button(row):
        return f'<button data-time="{float(row["start"]):.3f}">{html.escape(reference(row))}</button>'
    for label, kind in [("摘要（人工整理）", "summary"), ("決議（人工確認）", "decision"), ("待辦（人工確認）", "action")]:
        md.extend([f"## {label}", ""])
        blocks.append(f"<h2>{label}</h2><ul>")
        selected = [i for i in notes.get("items", []) if i["kind"] == kind]
        for item in selected:
            tail = f"；負責人：{item['owner']}；期限：{item['deadline']}" if kind == "action" else ""
            md.append(f"- {item['text']}{tail}（{reference(item)}）")
            md.append(f"  - 依據：{item['quote']}")
            blocks.append(f"<li>{html.escape(item['text'] + tail)} {button(item)}<blockquote>{html.escape(item['quote'])}</blockquote></li>")
        if not selected:
            md.append("尚無已確認紀錄。")
            blocks.append("<li>尚無已確認紀錄。</li>")
        md.append("")
        blocks.append("</ul>")
    md.extend(["## 重點候選（未確認，不代表決議）", ""])
    blocks.append("<h2>重點候選（未確認，不代表決議）</h2><ul>")
    for row in notes.get("candidates", []):
        md.append(f"- {row['text']}（{reference(row)}）")
        blocks.append(f"<li>{html.escape(row['text'])} {button(row)}</li>")
    blocks.append("</ul><h2>關鍵截圖</h2><div class='pictures'>")
    md.extend(["", "## 關鍵截圖", ""])
    for row in pictures:
        md.extend([f"### {timestamp(row['time'])}", f"![關鍵截圖]({row['file']})", ""])
        blocks.append(f'<figure><button data-time="{float(row["time"]):.3f}">{timestamp(row["time"])}</button><br><img src="{html.escape(row["file"], quote=True)}" loading="lazy"></figure>')
    blocks.append("</div><h2>逐字稿</h2>")
    md.extend(["## 逐字稿", ""])
    for row in rows:
        md.append(f"- [{reference(row)}] {row['text']}")
        blocks.append(f"<p>{button(row)} {html.escape(row['text'])}</p>")
    (session.path / "會議紀錄.md").write_text("\n".join(md), encoding="utf-8")
    page = f'''<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>body{{font:16px/1.7 system-ui;max-width:1100px;margin:auto;padding:30px;color:#18334a;background:#f7fafb}}header{{position:sticky;top:0;background:#f7fafb;padding:10px 0;border-bottom:1px solid #ccc}}audio{{width:100%}}h1{{font-size:28px}}button{{cursor:pointer;color:#12666b;background:#e2f2ef;border:0;padding:5px 10px;border-radius:5px}}blockquote{{color:#586675;font-size:14px}}.pictures{{display:flex;flex-wrap:wrap}}figure{{width:440px;margin:10px}}img{{max-width:100%;border:1px solid #ddd}}li{{margin:10px 0}}</style>
<h1>{html.escape(title)}</h1><p>本機會議紀錄 · 逐字稿需回聽核對。畫面僅供定位，不代表方案已通過。</p>
<header><audio id="audio" controls preload="metadata" src="playback.wav"></audio><span id="hint">點擊時間可跳到對應音訊。</span></header>{''.join(blocks)}
<script>const a=document.getElementById('audio');document.querySelectorAll('[data-time]').forEach(b=>b.onclick=()=>{{a.currentTime=Number(b.dataset.time);a.play().catch(()=>document.getElementById('hint').textContent='請先按播放器的播放按鈕');}});a.onerror=()=>document.getElementById('hint').textContent='找不到 playback.wav，請在桌面工具中重新匯出。';</script></html>'''
    (session.path / "會議回看.html").write_text(page, encoding="utf-8")
    return session.path / "會議回看.html"
