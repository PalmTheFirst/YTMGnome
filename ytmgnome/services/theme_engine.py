"""Dynamic GNOME Album-Art Color & Gradient Theme Engine (Unified Window Ambient Glow)."""

from __future__ import annotations

import colorsys
import contextlib
import io
import threading
from collections.abc import Callable
from dataclasses import dataclass

import gi
from PIL import Image

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk

from ytmgnome.services.image_cache import ImageCache


@dataclass
class Palette:
    primary_rgb: tuple[int, int, int] = (98, 160, 234)       # GNOME Adwaita Blue
    secondary_rgb: tuple[int, int, int] = (145, 65, 172)     # Soft GNOME Purple
    deep_rgb: tuple[int, int, int] = (20, 24, 34)            # Deep slate tint

    @property
    def primary_hex(self) -> str:
        return "#{:02x}{:02x}{:02x}".format(*self.primary_rgb)

    @property
    def secondary_hex(self) -> str:
        return "#{:02x}{:02x}{:02x}".format(*self.secondary_rgb)

    @property
    def deep_hex(self) -> str:
        return "#{:02x}{:02x}{:02x}".format(*self.deep_rgb)


def _clamp_vibrant(r: int, g: int, b: int, min_l: float = 0.48, max_l: float = 0.66) -> tuple[int, int, int]:
    h, lum, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    s = max(0.45, min(0.85, s * 1.25))
    lum = max(min_l, min(max_l, lum))
    nr, ng, nb = colorsys.hls_to_rgb(h, lum, s)
    return int(nr * 255), int(ng * 255), int(nb * 255)


def _make_deep(r: int, g: int, b: int) -> tuple[int, int, int]:
    h, _l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    s = max(0.22, min(0.55, s))
    nr, ng, nb = colorsys.hls_to_rgb(h, 0.12, s)
    return int(nr * 255), int(ng * 255), int(nb * 255)


def extract_palette_from_bytes(raw: bytes) -> Palette:
    """Extract harmonious primary, secondary, and deep tint colors from album art."""
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        img = img.resize((48, 48), Image.Resampling.BILINEAR)
        quant = img.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
        palette_raw = quant.getpalette() or []
        counts = sorted(quant.getcolors() or [], reverse=True)

        candidates: list[tuple[float, tuple[int, int, int]]] = []
        for count, idx in counts:
            if not isinstance(idx, int):
                continue
            r, g, b = palette_raw[idx * 3 : idx * 3 + 3]
            _h, lum, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
            sat_weight = (s + 0.15) * (1.0 - abs(lum - 0.5) * 1.1)
            candidates.append((count * sat_weight, (r, g, b)))

        candidates.sort(key=lambda x: x[0], reverse=True)
        if not candidates:
            return Palette()

        c1 = candidates[0][1]
        c2 = candidates[1][1] if len(candidates) > 1 else c1
        h1, _, _ = colorsys.rgb_to_hls(c1[0] / 255.0, c1[1] / 255.0, c1[2] / 255.0)
        h2, l2, s2 = colorsys.rgb_to_hls(c2[0] / 255.0, c2[1] / 255.0, c2[2] / 255.0)
        if abs(h1 - h2) < 0.08:
            nr, ng, nb = colorsys.hls_to_rgb((h1 + 0.12) % 1.0, max(0.45, l2), max(0.55, s2))
            c2 = (int(nr * 255), int(ng * 255), int(nb * 255))

        return Palette(
            primary_rgb=_clamp_vibrant(*c1),
            secondary_rgb=_clamp_vibrant(*c2, min_l=0.40, max_l=0.58),
            deep_rgb=_make_deep(*c1),
        )
    except Exception:
        return Palette()


