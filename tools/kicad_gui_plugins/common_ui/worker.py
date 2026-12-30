"""Thread-safe background task runner for wxPython + KiCad IPC plugins."""

from __future__ import annotations

import threading
import traceback
from typing import Any, Callable


class BackgroundTaskRunner:
    """Runs blocking CLI/IPC/SPICE/solver calls off the wx UI thread and posts results via `wx.CallAfter`."""

    def __init__(self, on_status: Callable[[str], None] | None = None) -> None:
        self._on_status = on_status
        self._active_threads: list[threading.Thread] = []

    def run(
        self,
        fn: Callable[..., Any],
        *,
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception, str], None] | None = None,
        status_text: str = "Working...",
        synchronous: bool = False,
    ) -> threading.Thread | None:
        """Execute `fn` on a daemon thread (or synchronously in headless tests)."""
        kw = dict(kwargs or {})
        if self._on_status and status_text:
            self._post(self._on_status, status_text)

        if synchronous:
            try:
                res = fn(*args, **kw)
                if on_success:
                    on_success(res)
            except Exception as exc:
                if on_error:
                    on_error(exc, traceback.format_exc())
            return None

        def _target() -> None:
            try:
                res = fn(*args, **kw)
            except Exception as exc:
                tb = traceback.format_exc()
                if on_error:
                    self._post(on_error, exc, tb)
            else:
                if on_success:
                    self._post(on_success, res)

        t = threading.Thread(target=_target, daemon=True)
        self._active_threads.append(t)
        t.start()
        return t

    @staticmethod
    def _post(cb: Callable[..., Any], *args: Any) -> None:
        try:
            import wx

            if wx.GetApp() is not None:
                wx.CallAfter(cb, *args)
                return
        except Exception:
            pass
        cb(*args)
