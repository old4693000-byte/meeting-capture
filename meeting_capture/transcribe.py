from __future__ import annotations

import json
import math
import os
from pathlib import Path

from .storage import Session, atomic_json


def check_model(path: Path):
    if not path.is_dir() or not all((path / f).is_file() for f in ("model.bin", "config.json", "tokenizer.json")):
        raise ValueError("請選取完整的本機 faster-whisper 模型資料夾（model.bin、config.json、tokenizer.json）。不會自動下載模型。")


def run(session_path: Path, model_path: Path):
    check_model(model_path)
    session = Session(session_path)
    if session.meta["state"] == "recording":
        raise ValueError("請先停止並保存錄音")
    if (session.path / "transcript.json").exists():
        raise ValueError("已有逐字稿，為保留人工紀錄的依據，不會直接覆蓋。")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from faster_whisper import WhisperModel
    from opencc import OpenCC
    from .audio import Timeline
    model = WhisperModel(str(model_path.resolve()), device="cpu", compute_type="int8",
                         cpu_threads=4, num_workers=1, local_files_only=True)
    converter = OpenCC("s2twp")
    timeline = Timeline(session)
    sources = sorted({s["source"] for s in timeline.segments})
    rows = []
    steps = max(1, math.ceil(timeline.duration / 30) * len(sources))
    done = 0
    for source in sources:
        for start in range(0, math.ceil(timeline.duration), 30):
            length = min(30, timeline.duration - start)
            audio = timeline.block(start, length, source=source)
            if abs(audio).max(initial=0) > 0.002:
                segments, info = model.transcribe(audio, language="zh", beam_size=3,
                    vad_filter=True, vad_parameters={"min_silence_duration_ms": 500},
                    condition_on_previous_text=False)
                for segment in segments:
                    text = converter.convert(segment.text.strip())
                    if text:
                        rows.append({"id": f"seg-{len(rows) + 1:06}", "source": source,
                                     "start": round(start + segment.start, 3),
                                     "end": round(min(start + segment.end, timeline.duration), 3),
                                     "text": text})
            done += 1
            atomic_json(session.path / "transcript.partial.json", {"segments": rows, "complete": False})
            print(json.dumps({"progress": round(done / steps, 3), "segments": len(rows)}), flush=True)
    rows.sort(key=lambda row: (row["start"], row["source"]))
    atomic_json(session.path / "transcript.json", {"method": "faster-whisper CPU int8", "model": model_path.name,
                "language": "zh", "script_conversion": "OpenCC s2twp", "verified": False,
                "chunk_seconds": 30, "segments": rows})
    print(json.dumps({"complete": True, "segments": len(rows)}), flush=True)
