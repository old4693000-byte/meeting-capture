from __future__ import annotations

import math
import os
import queue
import threading
import time
import wave
from pathlib import Path

import numpy as np

from .storage import Session, atomic_json, read_json, safe_path


def devices():
    """Enumerate only. No input or output streams are opened."""
    import pyaudiowpatch as pa
    with pa.PyAudio() as p:
        wasapi = p.get_host_api_info_by_type(pa.paWASAPI)
        rows = [p.get_device_info_by_index(i) for i in range(p.get_device_count())]
        microphones = [d for d in rows if d["hostApi"] == wasapi["index"] and
                       d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice")]
        loopbacks = [d for d in rows if d.get("isLoopbackDevice")]
        return microphones, loopbacks, wasapi


class SegmentWriter:
    """Bounded PCM segments. Long callback gaps become explicit timeline gaps."""
    def __init__(self, session: Session, source: str, rate: int, channels: int, seconds=30):
        self.session, self.source = session, source
        self.rate, self.channels = rate, channels
        self.limit = rate * seconds
        self.folder = session.path / "audio" / source
        self.folder.mkdir(parents=True, exist_ok=True)
        self.file = None
        self.frames = 0
        self.count = 0
        self.expected = None
        self.last_flush = 0
        self.total_frames = 0

    def _open(self, start):
        self.start = max(0, start)
        self.path = self.folder / f"{self.count:06}.wav"
        self.count += 1
        atomic_json(self.path.with_suffix(".json"), {
            "source": self.source, "start": self.start, "rate": self.rate,
            "channels": self.channels, "file": self.path.relative_to(self.session.path).as_posix(),
        })
        self.raw = self.path.open("wb")
        self.file = wave.open(self.raw, "wb")
        self.file.setnchannels(self.channels)
        self.file.setsampwidth(2)
        self.file.setframerate(self.rate)
        self.frames = 0

    def write(self, pcm: bytes, start: float):
        unit = self.channels * 2
        if len(pcm) % unit:
            raise ValueError("PCM frame 不完整")
        if not pcm:
            return
        if self.expected is not None:
            difference = start - self.expected
            if abs(difference) <= 0.05:
                start = self.expected
            elif difference < 0:
                trim = min(len(pcm) // unit, math.ceil(-difference * self.rate))
                pcm = pcm[trim * unit:]
                start += trim / self.rate
                self.session.event("audio_overlap_trimmed", start, source=self.source, frames=trim)
            else:
                self.close()
                self.session.event("audio_gap", self.expected, source=self.source, duration=difference)
        offset = 0
        while offset < len(pcm):
            if self.file is None:
                self._open(start + offset / unit / self.rate)
            take = min((self.limit - self.frames) * unit, len(pcm) - offset)
            self.file.writeframes(pcm[offset:offset + take])
            self.frames += take // unit
            self.total_frames += take // unit
            offset += take
            if self.frames - self.last_flush >= self.rate:
                self.raw.flush()
                self.last_flush = self.frames
            if self.frames >= self.limit:
                self.close()
        self.expected = start + len(pcm) / unit / self.rate

    def close(self):
        if self.file is not None:
            self.file.close()
            self.raw.flush()
            os.fsync(self.raw.fileno())
            self.raw.close()
            self.file = None
            self.session.event("audio_segment", self.start, source=self.source,
                               file=self.path.relative_to(self.session.path).as_posix(),
                               frames=self.frames, rate=self.rate, channels=self.channels,
                               duration=self.frames / self.rate)
            self.last_flush = 0


def recover(session: Session):
    """Recover only our standard PCM WAV format and keep incomplete evidence marked."""
    known = {e.get("file") for e in session.events() if e["kind"] == "audio_segment"}
    recovered = 0
    for sidecar in sorted((session.path / "audio").glob("*/*.json")):
        info = read_json(sidecar)
        path = safe_path(session.path, info["file"])
        if info["file"] in known or not path.exists():
            continue
        # wave produces canonical 44-byte PCM headers. Never guess for other formats.
        with path.open("r+b") as f:
            header = f.read(44)
            if len(header) < 44 or header[:4] != b"RIFF" or header[36:40] != b"data":
                session.event("recovery_warning", 0, file=info["file"], reason="無法辨識 WAV 標頭")
                continue
            size = path.stat().st_size
            unit = info["channels"] * 2
            nbytes = max(0, (size - 44) // unit * unit)
            f.truncate(44 + nbytes)
            f.seek(4)
            f.write((36 + nbytes).to_bytes(4, "little"))
            f.seek(40)
            f.write(nbytes.to_bytes(4, "little"))
        frames = nbytes // unit
        if frames:
            session.event("audio_segment", info["start"], source=info["source"],
                          file=info["file"], frames=frames, rate=info["rate"],
                          channels=info["channels"], duration=frames / info["rate"], recovered=True)
            recovered += 1
    end = max([0] + [e["time"] + e.get("duration", 0) for e in session.events()])
    session.update(state="interrupted", duration=max(end, session.meta.get("duration", 0)))
    return recovered


class Capture:
    def __init__(self, session: Session, selections: dict, report):
        self.session, self.selections, self.report = session, selections, report
        self.queue = queue.Queue(maxsize=512)
        self.streams = []
        self.writers = {}
        self.stopping = threading.Event()
        self.error = None
        self.levels = {"system": 0.0, "microphone": 0.0}
        self.last_callback = {}
        self.worker = None
        self.p = None

    def _callback(self, source, rate):
        import pyaudiowpatch as pa
        def callback(data, frames, timing, status):
            now = time.perf_counter()
            self.last_callback[source] = now
            delay = timing.get("current_time", 0) - timing.get("input_buffer_adc_time", 0)
            if not 0 <= delay <= 2 or timing.get("input_buffer_adc_time", 0) <= 0:
                delay = frames / rate
            at = max(0, now - self.session.origin - delay)
            try:
                self.queue.put_nowait((source, data, at, status))
            except queue.Full:
                self.error = "磁碟寫入跟不上收音，緩衝區已滿；請停止並檢查儲存空間。"
                return None, pa.paAbort
            return None, pa.paContinue
        return callback

    def start(self):
        import pyaudiowpatch as pa
        self.p = pa.PyAudio()
        self.worker = threading.Thread(target=self._write, daemon=True)
        self.worker.start()
        try:
            for source, device in self.selections.items():
                rate = int(device["defaultSampleRate"])
                channels = min(2, int(device["maxInputChannels"]))
                self.writers[source] = SegmentWriter(self.session, source, rate, channels)
                stream = self.p.open(format=pa.paInt16, channels=channels, rate=rate,
                                     input=True, input_device_index=int(device["index"]),
                                     frames_per_buffer=1024, start=False,
                                     stream_callback=self._callback(source, rate))
                self.streams.append(stream)
            # All selected streams must open successfully before either is started.
            for stream in self.streams:
                stream.start_stream()
        except Exception:
            self.stop()
            raise

    def _write(self):
        try:
            while not self.stopping.is_set() or not self.queue.empty():
                try:
                    source, data, at, status = self.queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if status:
                    self.session.event("audio_status", at, source=source, code=status)
                    self.report("warning", f"{source} 收音回報狀態 {status}，已記入時間索引")
                self.writers[source].write(data, at)
                samples = np.frombuffer(data, dtype="<i2").astype(np.float32)
                self.levels[source] = float(np.sqrt(np.mean(samples ** 2)) / 32768) if len(samples) else 0
        except Exception as exc:
            self.error = f"音訊保存失敗：{exc}"
        finally:
            for writer in self.writers.values():
                try:
                    writer.close()
                except Exception as exc:
                    self.error = f"音訊封存失敗：{exc}"

    def stop(self):
        for stream in self.streams:
            try:
                stream.stop_stream()
                stream.close()
            except Exception as exc:
                self.error = self.error or str(exc)
        self.streams.clear()
        self.stopping.set()
        if self.worker:
            self.worker.join(timeout=15)
            if self.worker.is_alive():
                raise RuntimeError("音訊仍在保存，請稍候；不要關閉程式。")
        if self.p:
            self.p.terminate()
            self.p = None


class Timeline:
    """Read bounded slices; separate device clocks are aligned by journal offsets."""
    def __init__(self, session: Session):
        self.session = session
        self.segments = [e for e in session.events() if e["kind"] == "audio_segment"]
        self.duration = max([session.meta.get("duration", 0)] +
                            [e["time"] + e["duration"] for e in self.segments])

    def block(self, start: float, seconds: float, rate=16000, source=None):
        size = round(seconds * rate)
        tracks = {}
        for seg in self.segments:
            if source and seg["source"] != source:
                continue
            left, right = max(start, seg["time"]), min(start + seconds, seg["time"] + seg["duration"])
            if right <= left:
                continue
            track = tracks.setdefault(seg["source"], np.zeros(size, np.float32))
            with wave.open(str(safe_path(self.session.path, seg["file"])), "rb") as f:
                first = max(0, math.floor((left - seg["time"]) * f.getframerate()))
                f.setpos(min(first, f.getnframes()))
                n = min(math.ceil((right - left) * f.getframerate()) + 2, f.getnframes() - first)
                data = np.frombuffer(f.readframes(max(0, n)), "<i2").astype(np.float32)
                if not len(data):
                    continue
                data = data.reshape(-1, f.getnchannels()).mean(axis=1) / 32768
                begin = max(0, math.ceil((left - start) * rate))
                end = min(size, math.ceil((right - start) * rate))
                positions = (start + np.arange(begin, end) / rate - seg["time"]) * f.getframerate() - first
                track[begin:end] = np.interp(positions, np.arange(len(data)), data)
        if not tracks:
            return np.zeros(size, np.float32)
        # Fixed headroom when mixing; never normalize quiet samples or silent gaps.
        mixed = sum(tracks.values()) * (0.5 if source is None else 1.0)
        return np.clip(mixed, -1, 1)

    def export(self, destination: Path, source=None, progress=None):
        temp = destination.with_suffix(".tmp.wav")
        with wave.open(str(temp), "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            for offset in range(math.ceil(self.duration)):
                seconds = min(1, self.duration - offset)
                data = self.block(offset, seconds, source=source)
                f.writeframes((data * 32767).astype("<i2").tobytes())
                if progress and offset % 10 == 0:
                    progress(offset / max(self.duration, 1))
        os.replace(temp, destination)


class Player:
    def __init__(self):
        self.thread = None
        self.stop_event = threading.Event()
        self.position = 0.0
        self.error = None

    def play(self, timeline: Timeline, start: float, source=None):
        self.stop()
        self.stop_event.clear()
        self.error = None
        self.position = start
        self.thread = threading.Thread(target=self._run, args=(timeline, source), daemon=True)
        self.thread.start()

    def _run(self, timeline, source):
        import pyaudiowpatch as pa
        try:
            with pa.PyAudio() as p:
                with p.open(format=pa.paInt16, channels=1, rate=16000, output=True) as stream:
                    while not self.stop_event.is_set() and self.position < timeline.duration:
                        length = min(0.1, timeline.duration - self.position)
                        data = timeline.block(self.position, length, source=source)
                        if not len(data):
                            self.position = timeline.duration
                            break
                        stream.write((data * 32767).astype("<i2").tobytes())
                        self.position += len(data) / 16000
        except Exception as exc:
            self.error = str(exc)

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)
            if self.thread.is_alive():
                raise RuntimeError("播放裝置尚未停止，請稍候重試")

    @property
    def playing(self):
        return bool(self.thread and self.thread.is_alive())
