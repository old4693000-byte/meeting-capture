import json
import tempfile
import time
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image

from meeting_capture import notes, screen
from meeting_capture.audio import Capture, Player, SegmentWriter, Timeline, recover
from meeting_capture.demo import create_demo
from meeting_capture.storage import Session, atomic_json, read_json, safe_path
from meeting_capture.transcribe import check_model


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.clock = [10.0]
        self.session = Session.create(self.base, 'test: a/b', {}, clock=lambda: self.clock[0])

    def tearDown(self):
        self.temp.cleanup()

    def pcm(self, seconds, rate=16000, channels=1, level=0.25):
        return np.full(round(seconds * rate) * channels, int(32768 * level), "<i2").tobytes()

    def test_monotonic_origin_and_unique_meetings(self):
        self.clock[0] = 13.25
        self.assertEqual(self.session.elapsed(), 3.25)
        event = self.session.event("marker")
        self.assertEqual(event["time"], 3.25)
        second = Session.create(self.base, 'test: a/b', {})
        self.assertNotEqual(second.path, self.session.path)
        self.assertEqual(self.session.path.parent, self.base)

    def test_torn_journal_does_not_hide_recovery_events(self):
        with (self.session.path / "events.jsonl").open("ab") as f:
            f.write(b'{"broken":')
        self.session.event("after_crash", 2)
        self.assertEqual(self.session.events()[-1]["kind"], "after_crash")

    def test_path_traversal_is_rejected(self):
        with self.assertRaises(ValueError):
            safe_path(self.session.path, "../../secret")

    def test_segments_split_without_losing_samples(self):
        writer = SegmentWriter(self.session, "system", 16000, 1, seconds=1)
        writer.write(self.pcm(2.5), 0.25)
        writer.close()
        segments = [e for e in self.session.events() if e["kind"] == "audio_segment"]
        self.assertEqual([e["frames"] for e in segments], [16000, 16000, 8000])
        self.assertEqual([e["time"] for e in segments], [0.25, 1.25, 2.25])
        for seg in segments:
            with wave.open(str(self.session.path / seg["file"])) as f:
                self.assertEqual(f.getnframes(), seg["frames"])

    def test_two_sources_and_different_rates_share_timeline(self):
        for source, rate, channels, start, level in [
            ("system", 48000, 2, 0.5, 0.25), ("microphone", 16000, 1, 1.0, 0.5)]:
            writer = SegmentWriter(self.session, source, rate, channels)
            writer.write(self.pcm(1, rate, channels, level), start)
            writer.close()
        timeline = Timeline(self.session)
        samples = timeline.block(0, 2, rate=16000)
        self.assertTrue(np.all(samples[:8000] == 0))
        self.assertAlmostEqual(samples[12000], 0.125, places=4)
        self.assertAlmostEqual(samples[20000], 0.375, places=4)
        self.assertAlmostEqual(samples[28000], 0.25, places=4)
        self.assertAlmostEqual(timeline.block(1.1, 0.1, source="microphone")[0], 0.5, places=4)

    def test_gap_preserves_silence_instead_of_shifting_audio(self):
        writer = SegmentWriter(self.session, "system", 16000, 1)
        writer.write(self.pcm(0.5), 0)
        writer.write(self.pcm(0.5), 2)
        writer.close()
        timeline = Timeline(self.session)
        self.assertEqual(float(timeline.block(1, 0.5).max()), 0)
        self.assertGreater(float(timeline.block(2.1, 0.1).max()), 0)
        gaps = [e for e in self.session.events() if e["kind"] == "audio_gap"]
        self.assertEqual(gaps[0]["duration"], 1.5)

    def test_jitter_and_clock_drift_are_bounded(self):
        writer = SegmentWriter(self.session, "system", 16000, 1)
        writer.write(self.pcm(0.1), 0)
        writer.write(self.pcm(0.1), 0.12)
        writer.write(self.pcm(0.2), 0.1)  # Large overlap is trimmed, never duplicated.
        writer.close()
        self.assertEqual(writer.total_frames, 4800)
        self.assertTrue(any(e["kind"] == "audio_overlap_trimmed" for e in self.session.events()))

    def test_recover_orphan_pcm_and_torn_header(self):
        folder = self.session.path / "audio/system"
        folder.mkdir(parents=True)
        path = folder / "000000.wav"
        with wave.open(str(path), "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", ""))
            f.writeframes(self.pcm(0.5))
        with path.open("r+b") as f:
            f.seek(40)
            f.write((0).to_bytes(4, "little"))
            f.seek(0, 2)
            f.write(b"x")  # Discard a partial final sample.
        atomic_json(path.with_suffix(".json"), {"source": "system", "start": 2.5,
                    "rate": 16000, "channels": 1, "file": "audio/system/000000.wav"})
        self.assertEqual(recover(self.session), 1)
        self.assertEqual(recover(self.session), 0)
        with wave.open(str(path)) as f:
            self.assertEqual(f.getnframes(), 8000)
        self.assertEqual(self.session.meta["state"], "interrupted")
        self.assertEqual(self.session.meta["duration"], 3.0)

    def test_partial_frame_is_rejected(self):
        writer = SegmentWriter(self.session, "system", 16000, 2)
        with self.assertRaises(ValueError):
            writer.write(b"abc", 0)

    def test_failed_second_device_opens_neither_stream(self):
        import pyaudiowpatch
        manager = MagicMock()
        first = MagicMock()
        manager.open.side_effect = [first, OSError("device unavailable")]
        device = {"defaultSampleRate": 16000, "maxInputChannels": 1, "index": 0}
        with patch.object(pyaudiowpatch, "PyAudio", return_value=manager):
            capture = Capture(self.session, {"system": device, "microphone": device}, lambda *a: None)
            with self.assertRaises(OSError):
                capture.start()
        first.start_stream.assert_not_called()
        first.close.assert_called_once()
        manager.terminate.assert_called_once()

    def test_callback_timestamp_maps_adc_clock_to_shared_clock(self):
        device = {"defaultSampleRate": 16000, "maxInputChannels": 1, "index": 0}
        capture = Capture(self.session, {"system": device}, lambda *a: None)
        callback = capture._callback("system", 16000)
        with patch("meeting_capture.audio.time.perf_counter", return_value=11):
            callback(self.pcm(0.1), 1600, {"current_time": 101, "input_buffer_adc_time": 100.9}, 0)
        source, pcm, at, status = capture.queue.get_nowait()
        self.assertAlmostEqual(at, 0.9)

    def test_disk_failure_is_reported_and_writer_closes(self):
        capture = Capture(self.session, {}, lambda *a: None)
        writer = MagicMock()
        writer.write.side_effect = OSError("disk full")
        capture.writers = {"system": writer}
        capture.queue.put(("system", self.pcm(0.1), 0, 0))
        capture.stopping.set()
        capture._write()
        self.assertIn("disk full", capture.error)
        writer.close.assert_called_once()

    def test_screenshot_with_synthetic_pixels_uses_shared_clock(self):
        self.clock[0] = 14
        with patch("meeting_capture.screen.window_image", return_value=Image.new("RGB", (40, 20), "red")):
            event = screen.capture(self.session, {"kind": "window", "hwnd": 123, "label": "synthetic"})
        self.assertEqual(event["time"], 4)
        with Image.open(self.session.path / event["file"]) as image:
            self.assertEqual(image.size, (40, 20))


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.session = create_demo(self.base)

    def tearDown(self):
        self.temp.cleanup()

    def test_proposals_are_not_automatically_decisions(self):
        draft = notes.draft(self.session)
        self.assertEqual(draft["items"], [])
        self.assertTrue(any("決定" in c["text"] for c in draft["candidates"]))

    def test_decision_requires_review_and_valid_evidence(self):
        item = {"kind": "decision", "text": "更換設備", "evidence_id": "demo-1", "reviewed": False}
        with self.assertRaises(ValueError):
            notes.add_item(self.session, item)
        with self.assertRaises(ValueError):
            notes.add_item(self.session, {**item, "reviewed": True, "evidence_id": "missing"})

    def test_missing_person_and_deadline_are_unspecified(self):
        item = notes.add_item(self.session, {"kind": "action", "text": "確認設備", "evidence_id": "demo-3", "reviewed": True})
        self.assertEqual(item["owner"], "未指定")
        self.assertEqual(item["deadline"], "未指定")
        notes.save_draft(self.session)
        self.assertEqual(len(read_json(self.session.path / "notes.json")["items"]), 1)

    def test_export_html_is_escaped_and_has_local_evidence(self):
        notes.add_item(self.session, {"kind": "summary", "text": "<script>alert('x')</script>", "evidence_id": "demo-1", "reviewed": True})
        path = notes.export_notes(self.session)
        html = path.read_text(encoding="utf-8")
        self.assertNotIn("<script>alert", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn('src="playback.wav"', html)
        self.assertIn('data-time="3.000"', html)
        self.assertIn('src="screenshots/demo.png"', html)
        with wave.open(str(self.session.path / "playback.wav")) as f:
            self.assertEqual(f.getnframes(), 164000)

    def test_srt_import_converts_traditional_and_preserves_times(self):
        session = Session.create(self.base, "import", {})
        session.update(state="complete", duration=5)
        srt = self.base / "test.srt"
        srt.write_text("1\n00:00:01,250 --> 00:00:03,000\n测试软件的问题\n", encoding="utf-8")
        result = notes.import_srt(session, srt)
        self.assertEqual(result["segments"][0]["start"], 1.25)
        self.assertIn("測試", result["segments"][0]["text"])
        with self.assertRaises(ValueError):
            notes.import_srt(session, srt)

    def test_srt_wrong_meeting_duration_is_rejected(self):
        session = Session.create(self.base, "import", {})
        session.update(state="complete", duration=1)
        srt = self.base / "wrong.srt"
        srt.write_text("1\n00:00:02,000 --> 00:00:09,000\nwrong\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            notes.import_srt(session, srt)

    def test_model_path_only_no_implicit_download(self):
        with self.assertRaises(ValueError):
            check_model(Path("base"))
        model = self.base / "model"
        model.mkdir()
        for name in ["model.bin", "config.json", "tokenizer.json"]:
            (model / name).write_bytes(b"fixture")
        check_model(model)

    def test_transcription_pipeline_offline_with_fake_recognizer(self):
        from meeting_capture.transcribe import run
        session = Session.create(self.base, "offline pipeline", {})
        writer = SegmentWriter(session, "system", 16000, 1)
        writer.write(np.full(16000, 8000, "<i2").tobytes(), 2)
        writer.close()
        session.update(state="complete", duration=4)
        model = self.base / "fake-model"
        model.mkdir()
        for name in ["model.bin", "config.json", "tokenizer.json"]:
            (model / name).write_bytes(b"fixture")
        segment = types.SimpleNamespace(start=2, end=3, text="这是测试软件")
        engine = MagicMock()
        engine.transcribe.return_value = (iter([segment]), None)
        factory = MagicMock(return_value=engine)
        fake = types.SimpleNamespace(WhisperModel=factory)
        with patch.dict("sys.modules", {"faster_whisper": fake}):
            run(session.path, model)
        args, kwargs = factory.call_args
        self.assertEqual(args[0], str(model.resolve()))
        self.assertTrue(kwargs["local_files_only"])
        self.assertEqual(kwargs["compute_type"], "int8")
        data = read_json(session.path / "transcript.json")
        self.assertEqual(data["segments"][0]["start"], 2)
        self.assertIn("軟體", data["segments"][0]["text"])
        self.assertFalse(data["verified"])

    def test_player_seeks_to_requested_position_with_fake_output(self):
        import pyaudiowpatch
        manager = MagicMock()
        stream = MagicMock()
        manager.__enter__.return_value = manager
        manager.open.return_value.__enter__.return_value = stream
        player = Player()
        player.position = 3
        timeline = Timeline(self.session)
        with patch.object(pyaudiowpatch, "PyAudio", return_value=manager):
            player._run(timeline, "system")
        first = stream.write.call_args_list[0].args[0]
        expected = (timeline.block(3, 0.1, source="system") * 32767).astype("<i2").tobytes()
        self.assertEqual(first, expected)
        self.assertIsNone(player.error)

    def test_gui_start_stop_with_synthetic_capture(self):
        import tkinter as tk
        from meeting_capture.app import App
        class FakeCapture:
            def __init__(self, session, selections, report):
                self.session, self.selections = session, selections
                self.error, self.levels, self.last_callback = None, {}, {}
                self.streams, self.writers = [], {}
            def start(self):
                for source in self.selections:
                    writer = SegmentWriter(self.session, source, 16000, 1)
                    self.writers[source] = writer
                    writer.write(np.full(1600, 1000, "<i2").tobytes(), 0)
            def stop(self):
                for writer in self.writers.values():
                    writer.close()
        root = tk.Tk()
        root.withdraw()
        app = App(root, base=self.base, smoke=True)
        app.smoke = False
        app.mics = [{"name": "fake mic"}]
        app.outputs = [{"name": "fake output"}]
        app.targets = [{"label": "fake target"}]
        for combo in [app.mic_combo, app.output_combo, app.target_combo]:
            combo.configure(values=["synthetic"])
            combo.current(0)
        def wait_state(state):
            deadline = time.monotonic() + 5
            while app.record_state != state and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)
            self.assertEqual(app.record_state, state)
        with patch("meeting_capture.app.Capture", FakeCapture), \
             patch("pyaudiowpatch.PyAudio", side_effect=AssertionError("No physical audio access")):
            app.start_recording()
            wait_state("recording")
            self.assertEqual(str(app.start_button["state"]), "disabled")
            app.stop_recording()
            wait_state("idle")
            self.assertEqual(app.selected.meta["state"], "complete")
            self.assertEqual(len(app.timeline.segments), 2)
            self.assertEqual(str(app.start_button["state"]), "normal")
            app.close()

    def test_gui_loads_demo_and_locates_image_without_capture(self):
        import tkinter as tk
        from meeting_capture.app import App
        demo = create_demo(self.base / "meetings")
        root = tk.Tk()
        root.withdraw()
        with patch("meeting_capture.app.devices", side_effect=AssertionError("No device access in smoke test")), \
             patch("meeting_capture.screen.capture", side_effect=AssertionError("No screen capture")), \
             patch("pyaudiowpatch.PyAudio", side_effect=AssertionError("No audio streams")):
            app = App(root, base=self.base, smoke=True)
            root.update()
            app.refresh_library(demo.path)
            root.update()
            self.assertEqual(len(app.rows), 3)
            self.assertEqual(len(app.shots), 1)
            app.shot_list.selection_set(0)
            app.select_shot()
            self.assertEqual(app.seek.get(), 3)
            self.assertIsNotNone(app.preview.image)
            app.transcript_tree.selection_set("demo-3")
            app.select_transcript()
            self.assertEqual(app.seek.get(), 6)
            with self.assertRaises(RuntimeError):
                app.start_recording()
            app.close()


if __name__ == "__main__":
    unittest.main()