class DynamicThemeEngine:
    """Applies unified full-window album-art CSS gradients & accent tints across GTK4."""

    def __init__(self, image_cache: ImageCache) -> None:
        self._image_cache = image_cache
        self._provider = Gtk.CssProvider()
        self._enabled = True
        self._current_palette = Palette()
        self._registered = False
        self._gen = 0

    def register(self) -> None:
        if self._registered:
            return
        display = Gdk.Display.get_default()
        if display:
            Gtk.StyleContext.add_provider_for_display(
                display,
                self._provider,
                Gtk.STYLE_PROVIDER_PRIORITY_USER,
            )
            self._registered = True
            self.apply_palette(self._current_palette)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        if not enabled:
            self.apply_palette(Palette())
        else:
            self.apply_palette(self._current_palette)

    def update_from_url(
        self,
        url: str,
        on_palette: Callable[[Palette], None] | None = None,
    ) -> None:
        if not url or not self._enabled:
            return
        self._gen += 1
        gen = self._gen

        def _worker() -> None:
            raw = self._image_cache.fetch_bytes(url)
            pal = extract_palette_from_bytes(raw) if raw else Palette()

            def _apply() -> bool:
                if gen != self._gen:
                    return False
                self._current_palette = pal
                if self._enabled:
                    self.apply_palette(pal)
                if on_palette:
                    on_palette(pal)
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def apply_palette(self, p: Palette) -> None:
        r1, g1, b1 = p.primary_rgb
        r2, g2, b2 = p.secondary_rgb
        rd, gd, bd = p.deep_rgb
        ac_r, ac_g, ac_b = min(255, r1 + 32), min(255, g1 + 32), min(255, b1 + 32)

        css = f"""
        :root {{
            --accent-bg-color: rgb({r1}, {g1}, {b1});
            --accent-color: rgb({ac_r}, {ac_g}, {ac_b});
        }}
        @define-color accent_bg_color rgb({r1}, {g1}, {b1});
        @define-color accent_color rgb({ac_r}, {ac_g}, {ac_b});

        /* Single seamless full-window ambient gradient flowing across BOTH sidebar and content */
        .window-ambient-veil {{
            background-image:
                radial-gradient(ellipse at 14% 16%, rgba({r1}, {g1}, {b1}, 0.28) 0%, transparent 52%),
                radial-gradient(ellipse at 72% 8%, rgba({r2}, {g2}, {b2}, 0.20) 0%, transparent 55%),
                linear-gradient(180deg, rgba({rd}, {gd}, {bd}, 0.72) 0%, rgba(16, 17, 22, 0.88) 48%, rgba(13, 14, 18, 0.94) 100%);
        }}

        .hero-banner-gradient {{
            background-image:
                linear-gradient(135deg, rgba({r1}, {g1}, {b1}, 0.36) 0%, rgba({r2}, {g2}, {b2}, 0.24) 55%, rgba(18, 19, 25, 0.82) 100%);
        }}

        .surprise-banner {{
            background-image:
                linear-gradient(135deg, rgba({r1}, {g1}, {b1}, 0.26) 0%, rgba({r2}, {g2}, {b2}, 0.22) 60%, rgba(255, 255, 255, 0.04) 100%);
        }}

        .mood-chip-active {{
            background-image: linear-gradient(135deg, rgba({r1}, {g1}, {b1}, 0.92), rgba({r2}, {g2}, {b2}, 0.88));
            color: #ffffff;
            border-color: rgba(255, 255, 255, 0.30);
        }}

        .play-pill-btn {{
            background-image: linear-gradient(135deg, rgb({r1}, {g1}, {b1}), rgb({r2}, {g2}, {b2}));
            color: #ffffff;
        }}

        .play-pill-btn:hover {{
            background-image: linear-gradient(135deg, rgb({min(255, r1 + 18)}, {min(255, g1 + 18)}, {min(255, b1 + 18)}), rgb({min(255, r2 + 18)}, {min(255, g2 + 18)}, {min(255, b2 + 18)}));
        }}

        .lyric-line-active,
        .stage-lyric-active {{
            color: #ffffff;
            text-shadow: 0 0 18px rgba({r1}, {g1}, {b1}, 0.85);
        }}

        .like-btn-active {{
            color: rgb({min(255, r1 + 40)}, {min(255, g1 + 40)}, {min(255, b1 + 40)});
        }}

        .mini-seek scale highlight {{
            background-image: linear-gradient(90deg, rgb({r1}, {g1}, {b1}), rgb({r2}, {g2}, {b2}));
        }}
        """
        with contextlib.suppress(Exception):
            self._provider.load_from_string(css)
