from __future__ import annotations

import json
import ctypes
import importlib.util
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from . import __version__, notes, screen
from .audio import Capture, Player, Timeline, devices, recover
from .storage import Session, atomic_json, list_sessions, read_json, safe_path, timestamp
from .transcribe import check_model


APP_ROOT = Path(__file__).resolve().parent.parent
SOURCE_LABELS = {"system": "系統聲音", "microphone": "麥克風"}


class App:
    def __init__(self, root, base=APP_ROOT, smoke=False):
        self.root, self.base, self.smoke = root, Path(base), smoke
        self.settings_path = self.base / "settings.json"
        self.settings = read_json(self.settings_path, {})
        self.data_path = self.base / "meetings"
        self.queue = queue.Queue()
        self.record_state = "idle"
        self.capture = None
        self.recording = None
        self.selected = None
        self.busy = False
        self.shot_busy = False
        self.seeking = False
        self.health_check = 0
        self.missing_notified = set()
        self.player = Player()
        self.process = None
        self.hotkeys = None
        self.sessions = []
        self.mics, self.outputs, self.targets = [], [], []
        self.rows = []
        self.shots = []
        self.root.title(f"會議留影 · 本機會議記錄 {__version__}")
        self.root.geometry("1180x820")
        self.root.minsize(960, 700)
        self.root.configure(bg="#f3f7fa")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#f3f7fa")
        style.configure("TLabel", background="#f3f7fa", font=("Microsoft JhengHei UI", 10))
        style.configure("Title.TLabel", font=("Microsoft JhengHei UI", 23, "bold"), foreground="#16384b")
        style.configure("State.TLabel", font=("Microsoft JhengHei UI", 15, "bold"))
        style.configure("TButton", font=("Microsoft JhengHei UI", 10), padding=(12, 8))
        style.configure("Accent.TButton", background="#16776f", foreground="white")
        style.map("Accent.TButton", background=[("active", "#12655e"), ("disabled", "#ccd6d5")])
        style.configure("Treeview", font=("Microsoft JhengHei UI", 10), rowheight=29)
        style.configure("Treeview.Heading", font=("Microsoft JhengHei UI", 10, "bold"))
        outer = ttk.Frame(root, padding=22)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="會議留影", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="收音 → 關鍵截圖 → 回看 → 逐字稿與會議紀錄", foreground="#607584").pack(anchor="w", pady=(2, 14))
        self.tabs = ttk.Notebook(outer)
        self.tabs.pack(fill="both", expand=True)
        self.record_tab = ttk.Frame(self.tabs, padding=20)
        self.review_tab = ttk.Frame(self.tabs, padding=12)
        self.tabs.add(self.record_tab, text="  01  錄音與截圖  ")
        self.tabs.add(self.review_tab, text="  02  會議回看與整理  ")
        self.build_record()
        self.build_review()
        self.status = tk.StringVar(value="就緒。按下「開始錄音」才會啟動收音；截圖需按鈕或快捷鍵觸發。")
        ttk.Label(outer, textvariable=self.status, wraplength=1110).pack(fill="x", pady=(12, 0))
        self.refresh_library()
        if not smoke:
            self.refresh_devices()
            self.hotkeys = screen.Hotkeys(lambda action: self.queue.put(("hotkey", action)))
            if self.hotkeys.errors:
                self.hotkey_label.configure(text="快捷鍵被占用：" + "、".join(self.hotkeys.errors) + "；仍可使用按鈕。")
        self.root.after(100, self.poll)

    def build_record(self):
        frame = self.record_tab
        self.state_text = tk.StringVar(value="● 尚未錄音")
        ttk.Label(frame, textvariable=self.state_text, style="State.TLabel", foreground="#126e67").pack(anchor="w")
        self.clock_text = tk.StringVar(value="00:00:00")
        ttk.Label(frame, textvariable=self.clock_text, font=("Consolas", 38)).pack(anchor="w", pady=(8, 18))
        form = ttk.Frame(frame)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        self.title_var = tk.StringVar(value="我的會議")
        configured_model = self.settings.get("model_path")
        bundled_model = self.base / "models" / "faster-whisper-small"
        model_path = self.base / configured_model if configured_model else bundled_model
        self.model_var = tk.StringVar(value=str(model_path) if configured_model or bundled_model.is_dir() else "")
        ttk.Label(form, text="會議名稱").grid(row=0, column=0, sticky="w", padx=(0, 18), pady=7)
        self.title_entry = ttk.Entry(form, textvariable=self.title_var)
        self.title_entry.grid(row=0, column=1, sticky="ew", pady=7)
        self.mic_combo = self.form_combo(form, "我的麥克風", 1)
        self.output_combo = self.form_combo(form, "Teams 使用的耳機／喇叭", 2)
        self.target_combo = self.form_combo(form, "截圖來源", 3)
        self.refresh_button = ttk.Button(form, text="重新偵測裝置與視窗", command=self.refresh_devices)
        self.refresh_button.grid(row=4, column=1, sticky="w", pady=(6, 12))
        ttk.Label(frame, text="請選擇與 Teams 相同的輸出裝置。系統聲音會包含該裝置上的其他程式。").pack(anchor="w")
        ttk.Label(frame, text="視窗截圖若不支援會顯示錯誤，可改選螢幕；螢幕截圖會包含當下可見內容。", foreground="#687984").pack(anchor="w", pady=(4, 16))
        meters = ttk.Frame(frame)
        meters.pack(fill="x")
        self.meters = {}
        for source, label in SOURCE_LABELS.items():
            box = ttk.Frame(meters)
            box.pack(side="left", fill="x", expand=True, padx=(0, 22))
            ttk.Label(box, text=label).pack(anchor="w")
            meter = ttk.Progressbar(box, maximum=100)
            meter.pack(fill="x", pady=5)
            self.meters[source] = meter
        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(24, 14))
        self.start_button = ttk.Button(controls, text="開始錄音", style="Accent.TButton", command=self.start_recording)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(controls, text="停止並保存", command=self.stop_recording, state="disabled")
        self.stop_button.pack(side="left", padx=10)
        self.shot_button = ttk.Button(controls, text="保存關鍵截圖", command=self.take_shot, state="disabled")
        self.shot_button.pack(side="left")
        self.hotkey_label = ttk.Label(frame, text="Ctrl + Alt + S：截圖    ·    Ctrl + Alt + Q：停止錄音", foreground="#526b7b")
        self.hotkey_label.pack(anchor="w")
        ttk.Label(frame, text="全部資料只存到本機。錄音期間請勿切換或拔除音訊裝置，並保持電腦喚醒。", foreground="#526b7b").pack(anchor="w", pady=(10, 0))
        ttk.Button(frame, text="開啟會議資料夾", command=self.open_folder).pack(anchor="w", pady=(18, 0))

    def form_combo(self, frame, label, row):
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 18), pady=7)
        combo = ttk.Combobox(frame, state="readonly")
        combo.grid(row=row, column=1, sticky="ew", pady=7)
        return combo

    def build_review(self):
        frame = self.review_tab
        pane = ttk.Panedwindow(frame, orient="horizontal")
        pane.pack(fill="both", expand=True)
        sidebar = ttk.Frame(pane, padding=(0, 0, 12, 0))
        right = ttk.Frame(pane)
        pane.add(sidebar, weight=1)
        pane.add(right, weight=4)
        ttk.Label(sidebar, text="本機會議").pack(anchor="w", pady=(0, 8))
        self.library = tk.Listbox(sidebar, width=27, font=("Microsoft JhengHei UI", 10), relief="flat", exportselection=False)
        self.library.pack(fill="both", expand=True)
        self.library.bind("<<ListboxSelect>>", self.select_meeting)
        ttk.Button(sidebar, text="重新整理", command=self.refresh_library).pack(fill="x", pady=(8, 0))
        ttk.Button(sidebar, text="復原未完整結束的錄音", command=self.recover_selected).pack(fill="x", pady=(5, 0))
        self.review_title = tk.StringVar(value="選擇一場會議")
        ttk.Label(right, textvariable=self.review_title, font=("Microsoft JhengHei UI", 14, "bold")).pack(anchor="w")
        player = ttk.Frame(right)
        player.pack(fill="x", pady=8)
        ttk.Button(player, text="播放／暫停", command=self.play_pause).pack(side="left")
        self.seek = ttk.Scale(player, from_=0, to=1)
        self.seek.pack(side="left", fill="x", expand=True, padx=10)
        self.seek.bind("<ButtonRelease-1>", self.seek_changed)
        self.seek.bind("<ButtonPress-1>", lambda event: setattr(self, "seeking", True))
        self.play_time = tk.StringVar(value="00:00:00")
        ttk.Label(player, textvariable=self.play_time).pack(side="left")
        self.source_combo = ttk.Combobox(right, values=["混合播放", "只聽系統聲音", "只聽麥克風"], state="readonly", width=20)
        self.source_combo.current(0)
        self.source_combo.pack(anchor="w")
        detail = ttk.Notebook(right)
        detail.pack(fill="both", expand=True, pady=10)
        pictures = ttk.Frame(detail, padding=8)
        text_tab = ttk.Frame(detail, padding=8)
        summary_tab = ttk.Frame(detail, padding=8)
        detail.add(pictures, text="關鍵截圖")
        detail.add(text_tab, text="逐字稿")
        detail.add(summary_tab, text="摘要／決議／待辦")
        self.shot_list = tk.Listbox(pictures, height=4, exportselection=False)
        self.shot_list.pack(fill="x")
        self.shot_list.bind("<<ListboxSelect>>", self.select_shot)
        self.preview = ttk.Label(pictures, text="點選截圖可查看圖片並定位音訊；按播放即可回聽。", anchor="center")
        self.preview.pack(fill="both", expand=True, pady=8)
        ttk.Label(text_tab, text="雙擊逐字稿可定位。系統／麥克風是收音來源，不是發言人身分。", wraplength=700).pack(anchor="w")
        self.transcript_tree = ttk.Treeview(text_tab, columns=("time", "source", "text"), show="headings", selectmode="browse")
        for col, label, width in [("time", "時間", 90), ("source", "來源", 105), ("text", "逐字稿", 450)]:
            self.transcript_tree.heading(col, text=label)
            self.transcript_tree.column(col, width=width, minwidth=60, stretch=col == "text")
        self.transcript_tree.pack(fill="both", expand=True, pady=8)
        self.transcript_tree.bind("<Double-1>", self.select_transcript)
        text_actions = ttk.Frame(text_tab)
        text_actions.pack(fill="x")
        ttk.Button(text_actions, text="選取本機模型", command=self.choose_model).pack(side="left")
        ttk.Button(text_actions, text="開始本機轉錄", command=self.transcribe).pack(side="left", padx=5)
        ttk.Button(text_actions, text="取消轉錄", command=self.cancel_transcribe).pack(side="left")
        ttk.Button(text_actions, text="匯入 SRT", command=self.import_srt).pack(side="left", padx=5)
        ttk.Label(text_tab, textvariable=self.model_var, wraplength=700, foreground="#687984").pack(anchor="w", pady=5)
        ttk.Label(summary_tab, text="先在逐字稿選取依據，再新增紀錄。決議與待辦須由你確認；人名、期限不會自行推定。", wraplength=700).pack(anchor="w")
        actions = ttk.Frame(summary_tab)
        actions.pack(fill="x", pady=10)
        for label, kind in [("新增摘要", "summary"), ("確認決議", "decision"), ("確認待辦", "action")]:
            ttk.Button(actions, text=label, command=lambda k=kind: self.edit_item(k)).pack(side="left", padx=(0, 5))
        ttk.Button(actions, text="產生重點候選", command=self.make_draft).pack(side="left")
        self.notes_view = tk.Text(summary_tab, wrap="word", font=("Microsoft JhengHei UI", 10), relief="flat", state="disabled")
        self.notes_view.pack(fill="both", expand=True)
        bottom = ttk.Frame(right)
        bottom.pack(fill="x")
        ttk.Button(bottom, text="匯出音訊＋HTML 回看＋Markdown", style="Accent.TButton", command=self.export).pack(side="left")
        ttk.Button(bottom, text="開啟這場會議資料夾", command=self.open_selected).pack(side="left", padx=8)

    def error(self, exc):
        self.status.set(str(exc))
        if not self.smoke:
            messagebox.showerror("無法完成", str(exc), parent=self.root)

    def job(self, work, success):
        def run():
            try:
                value = work()
                self.queue.put(("result", (success, value)))
            except Exception as exc:
                self.queue.put(("error", str(exc)))
        threading.Thread(target=run, daemon=True).start()

    def refresh_devices(self):
        if self.record_state != "idle":
            return
        self.refresh_button.configure(state="disabled")
        self.status.set("正在列出可用裝置與視窗（不會錄音或截圖）…")
        def work():
            return devices(), screen.targets()
        def done(value):
            (self.mics, self.outputs, wasapi), self.targets = value
            for combo, rows, preferred in [(self.mic_combo, self.mics, wasapi["defaultInputDevice"]),
                                            (self.output_combo, self.outputs, -1)]:
                combo.configure(values=[d["name"] for d in rows])
                choice = next((i for i, d in enumerate(rows) if d["index"] == preferred), 0)
                if rows:
                    combo.current(choice)
            # Match the actual WASAPI default loopback, if the helper is available.
            try:
                import pyaudiowpatch as pa
                with pa.PyAudio() as p:
                    default = p.get_default_wasapi_loopback()
                    index = next(i for i, row in enumerate(self.outputs) if row["index"] == default["index"])
                    self.output_combo.current(index)
            except Exception:
                pass
            self.target_combo.configure(values=[row["label"] for row in self.targets])
            if self.targets:
                self.target_combo.current(0)
            self.refresh_button.configure(state="normal")
            self.status.set(f"找到 {len(self.mics)} 個麥克風、{len(self.outputs)} 個系統收音裝置。請核對 Teams 的裝置選擇。")
        self.job(work, done)

    def record_controls(self, idle):
        for widget in [self.mic_combo, self.output_combo, self.target_combo]:
            widget.configure(state="readonly" if idle else "disabled")
        self.title_entry.configure(state="normal" if idle else "disabled")
        self.start_button.configure(state="normal" if idle else "disabled")
        self.refresh_button.configure(state="normal" if idle else "disabled")
        self.stop_button.configure(state="disabled" if idle else "normal")
        self.shot_button.configure(state="normal" if self.record_state == "recording" else "disabled")

    def start_recording(self):
        if self.record_state != "idle" or self.busy:
            return
        if self.smoke:
            raise RuntimeError("測試模式禁止開啟真實錄音裝置")
        try:
            indexes = [self.mic_combo.current(), self.output_combo.current(), self.target_combo.current()]
            if min(indexes) < 0:
                raise ValueError("請選擇麥克風、Teams 輸出裝置與截圖來源")
            if shutil.disk_usage(self.base).free < 1024 ** 3:
                raise ValueError("可用空間不足 1 GB，請先釋放空間。")
            self.player.stop()
            selections = {"microphone": self.mics[indexes[0]], "system": self.outputs[indexes[1]]}
            self.capture_target = dict(self.targets[indexes[2]])
            self.recording = Session.create(self.data_path, self.title_var.get(),
                {"devices": selections, "screenshot_target": self.capture_target, "app_version": __version__})
            self.capture = Capture(self.recording, selections, lambda kind, value: self.queue.put((kind, value)))
            self.record_state = "starting"
            self.record_controls(False)
            self.state_text.set("● 正在開啟收音裝置…")
            def work():
                try:
                    self.capture.start()
                except Exception:
                    self.recording.finish("failed")
                    raise
            def done(_):
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
                self.missing_notified.clear()
                self.record_state = "recording"
                self.record_controls(False)
                self.state_text.set("● 錄音中 · 雙路收音")
                self.status.set("錄音中。說一句話並觀察麥克風音量；系統聲音有播放時應有音量。")
            self.job(work, done)
        except Exception as exc:
            self.error(exc)

    def stop_recording(self):
        if self.record_state != "recording":
            return
        self.record_state = "stopping"
        self.state_text.set("● 正在保存…")
        self.stop_button.configure(state="disabled")
        self.shot_button.configure(state="disabled")
        recording, capture = self.recording, self.capture
        def work():
            capture.stop()
            empty = [SOURCE_LABELS.get(source, source) for source, writer in capture.writers.items() if writer.total_frames == 0]
            if empty:
                capture.error = capture.error or "沒有收到音訊資料：" + "、".join(empty)
            recording.finish("incomplete" if capture.error else "complete")
            return capture.error
        def done(error):
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            self.record_state = "idle"
            self.record_controls(True)
            self.state_text.set("● 已保存" if not error else "● 已保存可用片段，收音有異常")
            self.capture = None
            self.refresh_library(recording.path)
            self.tabs.select(self.review_tab)
            self.status.set(f"已保存：{recording.path}")
            if error:
                self.error(error)
        self.job(work, done)

    def take_shot(self):
        if self.record_state != "recording" or self.shot_busy or self.smoke:
            return
        self.shot_busy = True
        session, target = self.recording, self.capture_target
        def work():
            try:
                return screen.capture(session, target)
            finally:
                self.queue.put(("shot_finished", None))
        def done(event):
            self.status.set(f"已保存關鍵截圖 · {timestamp(event['time'])}")
            if self.selected and self.selected.path == session.path:
                self.load_selected()
        self.job(work, done)

    def refresh_library(self, select=None):
        self.sessions = list_sessions(self.data_path)
        self.library.delete(0, "end")
        states = {"recording": "未完整結束", "complete": "已保存", "incomplete": "有異常", "interrupted": "已復原", "failed": "啟動失敗"}
        for session in self.sessions:
            self.library.insert("end", f"{session.meta['title']} · {states.get(session.meta['state'], session.meta['state'])}")
        if select:
            for index, session in enumerate(self.sessions):
                if session.path == select:
                    self.library.selection_set(index)
                    self.select_meeting()
                    break

    def select_meeting(self, event=None):
        if self.busy or self.record_state != "idle":
            return
        selection = self.library.curselection()
        if not selection:
            return
        try:
            self.player.stop()
            self.selected = self.sessions[selection[0]]
            self.seek.set(0)
            self.load_selected()
        except Exception as exc:
            self.error(exc)

    def load_selected(self):
        session = self.selected
        if not session:
            return
        self.timeline = Timeline(session)
        self.review_title.set(f"{session.meta['title']}  ·  {timestamp(self.timeline.duration)}")
        self.seek.configure(to=max(1, self.timeline.duration))
        self.shots = [e for e in session.events() if e["kind"] == "screenshot"]
        self.shot_list.delete(0, "end")
        for shot in self.shots:
            self.shot_list.insert("end", f"{timestamp(shot['time'])}   {shot.get('target', '關鍵截圖')}")
        self.preview.configure(image="", text="點選截圖查看；圖片的時間對應同一場錄音。")
        self.preview.image = None
        self.rows = notes.transcript(session).get("segments", [])
        self.transcript_tree.delete(*self.transcript_tree.get_children())
        for row in self.rows:
            self.transcript_tree.insert("", "end", iid=row["id"], values=(timestamp(row["start"]), SOURCE_LABELS.get(row["source"], row["source"]), row["text"]))
        self.update_notes()

    def select_shot(self, event=None):
        selection = self.shot_list.curselection()
        if not selection or not self.selected:
            return
        try:
            shot = self.shots[selection[0]]
            with Image.open(safe_path(self.selected.path, shot["file"])) as picture:
                picture.thumbnail((720, 300))
                photo = ImageTk.PhotoImage(picture)
            self.preview.configure(image=photo, text="")
            self.preview.image = photo
            self.locate(shot["time"])
        except Exception as exc:
            self.error(exc)

    def locate(self, at):
        self.player.stop()
        self.seek.set(at)
        self.play_time.set(timestamp(at))

    def select_transcript(self, event=None):
        chosen = self.transcript_tree.selection()
        if chosen:
            row = next(r for r in self.rows if r["id"] == chosen[0])
            self.locate(row["start"])

    def seek_changed(self, event=None):
        self.seeking = False
        try:
            was_playing = self.player.playing
            self.player.stop()
            self.play_time.set(timestamp(self.seek.get()))
            if was_playing:
                self.play_pause()
        except Exception as exc:
            self.error(exc)

    def require_selected(self):
        if self.record_state != "idle" or self.busy or self.shot_busy:
            raise ValueError("請先等待目前錄音或處理工作完成")
        if not self.selected:
            raise ValueError("請先選擇一場會議")
        if self.selected.meta["state"] == "recording":
            raise ValueError("這場錄音未完整結束，請先按「復原未完整結束的錄音」。")
        return self.selected

    def play_pause(self):
        try:
            self.require_selected()
            if self.smoke:
                raise RuntimeError("測試模式不會播放真實音訊")
            if self.player.playing:
                self.player.stop()
            else:
                source = [None, "system", "microphone"][max(0, self.source_combo.current())]
                self.player.play(self.timeline, self.seek.get(), source)
        except Exception as exc:
            self.error(exc)

    def recover_selected(self):
        if not self.selected or self.record_state != "idle" or self.busy:
            return
        if self.selected.meta["state"] not in ("recording", "failed", "incomplete"):
            self.status.set("這場會議不需要中斷復原。")
            return
        try:
            count = recover(self.selected)
            self.load_selected()
            self.status.set(f"復原完成，找回 {count} 段未登錄音訊；保留中斷狀態，不代表完整錄製。")
        except Exception as exc:
            self.error(exc)

    def choose_model(self):
        path = filedialog.askdirectory(title="選擇本機 faster-whisper 模型資料夾", parent=self.root)
        if path:
            try:
                check_model(Path(path))
                self.model_var.set(path)
                selected_path = Path(path).resolve()
                self.settings["model_path"] = (
                    selected_path.relative_to(self.base.resolve()).as_posix()
                    if selected_path.is_relative_to(self.base.resolve()) else str(selected_path)
                )
                atomic_json(self.settings_path, self.settings)
            except Exception as exc:
                self.error(exc)

    def transcribe(self):
        try:
            session = self.require_selected()
            model = Path(self.model_var.get())
            check_model(model)
            if importlib.util.find_spec("faster_whisper") is None:
                raise ValueError("缺少轉錄引擎，請先執行 Setup.ps1 -Transcription。此步驟不下載模型。")
            if (session.path / "transcript.json").exists():
                raise ValueError("已有逐字稿，不會直接覆蓋人工紀錄所引用的內容。")
            if self.smoke:
                raise RuntimeError("測試模式不會載入語音模型")
            self.player.stop()
            self.busy = True
            self.status.set("正在載入本機模型；CPU 轉錄可能需要一段時間，可按取消。")
            python = Path(sys.executable).with_name("python.exe")
            env = os.environ.copy()
            env.update({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "PYTHONIOENCODING": "utf-8"})
            self.process = subprocess.Popen([str(python), "-m", "meeting_capture", "--transcribe", str(session.path), "--model", str(model)],
                cwd=APP_ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
            process = self.process
            def work():
                tail = []
                for line in process.stdout:
                    tail.append(line.strip())
                    tail = tail[-15:]
                    try:
                        payload = json.loads(line)
                        if "progress" in payload:
                            self.queue.put(("warning", f"本機轉錄 {payload['progress']:.0%} · 已辨識 {payload['segments']} 段"))
                    except json.JSONDecodeError:
                        pass
                code = process.wait()
                if code:
                    raise RuntimeError("轉錄已取消或失敗；已完成片段保留在 transcript.partial.json。\n" + "\n".join(tail[-4:]))
                return session
            def done(session):
                self.busy = False
                self.process = None
                notes.save_draft(session)
                self.load_selected()
                self.status.set("本機轉錄完成，已轉成繁體中文。請回聽核對，再確認摘要、決議與待辦。")
            self.job(work, done)
        except Exception as exc:
            self.busy = False
            self.error(exc)

    def cancel_transcribe(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.status.set("已要求取消轉錄，原始音訊與已完成片段會保留。")

    def import_srt(self):
        try:
            session = self.require_selected()
            filename = filedialog.askopenfilename(title="匯入同一場會議的 UTF-8 SRT", filetypes=[("SRT", "*.srt")])
            if filename:
                notes.import_srt(session, Path(filename))
                notes.save_draft(session)
                self.load_selected()
        except Exception as exc:
            self.error(exc)

    def make_draft(self):
        try:
            session = self.require_selected()
            if not self.rows:
                raise ValueError("請先轉錄或匯入逐字稿")
            notes.save_draft(session)
            self.update_notes()
            self.status.set("已產生原文摘錄候選。既有人工確認紀錄已保留。")
        except Exception as exc:
            self.error(exc)

    def edit_item(self, kind):
        try:
            session = self.require_selected()
            selected = self.transcript_tree.selection()
            if not selected:
                raise ValueError("先到「逐字稿」頁籤點選一段原文，再回來新增紀錄。")
            row = next(r for r in self.rows if r["id"] == selected[0])
        except Exception as exc:
            self.error(exc)
            return
        window = tk.Toplevel(self.root)
        window.title({"summary": "新增摘要", "decision": "確認決議", "action": "確認待辦"}[kind])
        window.geometry("650x490")
        window.transient(self.root)
        window.grab_set()
        body = ttk.Frame(window, padding=18)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"依據 · {timestamp(row['start'])}\n{row['text']}", wraplength=600).pack(anchor="w")
        text = tk.Text(body, height=6, wrap="word", font=("Microsoft JhengHei UI", 11))
        text.pack(fill="x", pady=10)
        text.insert("1.0", row["text"])
        owner, deadline = tk.StringVar(value="未指定"), tk.StringVar(value="未指定")
        if kind == "action":
            for label, value in [("負責人（原文未提及則保留未指定）", owner), ("期限（原文未提及則保留未指定）", deadline)]:
                ttk.Label(body, text=label).pack(anchor="w")
                ttk.Entry(body, textvariable=value).pack(fill="x", pady=(0, 8))
        reviewed = tk.BooleanVar(value=kind == "summary")
        if kind != "summary":
            ttk.Checkbutton(body, text="我已核對原文／音訊，確認這是明確的決議或待辦", variable=reviewed).pack(anchor="w", pady=10)
        def save():
            try:
                notes.add_item(session, {"kind": kind, "text": text.get("1.0", "end").strip(),
                    "owner": owner.get(), "deadline": deadline.get(), "reviewed": reviewed.get(), "evidence_id": row["id"]})
                self.update_notes()
                window.destroy()
            except Exception as exc:
                messagebox.showerror("請檢查", str(exc), parent=window)
        ttk.Button(body, text="保存紀錄", style="Accent.TButton", command=save).pack(anchor="e", pady=10)

    def update_notes(self):
        data = read_json(self.selected.path / "notes.json", {}) if self.selected else {}
        lines = []
        for label, kind in [("摘要", "summary"), ("已確認決議", "decision"), ("已確認待辦", "action")]:
            lines.append(label)
            items = [i for i in data.get("items", []) if i["kind"] == kind]
            for item in items:
                lines.append(f"• [{timestamp(item['start'])}] {item['text']}")
                if kind == "action":
                    lines.append(f"  負責人：{item['owner']} · 期限：{item['deadline']}")
            if not items:
                lines.append("尚無已確認紀錄")
            lines.append("")
        lines.append("重點候選（原文摘錄，未確認）")
        for row in data.get("candidates", []):
            lines.append(f"• [{timestamp(row['start'])}] {row['text']}")
        self.notes_view.configure(state="normal")
        self.notes_view.delete("1.0", "end")
        self.notes_view.insert("1.0", "\n".join(lines))
        self.notes_view.configure(state="disabled")

    def export(self):
        try:
            session = self.require_selected()
            self.player.stop()
            timeline = Timeline(session)
            if timeline.duration * 32000 + 100 * 1024 ** 2 > shutil.disk_usage(session.path).free:
                raise ValueError("空間不足以匯出混合音訊")
            self.busy = True
            self.status.set("正在匯出混合音訊與回看紀錄…")
            def work():
                timeline.export(session.path / "playback.wav")
                return notes.export_notes(session)
            def done(path):
                self.busy = False
                self.status.set(f"已匯出：{path}")
                if not self.smoke:
                    os.startfile(str(path))
            self.job(work, done)
        except Exception as exc:
            self.error(exc)

    def open_folder(self):
        self.data_path.mkdir(parents=True, exist_ok=True)
        if not self.smoke:
            os.startfile(str(self.data_path))

    def open_selected(self):
        if self.selected and not self.smoke:
            os.startfile(str(self.selected.path))

    def poll(self):
        try:
            while True:
                kind, value = self.queue.get_nowait()
                if kind == "result":
                    callback, result = value
                    try:
                        callback(result)
                    except Exception as exc:
                        self.error(exc)
                elif kind == "error":
                    self.busy = False
                    if self.record_state == "starting":
                        self.record_state = "idle"
                        self.record_controls(True)
                        self.state_text.set("● 啟動失敗 · 請檢查裝置")
                    elif self.record_state == "stopping":
                        # Keep a failed stop retryable; never claim safe closure.
                        self.record_state = "recording"
                        self.stop_button.configure(state="normal")
                    self.refresh_button.configure(state="normal" if self.record_state == "idle" else "disabled")
                    self.error(value)
                elif kind == "hotkey":
                    self.take_shot() if value == "screenshot" else self.stop_recording()
                elif kind == "shot_finished":
                    self.shot_busy = False
                elif kind == "warning":
                    self.status.set(value)
        except queue.Empty:
            pass
        if self.record_state == "recording" and self.capture:
            self.clock_text.set(timestamp(self.recording.elapsed()))
            for source, meter in self.meters.items():
                meter["value"] = min(100, self.capture.levels.get(source, 0) * 500)
            if self.capture.error:
                self.status.set(self.capture.error)
                self.stop_recording()
            elif time.monotonic() - self.health_check > 5:
                self.health_check = time.monotonic()
                try:
                    if shutil.disk_usage(self.base).free < 200 * 1024 ** 2:
                        self.capture.error = "剩餘空間少於 200 MB，已停止收音並保存現有資料。"
                        self.stop_recording()
                    elif any(not stream.is_active() for stream in self.capture.streams):
                        self.capture.error = "收音裝置意外停止，已保存可用片段。請重新選擇裝置。"
                        self.stop_recording()
                    else:
                        now = time.perf_counter()
                        stale = [s for s in self.capture.selections if now - self.capture.last_callback.get(s, self.recording.origin) > 8]
                        for source in stale:
                            if source not in self.missing_notified:
                                self.status.set(f"{SOURCE_LABELS[source]} 超過 8 秒未收到音訊資料。系統靜音時可能正常；請確認裝置。")
                                self.recording.event("audio_no_data_warning", source=source)
                                self.missing_notified.add(source)
                        self.missing_notified.intersection_update(stale)
                except Exception as exc:
                    self.capture.error = f"收音狀態檢查失敗：{exc}"
                    self.stop_recording()
        if self.player.playing and not self.seeking:
            self.seek.set(self.player.position)
            self.play_time.set(timestamp(self.player.position))
        if self.player.error:
            error, self.player.error = self.player.error, None
            self.error(error)
        self.root.after(100, self.poll)

    def close(self):
        if self.record_state != "idle":
            if self.record_state == "recording":
                self.stop_recording()
            self.status.set("正在停止並保存。保存完成後，請再關閉視窗。")
            return
        if self.busy or self.shot_busy:
            self.status.set("仍有處理工作；請等候完成，或先取消轉錄。")
            return
        try:
            self.player.stop()
            if self.hotkeys:
                self.hotkeys.close()
            self.root.destroy()
        except Exception as exc:
            self.error(exc)
