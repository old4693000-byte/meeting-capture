"""Generate test-only evidence without touching microphones or screen pixels."""
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .audio import SegmentWriter, Timeline
from .storage import Session, atomic_json
from . import notes


def create_demo(base: Path):
    session = Session.create(base, "合成示範 · 非真實會議", {"synthetic": True})
    rate = 16000
    for source, frequency, start in [("system", 440, 0), ("microphone", 660, 1.25)]:
        writer = SegmentWriter(session, source, rate, 1, seconds=3)
        samples = np.arange(rate * 9) / rate
        envelope = np.where((samples % 2) < 1.1, 0.1, 0)
        pcm = (np.sin(2 * np.pi * frequency * samples) * envelope * 32767).astype("<i2")
        writer.write(pcm.tobytes(), start)
        writer.close()
    image = Image.new("RGB", (1280, 720), "#edf5f8")
    drawing = ImageDraw.Draw(image)
    font_path = Path("C:/Windows/Fonts/msjh.ttc")
    font = ImageFont.truetype(str(font_path), 38) if font_path.exists() else ImageFont.load_default()
    small = ImageFont.truetype(str(font_path), 24) if font_path.exists() else ImageFont.load_default()
    drawing.rounded_rectangle((70, 65, 1210, 650), radius=25, fill="white")
    drawing.text((110, 105), "合成示範：會議留影", fill="#16475c", font=font)
    drawing.text((110, 200), "這是程式產生的測試圖片，沒有擷取螢幕。", fill="#346273", font=small)
    drawing.text((110, 280), "畫面中的提案 ≠ 已通過決議", fill="#a05222", font=font)
    drawing.text((110, 375), "本圖的共同時間索引：00:00:03", fill="#346273", font=small)
    drawing.text((110, 465), "測試音訊：系統 440 Hz / 麥克風 660 Hz", fill="#346273", font=small)
    image.save(session.path / "screenshots/demo.png")
    session.event("screenshot", 3, file="screenshots/demo.png", target="合成圖片（非擷取）")
    session.update(state="complete", duration=10.25)
    rows = [
        {"id": "demo-1", "start": 0.5, "end": 2.8, "source": "system", "text": "我們可以考慮更換設備，這還只是提案。"},
        {"id": "demo-2", "start": 3, "end": 5.8, "source": "microphone", "text": "今天決定先整理問題清單，其他方案下次再討論。"},
        {"id": "demo-3", "start": 6, "end": 9.2, "source": "system", "text": "需要確認現有設備狀況，負責人與期限尚未指定。"},
    ]
    atomic_json(session.path / "transcript.json", {"method": "synthetic fixture, NOT ASR", "segments": rows})
    notes.save_draft(session)
    Timeline(session).export(session.path / "playback.wav")
    notes.export_notes(session)
    return session
