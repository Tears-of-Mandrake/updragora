"""Festive snow overlay (December 24 - January 6, every year).

A transparent, click-through Gtk.DrawingArea placed in a Gtk.Overlay
above the whole window content. Snowflakes are animated with a frame
tick callback; the overlay activates and deactivates automatically
based on the system calendar, also while the application is running.
"""

import math
import random
from datetime import date

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

FLAKE_COUNT = 90
DATE_CHECK_INTERVAL = 600          # seconds between calendar checks
SEASON_START = (11, 27)            # December 24
SEASON_END = (1, 6)                # January 6


def is_snow_season(today=None):
    """True between December 24 and January 6 (inclusive), every year."""
    today = today or date.today()
    md = (today.month, today.day)
    return md >= SEASON_START or md <= SEASON_END


class _Flake:
    __slots__ = ("x", "y", "radius", "speed", "drift", "phase", "alpha")

    def __init__(self, width, height, anywhere):
        self.reset(width, height, anywhere)

    def reset(self, width, height, anywhere):
        self.x = random.uniform(0, max(width, 1))
        self.y = (random.uniform(0, max(height, 1)) if anywhere
                  else random.uniform(-40, -4))
        self.radius = random.uniform(1.2, 3.6)
        self.speed = random.uniform(28, 75) * (self.radius / 3.0 + 0.55)
        self.drift = random.uniform(8, 26)
        self.phase = random.uniform(0, math.tau)
        self.alpha = random.uniform(0.35, 0.85)


class SnowOverlay(Gtk.DrawingArea):
    """Drop into a Gtk.Overlay with add_overlay(); manages itself."""

    def __init__(self):
        super().__init__(hexpand=True, vexpand=True,
                         can_target=False, focusable=False)
        self._flakes = []
        self._time = 0.0
        self._last_frame = None
        self._tick_id = None
        self.set_draw_func(self._draw)
        self._apply_season()
        self._date_check_id = GLib.timeout_add_seconds(
            DATE_CHECK_INTERVAL, self._apply_season)
        self.connect("destroy", self._on_destroy)

    # -- season handling -------------------------------------------------
    def _apply_season(self):
        if is_snow_season():
            self._start()
        else:
            self._stop()
        return True   # keep the periodic check alive

    def _start(self):
        if self._tick_id is not None:
            return
        self.set_visible(True)
        self._flakes = []
        self._last_frame = None
        self._tick_id = self.add_tick_callback(self._on_tick)

    def _stop(self):
        if self._tick_id is not None:
            self.remove_tick_callback(self._tick_id)
            self._tick_id = None
        self._flakes = []
        self.set_visible(False)
        self.queue_draw()

    def _on_destroy(self, *args):
        if self._date_check_id is not None:
            GLib.source_remove(self._date_check_id)
            self._date_check_id = None
        self._stop()

    # -- animation ---------------------------------------------------------
    def _on_tick(self, _widget, clock):
        now = clock.get_frame_time() / 1_000_000.0   # seconds
        if self._last_frame is None:
            self._last_frame = now
            return GLib.SOURCE_CONTINUE
        dt = min(now - self._last_frame, 0.1)
        self._last_frame = now
        self._time += dt

        width = self.get_width()
        height = self.get_height()
        if width <= 1 or height <= 1:
            return GLib.SOURCE_CONTINUE

        if not self._flakes:
            self._flakes = [_Flake(width, height, anywhere=True)
                            for _ in range(FLAKE_COUNT)]

        for flake in self._flakes:
            flake.y += flake.speed * dt
            flake.x += math.sin(self._time * 1.3 + flake.phase) \
                * flake.drift * dt
            if flake.y - flake.radius > height:
                flake.reset(width, height, anywhere=False)
            elif flake.x < -10:
                flake.x = width + 8
            elif flake.x > width + 10:
                flake.x = -8

        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    # -- drawing ---------------------------------------------------------
    def _draw(self, _area, cr, _width, _height):
        for flake in self._flakes:
            cr.set_source_rgba(1.0, 1.0, 1.0, flake.alpha)
            cr.arc(flake.x, flake.y, flake.radius, 0, math.tau)
            cr.fill()
