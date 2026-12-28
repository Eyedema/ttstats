"""The palette's text colours are readable on its surfaces (KAN-185).

Measured on the tokens themselves, read from app.css, in both themes: WCAG AA
asks 4.5:1 for text. The browser specs measure finished pages, but only the
pages and states they open.
"""

import pathlib
import re

import pytest
from django.conf import settings

from pingpong import player_hues

CSS = (pathlib.Path(settings.BASE_DIR) / "pingpong/assets/app.css").read_text()
CSS = re.sub(r"/\*.*?\*/", "", CSS, flags=re.DOTALL)
AA = 4.5


def _tokens(block):
    return {
        name: tuple(int(n) for n in triple.split())
        for name, triple in re.findall(r"--([\w-]+):\s*(\d+ \d+ \d+);", block)
    }


DARK = _tokens(re.search(r":root\s*\{(.*?)\n\}", CSS, re.DOTALL).group(1))
LIGHT = {**DARK, **_tokens(re.search(
    r"prefers-color-scheme: light\)\s*\{\s*:root\s*\{(.*?)\n  \}", CSS, re.DOTALL
).group(1))}
THEMES = {"dark": DARK, "light": LIGHT}
SURFACES = ("court", "court-raised", "court-overlay")


def _hex(value):
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def _luminance(rgb):
    parts = [v / 255 for v in rgb]
    parts = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in parts]
    return sum(v * w for v, w in zip(parts, (0.2126, 0.7152, 0.0722)))


def contrast(one, two):
    low, high = sorted((_luminance(one), _luminance(two)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("ink", [
    "bone", "bone-dim", "bone-muted", "paddle-ink", "ball-ink", "confirmed",
])
def test_text_colours_are_readable_on_every_surface(theme, ink):
    colours = THEMES[theme]
    ratios = {on: round(contrast(colours[ink], colours[on]), 2) for on in SURFACES}
    assert min(ratios.values()) >= AA, ratios


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("ink", ["paddle-ink", "bone-dim", "bone"])
def test_red_and_plain_text_stay_readable_on_the_active_row(theme, ink):
    """The current page in the drawer sits on the line colour."""
    colours = THEMES[theme]
    assert contrast(colours[ink], colours["court-line"]) >= AA


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("fill, ink", [
    ("paddle-600", "paddle-foreground"), ("confirmed", "confirmed-foreground"),
])
def test_button_labels_are_readable(theme, fill, ink):
    colours = THEMES[theme]
    assert contrast(colours[fill], colours[ink]) >= AA


@pytest.mark.parametrize("name, hue, ink", player_hues.HUES)
def test_the_ink_on_a_player_hue_is_readable(name, hue, ink):
    assert contrast(_hex(hue), _hex(ink)) >= AA


@pytest.mark.parametrize("name, hue, ink", player_hues.HUES)
def test_a_hue_used_as_text_is_readable(name, hue, ink):
    """In the light theme `.hue-text` is the hue mixed with the text colour."""
    share = int(re.search(
        r"color-mix\(in srgb, var\(--hue\) (\d+)%, rgb\(var\(--bone\)\)\)", CSS
    ).group(1)) / 100
    mixed = [h * share + b * (1 - share) for h, b in zip(_hex(hue), LIGHT["bone"])]
    assert contrast(mixed, LIGHT["court"]) >= AA
    assert contrast(_hex(hue), DARK["court-raised"]) >= AA
