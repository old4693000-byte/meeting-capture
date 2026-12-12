import argparse
import ctypes
import hashlib
import sys
import traceback
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="本機會議記錄工具")
    parser.add_argument("--transcribe", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--diagnostics", action="store_true")
    parser.add_argument("--startup-check", action="store_true", help="Open UI without recording; validate widgets, then close")
    args = parser.parse_args()
    if args.transcribe:
        if not args.model:
            parser.error("--model is required")
        from .transcribe import run
        run(args.transcribe, args.model)
        return
    from .app import APP_ROOT
    if args.demo:
        from .demo import create_demo
        print(create_demo(APP_ROOT / "meetings").path)
        return
    if args.diagnostics:
        import importlib.metadata as metadata
        import json
        from .audio import devices
        mics, outputs, api = devices()
        print(json.dumps({"python": sys.version, "microphones": mics, "loopbacks": outputs,
                          "packages": {p: metadata.version(p) for p in ["numpy", "Pillow", "PyAudioWPatch", "mss", "opencc-python-reimplemented"]},
                          "capture_started": False}, ensure_ascii=False, indent=2))
        return
    from . import screen
    screen.dpi_awareness()
    # A second launch cannot recover files that this instance is still writing.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    name = "Local\\MeetingCapture_" + hashlib.sha256(str(APP_ROOT).encode()).hexdigest()[:20]
    mutex = kernel.CreateMutexW(None, False, name)
    if ctypes.get_last_error() == 183:
        ctypes.windll.user32.MessageBoxW(None, "會議留影已經開啟，請切換到現有視窗。", "會議留影", 0)
        return
    import tkinter as tk
    from .app import App
    root = tk.Tk()
    app = App(root)
    if args.startup_check:
        root.withdraw()
        attempts = [0]
        def check():
            attempts[0] += 1
            if app.targets and app.mics and app.outputs:
                import json
                print(json.dumps({"startup": "PASS", "microphones": len(app.mics), "loopbacks": len(app.outputs),
                                  "targets": len(app.targets), "hotkey_conflicts": app.hotkeys.errors,
                                  "record_state": app.record_state, "capture": app.capture is not None}), flush=True)
                app.close()
            elif attempts[0] > 50:
                print("startup: FAIL - timed out waiting for device enumeration", flush=True)
                app.close()
            else:
                root.after(100, check)
        root.after(200, check)
    root.mainloop()
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle(mutex)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        text = traceback.format_exc()
        base = Path(__file__).resolve().parent.parent
        (base / "startup-error.log").write_text(text, encoding="utf-8")
        if sys.stderr:
            print(text, file=sys.stderr)
        if sys.executable.lower().endswith("pythonw.exe"):
            ctypes.windll.user32.MessageBoxW(None, "啟動失敗，請查看 startup-error.log 或執行 Setup.ps1。", "會議留影", 16)
        sys.exit(1)
