"""Windows companion for the approved Codex quota panel."""

import argparse
import ctypes
import json
import math
import os
import subprocess
import sys
import time
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from usage import FIVE_HOUR_SECONDS, AccountSnapshot, QuotaHistory, read_account


ROOT = Path(__file__).resolve().parent
CHINA = timezone(timedelta(hours=8), name="Asia/Shanghai")
PLOT_LOOKBACK_SECONDS = 24 * 60 * 60
POPUP_CARD_WIDTH = 456
POPUP_INITIAL_CARD_HEIGHT = 480
POPUP_SHADOW_MARGIN = 16  # CSS px above and alongside the card.
POPUP_BOTTOM_SHADOW_MARGIN = 6  # Fit the gap above the composer.
POPUP_CLOSE_FALLBACK_MS = 560
WIDGET_ALREADY_RUNNING = 2


class MonitorInfo(ctypes.Structure):
    _fields_ = (
        ("size", wintypes.DWORD), ("monitor", wintypes.RECT),
        ("work", wintypes.RECT), ("flags", wintypes.DWORD),
    )


def monitor_work_area(user, x, y):
    monitor = user.MonitorFromPoint(wintypes.POINT(x, y), 2)  # Nearest monitor.
    info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    if monitor and user.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return info.work.left, info.work.top, info.work.right, info.work.bottom
    return None


