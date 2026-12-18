"""Identify the packaged Codex window and position the companion in physical pixels."""

import ctypes
import math
import os
from collections import Counter
from ctypes import wintypes
from pathlib import PureWindowsPath


LAUNCHER_WIDTH = 270
LAUNCHER_HEIGHT = 28
FULL_LAUNCHER_MIN_WIDTH = 220
COMPACT_LAUNCHER_WIDTH = 76
COMPACT_LAUNCHER_MIN_WIDTH = 58


def app_process_path(image, program_files, local_app_data):
    path = PureWindowsPath(image)
    store = PureWindowsPath(program_files) / "WindowsApps"
    if path.is_relative_to(store):
        parts = path.relative_to(store).parts
        return (len(parts) == 3 and parts[0].lower().startswith("openai.codex_")
                and parts[1].lower() == "app" and parts[2].lower() in {"chatgpt.exe", "codex.exe"})
    portable = PureWindowsPath(local_app_data) / "OpenAI" / "Codex"
    return path in {portable / "Codex.exe", portable / "app" / "Codex.exe", portable / "app" / "ChatGPT.exe"}


def composer_position(window, composer, row, controls, scale, desired_height, expanded):
    left, top, right, bottom = composer
    if not (window[0] <= left < right <= window[2] and window[1] <= top < bottom <= window[3]):
        return None
    if expanded:
        width = min(456, math.floor((right - left) / scale))
        lower_edge = top - math.ceil(6 * scale)
        height = min(desired_height, math.floor((lower_edge - window[1] - 10 * scale) / scale))
        if width < 250 or height < 100:
            return None
        return left + (right - left - round(width * scale)) // 2, lower_edge - round(height * scale), width, height

    row_left, row_top, row_right, row_bottom = row
    if not (left <= row_left < row_right <= right and top <= row_top < row_bottom <= bottom):
        return None
    padding = math.ceil(4 * scale)
    blocked = sorted((max(row_left, a - padding), min(row_right, c + padding))
                     for a, b, c, d in controls
                     if a < row_right and c > row_left and b < row_bottom and d > row_top)
    cursor = row_left + padding
    gaps = []
    for start, end in blocked + [(row_right - padding, row_right)]:
        if cursor < start:
            gaps.append((cursor, start))
        cursor = max(cursor, end)
    if not gaps:
        return None
    start, end = max(gaps, key=lambda gap: gap[1] - gap[0])
    # The native context badge can appear just left of the model selector between probes.
    end -= math.ceil(28 * scale)
    width = min(LAUNCHER_WIDTH, math.floor((end - start) / scale))
    height = min(desired_height, LAUNCHER_HEIGHT, math.floor((row_bottom - row_top) / scale))
    if width < COMPACT_LAUNCHER_MIN_WIDTH or height < 23:
        return None
    if width < FULL_LAUNCHER_MIN_WIDTH:
        width = min(width, COMPACT_LAUNCHER_WIDTH)
    x = start + (end - start - round(width * scale)) // 2
    y = row_top + (row_bottom - row_top - round(height * scale)) // 2
    return x, y, width, height


class CodexWindow:
    def __init__(self):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        self.gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        self.user.GetForegroundWindow.restype = wintypes.HWND
        self.user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        self.user.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.user.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        self.user.IsWindowVisible.argtypes = (wintypes.HWND,)
        self.user.IsIconic.argtypes = (wintypes.HWND,)
        self.user.GetDpiForWindow.argtypes = (wintypes.HWND,)
        self.user.GetDpiForWindow.restype = wintypes.UINT
        self.user.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT)
        self.user.GetDC.argtypes = (wintypes.HWND,)
        self.user.GetDC.restype = wintypes.HDC
        self.user.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
        self.gdi.GetPixel.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int)
        self.gdi.GetPixel.restype = wintypes.DWORD
        self.dwm.DwmSetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        self.kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        )
        self.kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        self.local = os.environ.get("LOCALAPPDATA", "")

    def foreground(self):
        return self.user.GetForegroundWindow()

    def pid(self, window):
        value = wintypes.DWORD()
        if window:
            self.user.GetWindowThreadProcessId(window, ctypes.byref(value))
        return value.value

    def is_target(self, window):
        if not window or not self.user.IsWindowVisible(window) or self.user.IsIconic(window):
            return False
        class_name = ctypes.create_unicode_buffer(64)
        self.user.GetClassNameW(window, class_name, len(class_name))
        if class_name.value != "Chrome_WidgetWin_1":
            return False
        process = self.kernel.OpenProcess(0x1000, False, self.pid(window))
        if not process:
            return False
        try:
            path = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(path))
            return bool(self.kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(length))
                        and app_process_path(path.value, self.program_files, self.local))
        finally:
            self.kernel.CloseHandle(process)

    def bounds(self, window):
        rect = wintypes.RECT()
        if not self.user.GetWindowRect(window, ctypes.byref(rect)):
            return None
        scale = (self.user.GetDpiForWindow(window) or 96) / 96
        return (rect.left, rect.top, rect.right, rect.bottom), scale

    def move(self, window, x, y):
        # Keep Qt in charge of size and z-order. Coordinates are native screen pixels.
        self.user.SetWindowPos(window, None, x, y, 0, 0, 0x0015)

    def place(self, window, x, y, width, height):
        # Resize and move the popup together, preserving z-order and activation.
        return self.user.SetWindowPos(window, None, x, y, width, height, 0x0014)

    def remove_frame(self, window):
        no_border = wintypes.DWORD(0xFFFFFFFE)
        self.dwm.DwmSetWindowAttribute(window, 34, ctypes.byref(no_border), ctypes.sizeof(no_border))

    def composer_color(self, composer, row, scale):
        left, _, right, bottom = composer
        # Read the padding below the toolbar, away from editable text and the launcher.
        rows = [row[3] + math.ceil(offset * scale) for offset in (2, 4)]
        rows = [y for y in rows if y <= bottom - 2]
        if not rows:
            return None
        middle = (left + right) // 2
        xs = [middle + round(offset * scale) for offset in (-56, -28, 0, 28, 56)]
        device = self.user.GetDC(None)
        if not device:
            return None
        try:
            colors = Counter(self.gdi.GetPixel(device, x, y) for y in rows for x in xs)
        finally:
            self.user.ReleaseDC(None, device)
        colors.pop(0xFFFFFFFF, None)
        if not colors:
            return None
        pixel, count = colors.most_common(1)[0]
        if count * 2 <= len(rows) * len(xs):
            return None
        red, green, blue = (pixel >> shift & 255 for shift in (0, 8, 16))
        return {"background": f"#{red:02x}{green:02x}{blue:02x}",
                "dark": .2126 * red + .7152 * green + .0722 * blue < 125}
