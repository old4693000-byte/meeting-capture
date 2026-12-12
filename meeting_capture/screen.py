"""Win32 screen selection. Pixels are read only by an explicit capture call."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import os
import threading
import time
import uuid

from PIL import Image


def dpi_awareness():
    try:
        ct.windll.user32.SetProcessDpiAwarenessContext(ct.c_void_p(-4))
    except (AttributeError, OSError):
        pass


def window_api():
    user = ct.WinDLL("user32", use_last_error=True)
    user.GetWindowTextLengthW.argtypes = [wt.HWND]
    user.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
    user.IsWindowVisible.argtypes = [wt.HWND]
    user.IsWindow.argtypes = [wt.HWND]
    user.IsIconic.argtypes = [wt.HWND]
    user.GetWindowRect.argtypes = [wt.HWND, ct.POINTER(wt.RECT)]
    return user


def targets():
    import mss
    result = []
    with mss.mss() as sct:
        for index, monitor in enumerate(sct.monitors[1:], 1):
            result.append({"kind": "monitor", "label": f"螢幕 {index} · {monitor['width']} × {monitor['height']}",
                           "rect": dict(monitor)})
    user = window_api()
    callback_type = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    @callback_type
    def callback(hwnd, _):
        if user.IsWindowVisible(hwnd):
            size = user.GetWindowTextLengthW(hwnd)
            if size:
                title = ct.create_unicode_buffer(size + 1)
                user.GetWindowTextW(hwnd, title, size + 1)
                result.append({"kind": "window", "hwnd": int(hwnd), "label": f"視窗 · {title.value}"})
        return True

    user.EnumWindows.argtypes = [callback_type, wt.LPARAM]
    user.EnumWindows(callback, 0)
    return result


def window_image(hwnd):
    user = window_api()
    if not user.IsWindow(hwnd) or user.IsIconic(hwnd):
        raise RuntimeError("選取的視窗已關閉或最小化，請還原視窗後再截圖。")
    rect = wt.RECT()
    if not user.GetWindowRect(hwnd, ct.byref(rect)):
        raise ct.WinError(ct.get_last_error())
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0 or width * height > 40_000_000:
        raise RuntimeError("視窗尺寸無法擷取")
    user.GetWindowDC.argtypes = [wt.HWND]
    user.GetWindowDC.restype = wt.HDC
    user.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    gdi = ct.WinDLL("gdi32", use_last_error=True)
    gdi.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi.CreateCompatibleDC.restype = wt.HDC
    gdi.CreateCompatibleBitmap.argtypes = [wt.HDC, ct.c_int, ct.c_int]
    gdi.CreateCompatibleBitmap.restype = wt.HBITMAP
    gdi.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
    gdi.SelectObject.restype = wt.HANDLE
    gdi.DeleteObject.argtypes = [wt.HANDLE]
    gdi.DeleteDC.argtypes = [wt.HDC]

    class Header(ct.Structure):
        _fields_ = [("size", wt.DWORD), ("width", wt.LONG), ("height", wt.LONG),
                    ("planes", wt.WORD), ("bits", wt.WORD), ("compression", wt.DWORD),
                    ("image_size", wt.DWORD), ("x", wt.LONG), ("y", wt.LONG),
                    ("used", wt.DWORD), ("important", wt.DWORD)]

    gdi.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ct.c_void_p, ct.POINTER(Header), wt.UINT]
    dc = user.GetWindowDC(hwnd)
    memory = gdi.CreateCompatibleDC(dc)
    bitmap = gdi.CreateCompatibleBitmap(dc, width, height)
    previous = gdi.SelectObject(memory, bitmap)
    try:
        if not user.PrintWindow(hwnd, memory, 2):
            raise RuntimeError("這個視窗不支援背景擷取；請改選螢幕。")
        gdi.SelectObject(memory, previous)
        previous = None
        header = Header(ct.sizeof(Header), width, -height, 1, 32, 0, width * height * 4, 0, 0, 0, 0)
        pixels = ct.create_string_buffer(width * height * 4)
        if gdi.GetDIBits(memory, bitmap, 0, height, pixels, ct.byref(header), 0) != height:
            raise RuntimeError("視窗圖片讀取失敗")
        image = Image.frombytes("RGB", (width, height), pixels.raw, "raw", "BGRX")
        if not image.getbbox():
            raise RuntimeError("視窗傳回全黑圖片，可能不支援擷取；請改選螢幕。")
        return image
    finally:
        if previous:
            gdi.SelectObject(memory, previous)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user.ReleaseDC(hwnd, dc)


def capture(session, target):
    before = session.elapsed()
    if target["kind"] == "window":
        picture = window_image(target["hwnd"])
    else:
        import mss
        with mss.mss() as sct:
            frame = sct.grab(target["rect"])
            picture = Image.frombytes("RGB", frame.size, frame.rgb)
    after = session.elapsed()
    at = (before + after) / 2
    relative = f"screenshots/{int(at * 1000):010}_{uuid.uuid4().hex[:6]}.png"
    path = session.path / relative
    temporary = path.with_suffix(".tmp")
    picture.save(temporary, format="PNG")
    os.replace(temporary, path)
    return session.event("screenshot", at, file=relative, target=target["label"],
                         capture_started=before, capture_finished=after)


class Hotkeys:
    def __init__(self, callback):
        self.callback = callback
        self.thread_id = None
        self.ready = threading.Event()
        self.errors = []
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.ready.wait(2)

    def _run(self):
        user = ct.windll.user32
        self.thread_id = ct.windll.kernel32.GetCurrentThreadId()
        registered = []
        for id_, key in [(1, ord("S")), (2, ord("Q"))]:
            if user.RegisterHotKey(None, id_, 0x4000 | 0x0001 | 0x0002, key):
                registered.append(id_)
            else:
                self.errors.append("Ctrl+Alt+" + chr(key))
        self.ready.set()
        message = wt.MSG()
        try:
            while user.GetMessageW(ct.byref(message), None, 0, 0) > 0:
                if message.message == 0x0312:
                    self.callback("screenshot" if message.wParam == 1 else "stop")
        finally:
            for id_ in registered:
                user.UnregisterHotKey(None, id_)

    def close(self):
        if self.thread_id:
            ct.windll.user32.PostThreadMessageW(self.thread_id, 0x0012, 0, 0)
            self.thread.join(timeout=2)