def popup_card_space(center_x, bottom, width, max_height, scale, work_area):
    left, top, right, work_bottom = work_area
    margin = round(POPUP_SHADOW_MARGIN * scale)
    left += margin
    right -= margin
    bottom = min(bottom, work_bottom - round(POPUP_BOTTOM_SHADOW_MARGIN * scale))
    width = min(width, math.floor((right - left) / scale))
    max_height = min(max_height, math.floor((bottom - top - margin) / scale))
    if width < 250 or max_height < 100:
        return None
    width_px = round(width * scale)
    x = max(left, min(center_x - width_px // 2, right - width_px))
    return x, bottom, width, max_height, scale


def popup_window_geometry(card_space, card_height):
    x, bottom, width, max_height, scale = card_space
    margin = round(POPUP_SHADOW_MARGIN * scale)
    bottom_margin = round(POPUP_BOTTOM_SHADOW_MARGIN * scale)
    width_px = round(width * scale)
    height_px = round(min(card_height, max_height) * scale)
    return x - margin, bottom - height_px - margin, width_px + 2 * margin, height_px + margin + bottom_margin


def popup_viewport_style():
    return f"""
        html[data-popup-slide] #codex-quota-charts {{
            --cq-popup-shadow: {POPUP_SHADOW_MARGIN}px;
            --cq-popup-bottom-shadow: {POPUP_BOTTOM_SHADOW_MARGIN}px;
        }}
    """


def check_data():
    key, result = read_account(datetime.now(CHINA).date())
    availability = {
        "account": bool(key),
        "weeklyQuota": result.get("weekly") is not None,
        "fiveHourQuota": result.get("five_hour") is not None,
        "resetCardCount": result.get("cards", (None, None))[0] is not None,
        "officialTodayToken": bool(result.get("days") and result["days"][-1][1] is not None),
        "accountTokenDaysAvailable": sum(value is not None for _, value in result.get("days", [])),
        "accountTotalToken": result.get("total_tokens") is not None,
    }
    print(json.dumps(availability))
    return 0 if availability["account"] and availability["weeklyQuota"] else 1


def chart_data(history, scope, quota, estimate, now, start):
    samples = history.samples(scope, quota)
    # Keep the nearest sample before the display boundary so the line can cross it.
    first = max(0, bisect_left(samples, (start,)) - 1)
    return {
        "window_seconds": history.window_seconds,
        "plot_start": start,
        "quota": asdict(quota) if quota else None,
        "estimate": asdict(estimate) if estimate else None,
        "points": [(stamp, value) for stamp, value in samples[first:] if stamp <= now],
    }


def launch(preview):
    for key in ("QTWEBENGINE_REMOTE_DEBUGGING", "QTWEBENGINE_DISABLE_SANDBOX", "QTWEBENGINE_CHROMIUM_FLAGS"):
        os.environ.pop(key, None)
    from PySide6.QtCore import QLockFile, QObject, QPointF, QRectF, QSettings, QTimer, QUrl, Qt, Signal, Slot
    from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPen, QPolygonF, QRegion, QShortcut
    from PySide6.QtWebChannel import QWebChannel
    from PySide6.QtWebEngineCore import (
        QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings, QWebEngineUrlRequestInterceptor,
    )
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QPushButton, QStyle, QSystemTrayIcon

    from composer_locator import ComposerLocator
    from window_target import FULL_LAUNCHER_MIN_WIDTH, LAUNCHER_HEIGHT, LAUNCHER_WIDTH, CodexWindow, composer_position

    data_dir = Path(os.environ["LOCALAPPDATA"]) / "CodexQuotaHud"
    data_dir.mkdir(exist_ok=True)
    popup_url = QUrl.fromLocalFile(str(ROOT / "panel.html"))
    popup_url.setQuery("layout=popup&slide=1")
    assets = {QUrl.fromLocalFile(str(ROOT / name)).toString() for name in ("panel.css", "panel.js")}
    assets.add(popup_url.toString())
    bridge_script = QUrl("qrc:///qtwebchannel/qwebchannel.js")

    class LocalResources(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, request):
            url = request.requestUrl()
            if url.toString() not in assets and url != bridge_script and url != QUrl("about:blank"):
                request.block(True)

    class LocalPage(QWebEnginePage):
        def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
            return is_main_frame and (url == popup_url or url == QUrl("about:blank"))

        def createWindow(self, window_type):
            return None

    class PopupView(QWebEngineView):
        resized = Signal()

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self.resized.emit()

    class Bridge(QObject):
        @Slot(int)
        def resize(self, height):
            hud.set_height(height)

        @Slot()
        def closePopup(self):
            QTimer.singleShot(0, lambda: hud.toggle_popup(False))

        @Slot(bool, int)
        def popupSlideFinished(self, expanded, revision):
            hud.popup_slide_finished(expanded, revision)

        @Slot(int)
        def popupSlideReady(self, revision):
            hud.popup_slide_ready(revision)

        @Slot(int)
        def setPopupMaskHeight(self, height):
            hud.popup_mask_height = max(0, height)
            hud.apply_popup_mask()

        @Slot(bool, int)
        def setFiveHourVisible(self, visible, revision):
            hud.set_five_hour_visible(visible, revision)

    class Launcher(QPushButton):
        def __init__(self):
            super().__init__()
            self.setObjectName("quotaLauncher")
            self.expanded = False
            self.meter_font = QFont("Microsoft YaHei")
            self.meter_font.setPixelSize(12)
            self.meter_font.setWeight(QFont.Weight.DemiBold)
            self.small_meter_font = QFont(self.meter_font)
            self.small_meter_font.setPixelSize(10)
            self.date_font = QFont("Microsoft YaHei")
            self.date_font.setPixelSize(12)
            self.small_date_font = QFont(self.date_font)
            self.small_date_font.setPixelSize(11)
            self.usage = None
            self.set_usage(None, 0, None)
            self.set_appearance({"background": "#f2f4f8", "dark": False})

        def set_appearance(self, appearance):
            dark = appearance["dark"]
            self.background = QColor(appearance["background"])
            self.surface = self.background.lighter(106) if dark else self.background.darker(102)
            self.border = QColor("#666766" if dark else "#c1c4ca")
            self.foreground = QColor("#edf2fa" if dark else "#172132")
            self.muted = QColor("#c1c4c9" if dark else "#545b68")
            self.meter_border = QColor("#758980" if dark else "#829c90")
            self.meter_track = QColor("#303834" if dark else "#e6ece9")
            self.meter_fill = QColor("#497963" if dark else "#a9ddc5")
            self.warning_meter_border = QColor("#b18c51" if dark else "#ae864b")
            self.warning_meter_fill = QColor("#80612f" if dark else "#efd09b")
            self.warning_ink = QColor("#f2b86f" if dark else "#92530f")
            self.reset_ink = QColor("#8bd8c7" if dark else "#1a665d")
            self.reset_icon_ink = QColor("#a8dfd1" if dark else "#377c6e")
            self.update()

        def paintEvent(self, event):
            painter = QPainter(self)
            painter.fillRect(self.rect(), self.background)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(self.muted if self.hasFocus() else self.border, 1))
            painter.setBrush(self.surface)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 7, 7)

            remaining, amount, reset_time, exhaustion, warning, _ = self.usage
            center_y = self.height() / 2
            chevron_x = self.width() - 13
            show_dates = self.width() >= FULL_LAUNCHER_MIN_WIDTH
            date_font = self.small_date_font if self.width() < 245 else self.date_font
            painter.setFont(date_font)
            metrics = painter.fontMetrics()
            icon_spacing, group_gap, meter_gap = 11, 8, 8
            reset_width = icon_spacing + metrics.horizontalAdvance(reset_time)
            dates_width = reset_width
            if exhaustion:
                dates_width += group_gap + icon_spacing + metrics.horizontalAdvance(exhaustion)
            meter_left = 8
            date_space = meter_gap + dates_width if show_dates else 0
            meter_width = min(70, chevron_x - 9 - meter_left - date_space)
            meter_border = self.warning_meter_border if warning else self.meter_border
            meter = QRectF(meter_left, center_y - 8, meter_width, 16)
            painter.setPen(QPen(meter_border, 1))
            painter.setBrush(self.meter_track)
            painter.drawRoundedRect(meter, 3.5, 3.5)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(meter_border)
            painter.drawRoundedRect(QRectF(meter.right() + 1, meter.center().y() - 2.5, 3, 5), 1, 1)
            if remaining:
                fill = meter.adjusted(1.5, 1.5, -1.5, -1.5)
                fill.setWidth(fill.width() * remaining / 100)
                painter.setBrush(self.warning_meter_fill if warning else self.meter_fill)
                painter.drawRoundedRect(fill, 2.5, 2.5)
            painter.setFont(self.small_meter_font if meter_width < 39 else self.meter_font)
            painter.setPen(self.foreground)
            painter.drawText(meter, Qt.AlignmentFlag.AlignCenter, amount)

            if show_dates:
                painter.setFont(date_font)
                date_left = meter.right() + meter_gap
                baseline = center_y + (metrics.ascent() - metrics.descent()) / 2
                self.paint_reset_icon(painter, date_left + 4, center_y)
                painter.setPen(self.muted)
                painter.drawText(QPointF(date_left + icon_spacing, baseline), reset_time)
                if exhaustion:
                    ink = self.warning_ink if warning else self.reset_ink
                    forecast_left = date_left + reset_width + group_gap
                    divider_x = forecast_left - group_gap / 2
                    painter.setPen(QPen(self.border, 1))
                    painter.drawLine(QPointF(divider_x, center_y - 5), QPointF(divider_x, center_y + 5))
                    self.paint_forecast_icon(painter, forecast_left + 4, center_y)
                    painter.setPen(ink)
                    painter.drawText(QPointF(forecast_left + icon_spacing, baseline), exhaustion)

            painter.setPen(QPen(self.muted, 1.4, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            direction = -1 if self.expanded else 1
            painter.drawPolyline(QPolygonF([QPointF(chevron_x - 4, center_y + 2 * direction),
                                            QPointF(chevron_x, center_y - 2 * direction),
                                            QPointF(chevron_x + 4, center_y + 2 * direction)]))
            painter.end()

        def paint_reset_icon(self, painter, x, y):
            painter.setPen(QPen(self.reset_icon_ink, 1.05, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawArc(QRectF(x - 3.8, y - 3.8, 7.6, 7.6), 15 * 16, 285 * 16)
            painter.drawPolyline(QPolygonF([QPointF(x + 3.7, y - 3.7), QPointF(x + 3.7, y - 1),
                                            QPointF(x + 1.1, y - 1)]))

        def paint_forecast_icon(self, painter, x, y):
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(self.warning_ink, 1.05, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawEllipse(QPointF(x, y), 4.3, 4.3)
            painter.drawPolyline(QPolygonF([QPointF(x, y - 2.1), QPointF(x, y),
                                            QPointF(x + 1.8, y + 1.1)]))

        def show_open(self, expanded):
            self.expanded = expanded
            self.update()

        def set_usage(self, quota, now, estimate):
            remaining = quota.remaining if quota and now < quota.reset_at else None
            amount = f"{round(remaining, 1):g}%" if remaining is not None else "—"
            reset_time = datetime.fromtimestamp(quota.reset_at, CHINA).strftime("%m/%d %H:%M") if quota else "—"
            empty_at = estimate.empty_at if remaining is not None and estimate else None
            warning = remaining == 0 or (empty_at is not None and empty_at < quota.reset_at)
            exhaustion = ""
            detail = ""
            if remaining == 0:
                exhaustion = "已耗尽"
                detail = "本周额度已耗尽"
            elif empty_at is not None:
                exhaustion = datetime.fromtimestamp(empty_at, CHINA).strftime("%m/%d %H:%M")
                if warning:
                    detail = f"预计耗尽 {exhaustion}，早于重置"
                elif empty_at > quota.reset_at:
                    detail = f"可撑到重置。若不重置，推算耗尽 {exhaustion}"
                else:
                    detail = f"预计耗尽 {exhaustion}，与重置同一时刻"
                if estimate.idle_seconds:
                    detail = "含空闲用时 · " + detail
                elif estimate.using_last_rate and not estimate.uses_long_window:
                    detail = "按上次速率 · " + detail
            usage = (remaining, amount, reset_time, exhaustion, warning, detail)
            if usage != self.usage:
                self.usage = usage
                text = ["周额度 " + amount, "重置 " + reset_time]
                if detail:
                    text.append(detail)
                self.setAccessibleName("，".join(text))
                self.setToolTip("\n".join(text))
                self.update()

    class Hud:
        def __init__(self):
            self.history = QuotaHistory(data_dir / "weekly-history.json")
            self.five_hour_history = QuotaHistory(
                data_dir / "five-hour-history.json", window_seconds=FIVE_HOUR_SECONDS, forecast_seconds=3600,
            )
            self.preferences = QSettings(str(data_dir / "preferences.ini"), QSettings.Format.IniFormat)
            self.account = AccountSnapshot()
            self.account_revision = 0
            self.win = CodexWindow()
            self.win.user.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
            self.win.user.MonitorFromPoint.restype = wintypes.HMONITOR
            self.win.user.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))
            self.locator = ComposerLocator(ROOT / "composer.ps1")
            self.jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="quota-hud")
            self.account_job = None
            self.next_account = 0
            self.target = None
            self.popup_card_height = POPUP_INITIAL_CARD_HEIGHT
            self.expanded = False
            self.popup_requested = False
            self.ready = False
            self.popup_height_ready = False
            self.current_json = None
            self.popup_space = None
            self.popup_geometry = None
            self.popup_mask_height = 0
            self.popup_mask = None
            self.popup_revision = 0
            self.appearance = None
            self.pending_appearance = None
            self.next_theme = 0
            self.launcher_position = None
            self.profile = QWebEngineProfile(app)
            self.interceptor = LocalResources(self.profile)
            self.profile.setUrlRequestInterceptor(self.interceptor)
            self.view = Launcher()
            self.setup_window(self.view, "Codex Quota HUD", LAUNCHER_WIDTH, LAUNCHER_HEIGHT)
            self.view.clicked.connect(lambda: self.toggle_popup(not self.popup_requested))
            self.escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.view)
            self.escape.activated.connect(lambda: self.toggle_popup(False))
            self.popup = self.build_popup()
            self.popup.resized.connect(self.apply_popup_mask)

            self.tray = QSystemTrayIcon(app.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon), app)
            self.tray.setToolTip("Codex 用量与额度")
            self.menu = QMenu()
            self.menu.addAction("立即同步", self.refresh)
            self.menu.addSeparator()
            self.menu.addAction("退出用量小窗", app.quit)
            self.tray.setContextMenu(self.menu)
            self.tray.show()

            self.timer = QTimer(app)
            self.timer.setInterval(300)
            self.timer.timeout.connect(self.tick)
            self.timer.start()
            if preview:
                area = self.view.screen().availableGeometry()
                self.view.move(area.center().x() - self.view.width() // 2, area.bottom() - 105)
                self.view.show()

        def setup_window(self, view, title, width, height):
            view.setWindowTitle(title)
            view.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                                | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.NoDropShadowWindowHint)
            view.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            view.resize(width, height)
            self.win.remove_frame(int(view.winId()))

        def build_popup(self):
            view = PopupView()
            view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setup_window(view, "Codex Quota HUD details",
                              POPUP_CARD_WIDTH + 2 * POPUP_SHADOW_MARGIN,
                              self.popup_card_height + POPUP_SHADOW_MARGIN + POPUP_BOTTOM_SHADOW_MARGIN)
            page = LocalPage(self.profile, view)
            page.setBackgroundColor(Qt.GlobalColor.transparent)
            view.setPage(page)
            viewport_style = QWebEngineScript()
            viewport_style.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
            viewport_style.setSourceCode("""(() => {
                const style = document.createElement('style');
                style.textContent = """ + json.dumps(popup_viewport_style()) + """;
                document.head.append(style);
            })();""")
            page.scripts().insert(viewport_style)
            for name in (
                "JavascriptCanOpenWindows", "LocalStorageEnabled", "LocalContentCanAccessRemoteUrls",
                "ScreenCaptureEnabled", "FullScreenSupportEnabled", "DnsPrefetchEnabled",
            ):
                page.settings().setAttribute(getattr(QWebEngineSettings.WebAttribute, name), False)
            channel = QWebChannel(page)
            bridge = Bridge(channel)
            channel.registerObject("hud", bridge)
            page.setWebChannel(channel)
            page.loadFinished.connect(self.loaded)
            view.load(popup_url)
            return view

        def loaded(self, ok):
            self.ready = ok
            self.current_json = None
            self.apply_appearance()
            self.render()
            if ok and self.popup_height_ready and self.popup_requested:
                QTimer.singleShot(0, lambda: self.toggle_popup(self.popup_requested))
            if not ok:
                self.tray.showMessage("Codex 用量与额度", "本地面板加载失败")

        def set_height(self, height):
            first_measurement = not self.popup_height_ready
            self.popup_height_ready = True
            height = max(100, height)
            if height != self.popup_card_height:
                self.popup_card_height = height
                self.place_popup()
            if first_measurement and self.ready and self.popup_requested:
                QTimer.singleShot(0, lambda: self.toggle_popup(self.popup_requested))

        def apply_appearance(self):
            if not self.appearance:
                return
            background = QColor(self.appearance["background"])
            popup_fill = background.darker(124).name() if self.appearance["dark"] else background.lighter(105).name()
            payload = json.dumps({**self.appearance, "popupBackground": popup_fill})
            self.view.set_appearance(self.appearance)
            if self.ready:
                self.popup.page().runJavaScript("window.hudSetAppearance?.(" + payload + ")")

        def toggle_popup(self, expanded):
            self.popup_requested = expanded
            if expanded == self.expanded or (expanded and not (self.ready and self.popup_height_ready)):
                return
            self.follow()
            if not self.popup_space:
                self.popup_requested = False
                return
            self.expanded = expanded
            self.view.show_open(expanded)
            self.popup_revision += 1
            revision = self.popup_revision
            if expanded and not self.popup.isVisible():
                self.popup.show()
                self.popup.page().runJavaScript(f"window.hudPreparePopup?.({revision})")
            else:
                self.set_popup_slide(expanded, revision)
                if not expanded:
                    QTimer.singleShot(POPUP_CLOSE_FALLBACK_MS, lambda: self.popup_slide_finished(False, revision))

        def set_popup_slide(self, expanded, revision, animate=True):
            args = json.dumps([expanded, revision, animate])
            self.popup.page().runJavaScript("window.hudSetPopupOpen?.(..." + args + ")")

        def popup_slide_ready(self, revision):
            if revision == self.popup_revision and self.expanded:
                self.set_popup_slide(True, revision)

        def popup_slide_finished(self, expanded, revision):
            if revision == self.popup_revision and not expanded and not self.expanded:
                self.popup.hide()

        def clear_popup(self):
            self.popup_requested = False
            if self.expanded or self.popup.isVisible():
                self.expanded = False
                self.popup.hide()
                self.view.show_open(False)
                if self.ready:
                    self.popup_revision += 1
                    self.set_popup_slide(False, self.popup_revision, animate=False)
            self.popup_space = None

        def place_popup(self):
            if not self.popup_space:
                return
            geometry = popup_window_geometry(self.popup_space, self.popup_card_height)
            if geometry != self.popup_geometry and self.win.place(int(self.popup.winId()), *geometry):
                self.popup_geometry = geometry

        def apply_popup_mask(self):
            height = self.popup.height()
            # A collapsed reset list reserves card space above the visible body.
            content = self.popup_mask_height
            if content:
                content += POPUP_SHADOW_MARGIN + POPUP_BOTTOM_SHADOW_MARGIN
            bounds = (0, height - content, self.popup.width(), content) if 0 < content < height else None
            if bounds != self.popup_mask:
                self.popup_mask = bounds
                if bounds:
                    self.popup.setMask(QRegion(*bounds))
                else:
                    self.popup.clearMask()

        def refresh(self):
            self.next_account = 0

        def dock_popup(self, launcher_bounds, bottom, width, max_height, scale):
            left, top, right, lower = launcher_bounds
            center_x, center_y = (left + right) // 2, (top + lower) // 2
            work_area = monitor_work_area(self.win.user, center_x, center_y)
            self.popup_space = (popup_card_space(center_x, bottom, width, max_height, scale, work_area)
                                if work_area else None)
            if self.popup_space:
                self.place_popup()
            else:
                self.clear_popup()

        def follow(self):
            if preview:
                measured = self.win.bounds(int(self.view.winId()))
                if measured:
                    bounds, scale = measured
                    max_height = self.view.screen().availableGeometry().height()
                    self.dock_popup(bounds, bounds[1] - math.ceil(6 * scale), POPUP_CARD_WIDTH, max_height, scale)
                else:
                    self.clear_popup()
                return
            foreground = self.win.foreground()
            own_window = self.win.pid(foreground) == os.getpid()
            if own_window and self.target:
                if app.activeModalWidget():
                    return
                foreground = self.target[0]
            if not self.win.is_target(foreground):
                self.view.hide()
                self.clear_popup()
                self.target = None
                return
            target = (foreground, self.win.pid(foreground))
            if target != self.target:
                self.clear_popup()
                self.target = target
                self.next_theme = 0
                self.pending_appearance = None
            measured = self.win.bounds(foreground)
            if not measured:
                self.view.hide()
                self.clear_popup()
                return
            bounds, scale = measured
            anchor = self.locator.poll(foreground, bounds)
            placement = None
            if anchor:
                placement = composer_position(bounds, anchor["composer"], anchor["row"], anchor["controls"],
                                              scale, LAUNCHER_HEIGHT, False)
            if not placement:
                self.view.hide()
                self.clear_popup()
                return
            if time.monotonic() >= self.next_theme:
                appearance = self.win.composer_color(anchor["composer"], anchor["row"], scale)
                if appearance and appearance != self.appearance:
                    if self.appearance is None or appearance == self.pending_appearance:
                        self.appearance = appearance
                        self.pending_appearance = None
                        self.apply_appearance()
                    else:
                        self.pending_appearance = appearance
                else:
                    self.pending_appearance = None
                self.next_theme = time.monotonic() + 1.2
            x, y, width, height = placement
            if width != self.view.width() or height != self.view.height():
                self.view.resize(width, height)
            if self.launcher_position != (x, y):
                self.win.move(int(self.view.winId()), x, y)
                self.launcher_position = x, y
            if not self.view.isVisible():
                self.view.show()
            launcher = self.win.bounds(int(self.view.winId()))
            if not launcher:
                self.clear_popup()
                return
            launcher_bounds, popup_scale = launcher
            max_height = math.floor((bounds[3] - bounds[1]) / popup_scale)
            card = composer_position(bounds, anchor["composer"], anchor["row"], anchor["controls"],
                                     popup_scale, max_height, True)
            if card:
                _, top, width, available_height = card
                self.dock_popup(launcher_bounds, top + round(available_height * popup_scale),
                                width, available_height, popup_scale)
            else:
                self.clear_popup()

        def tick(self):
            self.follow()
            when = time.monotonic()
            if self.account_job and self.account_job.done():
                try:
                    key, result = self.account_job.result()
                    if key != self.account.key:
                        self.account_revision += 1
                    self.account.update(key, result)
                    if key and result.get("weekly"):
                        self.history.record(key, result["weekly"], result["at"])
                    if key and result.get("five_hour"):
                        self.five_hour_history.record(key, result["five_hour"], result["at"])
                except (OSError, RuntimeError):
                    self.account.status = "同步失败 · 显示最近数据" if self.account.key else "账号数据暂不可用"
                self.account_job = None
            if self.account_job is None and when >= self.next_account:
                self.account_job = self.jobs.submit(read_account, datetime.now(CHINA).date())
                self.next_account = when + 120
            self.render()

        def set_five_hour_visible(self, visible, revision):
            if revision == self.account_revision and self.account.key and self.account.five_hour:
                self.preferences.setValue(f"fiveHour/{self.account.key}", visible)
                self.preferences.sync()
                self.render()

        def render(self):
            # Refresh time-based chart markers without repainting on every placement check.
            clock = time.time()
            now = int(clock // 5) * 5
            quota = self.account.weekly
            estimate = self.history.forecast(self.account.key, quota, clock) if quota else None
            self.view.set_usage(quota, now, estimate)
            if not self.ready:
                return
            today = datetime.now(CHINA).date()
            dates = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
            account_days = dict(self.account.days)
            five_hour = self.account.five_hour
            five_hour_data = None
            show_five_hour = False
            if five_hour:
                five_hour_estimate = self.five_hour_history.forecast(self.account.key, five_hour, clock)
                five_hour_data = chart_data(self.five_hour_history, self.account.key, five_hour, five_hour_estimate,
                                            now, five_hour.reset_at - FIVE_HOUR_SECONDS)
                show_five_hour = self.preferences.value(f"fiveHour/{self.account.key}", True, type=bool)
            status = self.account.status
            if not status and self.account.quota_fetched_at:
                status = "额度更新 " + datetime.fromtimestamp(self.account.quota_fetched_at, CHINA).strftime("%H:%M")
            view_data = {
                **chart_data(self.history, self.account.key, quota, estimate, now, now - PLOT_LOOKBACK_SECONDS),
                "now": now, "status": status,
                "quota_at": self.account.quota_fetched_at,
                "account_revision": self.account_revision,
                "five_hour": five_hour_data, "show_five_hour": show_five_hour,
                "cards": self.account.cards,
                "total": self.account.total_tokens,
                "today": account_days.get(today),
                "days": [(day.isoformat(), account_days.get(day)) for day in dates],
            }
            payload = json.dumps(view_data, ensure_ascii=True, allow_nan=False)
            if payload != self.current_json:
                self.current_json = payload
                self.popup.page().runJavaScript("window.hudSetData?.(" + payload + ")")

        def close(self):
            self.timer.stop()
            self.locator.close()
            self.jobs.shutdown(wait=False, cancel_futures=True)
            self.tray.hide()
            self.popup.close()
            self.view.close()

    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Codex Quota HUD")
    lock = QLockFile(str(data_dir / "app.lock"))
    if not lock.tryLock(0):
        QMessageBox.information(None, "Codex 用量与额度", "小窗已在运行，可从系统托盘操作。")
        return WIDGET_ALREADY_RUNNING
    hud = Hud()
    app.aboutToQuit.connect(hud.close)
    try:
        return app.exec()
    finally:
        lock.unlock()


def supervise_widget():
    command = [sys.executable, str(ROOT / "app.py"), "--widget"]
    failures = 0
    while True:
        started = time.monotonic()
        result = subprocess.run(command, cwd=ROOT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode in (0, WIDGET_ALREADY_RUNNING):
            return result.returncode
        failures = 1 if time.monotonic() - started >= 60 else failures + 1
        if failures > 3:
            return result.returncode
        time.sleep(2 * failures)


def main():
    if sys.platform != "win32":
        raise SystemExit("This companion is available on Windows.")
    parser = argparse.ArgumentParser(description="Read-only Windows Codex usage panel")
    parser.add_argument("--check", action="store_true", help="Probe availability without displaying account values")
    parser.add_argument("--preview", action="store_true", help="Open the live panel without following a Codex window")
    parser.add_argument("--widget", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.check:
        try:
            return check_data()
        except (OSError, RuntimeError) as error:
            print(str(error), file=sys.stderr)
            return 1
    if args.preview or args.widget:
        return launch(args.preview)
    return supervise_widget()


if __name__ == "__main__":
    raise SystemExit(main())
