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
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from updragora.core.config import config

DATE_CHECK_INTERVAL = 600          # seconds between calendar checks
SEASON_START = (12, 1)             # December 1
SEASON_END = (2, 1)                # February 1
LIGHTS_START = (12, 15)            # December 15
LIGHTS_END = (1, 15)               # January 15


def _in_season(start, end, today=None):
    today = today or date.today()
    md = (today.month, today.day)
    return md >= start or md <= end


def is_snow_season(today=None):
    """True between December 1 and February 1 (inclusive), every year."""
    return _in_season(SEASON_START, SEASON_END, today)


def is_lights_season(today=None):
    """True between December 15 and January 15 (inclusive), every year."""
    return _in_season(LIGHTS_START, LIGHTS_END, today)


def snow_count():
    try:
        return max(10, min(400, int(config.get("snow_count"))))
    except (TypeError, ValueError):
        return 90


def snow_speed():
    try:
        return max(0.2, min(3.0, float(config.get("snow_speed"))))
    except (TypeError, ValueError):
        return 1.0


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


def wrap_with_snow(widget):
    """Wrap a window's content in an overlay with its own snow layer."""
    overlay = Gtk.Overlay()
    overlay.set_child(widget)
    overlay.add_overlay(SnowOverlay())
    return overlay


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
        # repaint when the light/dark style changes - flake color adapts
        self._style = Adw.StyleManager.get_default()
        self._style_handler = self._style.connect(
            "notify::dark", lambda *a: self.queue_draw())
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
        if self._style_handler is not None:
            self._style.disconnect(self._style_handler)
            self._style_handler = None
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

        count = snow_count()
        if len(self._flakes) < count:
            self._flakes.extend(
                _Flake(width, height, anywhere=not self._flakes)
                for _ in range(count - len(self._flakes)))
        elif len(self._flakes) > count:
            del self._flakes[count:]

        factor = snow_speed()
        for flake in self._flakes:
            flake.y += flake.speed * factor * dt
            flake.x += math.sin(self._time * 1.3 + flake.phase) \
                * flake.drift * factor * dt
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
        if self._style.get_dark():
            # white flakes on dark surfaces
            r, g, b = 1.0, 1.0, 1.0
            shadow = None
        else:
            # icy blue-gray flakes with a soft halo on light surfaces
            r, g, b = 0.42, 0.53, 0.68
            shadow = (0.16, 0.25, 0.38)
        for flake in self._flakes:
            if shadow is not None:
                cr.set_source_rgba(*shadow, flake.alpha * 0.45)
                cr.arc(flake.x, flake.y, flake.radius + 0.9, 0, math.tau)
                cr.fill()
            cr.set_source_rgba(r, g, b, flake.alpha)
            cr.arc(flake.x, flake.y, flake.radius, 0, math.tau)
            cr.fill()


class ChristmasLights(Gtk.DrawingArea):
    """A strip of blinking Christmas-tree lights.

    Visible only between December 23 and January 15 (checked
    periodically, like the snow overlay). Click-through.
    """

    COLORS = [
        (0.94, 0.25, 0.25),   # red
        (0.30, 0.82, 0.40),   # green
        (0.99, 0.80, 0.22),   # gold
        (0.35, 0.60, 0.98),   # blue
        (0.80, 0.42, 0.92),   # purple
    ]
    SPACING = 26              # px between bulbs
    BLINK_INTERVAL = 450      # ms

    def __init__(self, width_request=-1):
        super().__init__(can_target=False, focusable=False,
                         height_request=16)
        if width_request > 0:
            self.set_size_request(width_request, 16)
        else:
            self.set_hexpand(True)
        self._states = []          # True = bulb lit
        self._blink_id = None
        self.set_draw_func(self._draw)
        self._apply_season()
        self._date_check_id = GLib.timeout_add_seconds(
            DATE_CHECK_INTERVAL, self._apply_season)
        self.connect("destroy", self._on_destroy)

    # -- season handling -----------------------------------------------
    def _apply_season(self):
        if is_lights_season():
            if self._blink_id is None:
                self.set_visible(True)
                self._blink_id = GLib.timeout_add(
                    self.BLINK_INTERVAL, self._blink)
        else:
            if self._blink_id is not None:
                GLib.source_remove(self._blink_id)
                self._blink_id = None
            self.set_visible(False)
        return True

    def _on_destroy(self, *args):
        if self._date_check_id is not None:
            GLib.source_remove(self._date_check_id)
            self._date_check_id = None
        if self._blink_id is not None:
            GLib.source_remove(self._blink_id)
            self._blink_id = None

    # -- blinking --------------------------------------------------------
    def _bulb_count(self):
        return max(1, int(self.get_width() // self.SPACING))

    def _blink(self):
        count = self._bulb_count()
        if len(self._states) != count:
            self._states = [random.random() < 0.75 for _ in range(count)]
        else:
            # toggle a random handful of bulbs each tick
            for _ in range(max(1, count // 4)):
                idx = random.randrange(count)
                self._states[idx] = not self._states[idx]
        self.queue_draw()
        return True

    # -- drawing ---------------------------------------------------------
    def _draw(self, _area, cr, width, height):
        count = self._bulb_count()
        if not count:
            return
        step = width / count
        y = height / 2.0
        # garland wire
        cr.set_source_rgba(0.45, 0.45, 0.45, 0.5)
        cr.set_line_width(1.0)
        cr.move_to(0, y - 4)
        for i in range(count + 1):
            cr.curve_to((i + 0.33) * step, y + 2,
                        (i + 0.66) * step, y + 2,
                        (i + 1) * step, y - 4)
        cr.stroke()
        for i in range(count):
            x = (i + 0.5) * step
            r, g, b = self.COLORS[i % len(self.COLORS)]
            lit = self._states[i] if i < len(self._states) else True
            if lit:
                cr.set_source_rgba(r, g, b, 0.28)
                cr.arc(x, y, 6.5, 0, math.tau)
                cr.fill()
                cr.set_source_rgba(r, g, b, 0.95)
            else:
                cr.set_source_rgba(r, g, b, 0.30)
            cr.arc(x, y, 3.2, 0, math.tau)
            cr.fill()
