"""Read the current composer geometry through Windows UI Automation."""

import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path


class ComposerLocator:
    def __init__(self, script):
        self.script = script
        self.process = None
        self.pending = None
        self.cached = None
        self.next_probe = 0.0
        self.results = queue.SimpleQueue()

    def _start(self):
        reader = self.script.with_name("composer-reader.exe")
        if reader.is_file():
            command = [str(reader)]
        else:
            installed = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PowerShell/7/pwsh.exe"
            managed = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/native/powershell/pwsh.exe"
            executable = next((path for path in (installed, managed) if path.is_file()), None)
            if not executable:
                return False
            command = [str(executable), "-NoProfile", "-NonInteractive", "-File", str(self.script)]
        try:
            self.process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError:
            return False
        self.results = queue.SimpleQueue()
        threading.Thread(target=self._read_lines, args=(self.process.stdout, self.results), daemon=True).start()
        return True

    @staticmethod
    def _read_lines(stream, results):
        with stream:
            for line in stream:
                try:
                    result = json.loads(line)
                    if isinstance(result, dict):
                        results.put(result)
                except ValueError:
                    continue

    def poll(self, window, bounds):
        now = time.monotonic()
        key = window, bounds
        while not self.results.empty():
            result = self.results.get_nowait()
            if self.pending and result.get("window") == self.pending[0][0]:
                self.cached = self.pending[0], now, result.get("anchor")
                self.pending = None
        if self.pending and now - self.pending[1] > 2.5:
            self.close()
            self.next_probe = now + 3
        if not self.pending and now >= self.next_probe:
            if not self.process or self.process.poll() is not None:
                self.close()
                if not self._start():
                    self.next_probe = now + 4
                    return None
            try:
                self.process.stdin.write(str(window) + "\n")
                self.process.stdin.flush()
                self.pending = key, now
                self.next_probe = now + .55
            except OSError:
                self.close()
                self.next_probe = now + 3
        if self.cached and self.cached[0] == key and now - self.cached[1] < 1.6:
            return self.cached[2]
        return None

    def close(self):
        if self.process:
            if self.process.poll() is None:
                self.process.kill()
            self.process.stdin.close()
            try:
                self.process.wait(timeout=.5)
            except subprocess.TimeoutExpired:
                pass
        self.process = None
        self.pending = None
        self.cached = None
