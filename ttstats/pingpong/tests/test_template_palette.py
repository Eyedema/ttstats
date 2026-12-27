"""No template may name a literal colour (KAN-171).

Dark is the app's base theme and light the override, so a colour that does not
resolve through the CSS variables in app.css is wrong in one of them: white
cards under near-white text shipped that way. What the page finally looks like
is asserted in a browser, by tests/e2e/theme-readability*.spec.js.
"""

import pathlib
import re

import pytest
from django.conf import settings

APP = pathlib.Path(settings.BASE_DIR) / "pingpong"
TEMPLATES = sorted((APP / "templates").rglob("*.html"))

LITERAL_CLASS = re.compile(
    r"(?<![\w-])"
    r"(?:bg|text|border(?:-[xytrbl])?|ring(?:-offset)?|from|via|to|divide|fill|stroke"
    r"|placeholder|accent|caret|outline|decoration|shadow)"
    r"-(?:white|black|(?:gray|slate|zinc|neutral|stone|red|orange|amber|yellow|lime"
    r"|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3})"
    r"(?![\w-])"
)


def _hits(pattern, paths):
    return [
        f"{path.relative_to(APP)}:{number}: {match.group()}"
        for path in paths
        for number, line in enumerate(path.read_text().splitlines(), 1)
        for match in pattern.finditer(line)
    ]


@pytest.mark.parametrize("css", [
    "bg-white", "hover:bg-gray-100", "text-gray-500", "bg-green-500", "bg-black/50",
    "border-t-slate-200",
])
def test_the_pattern_catches_literal_classes(css):
    assert LITERAL_CLASS.search(f'class="p-4 {css} flex"')


@pytest.mark.parametrize("css", ["bg-card", "text-confirmed", "bg-paddle-600", "text-white-ish"])
def test_the_pattern_leaves_tokens_alone(css):
    assert not LITERAL_CLASS.search(f'class="p-4 {css} flex"')


def test_no_template_uses_a_literal_palette_class():
    assert TEMPLATES
    # forms.py and friends too: Tailwind also scans the class strings in Python.
    assert _hits(LITERAL_CLASS, [*TEMPLATES, *sorted(APP.glob("*.py"))]) == []


def test_no_template_hardcodes_an_hsl_colour():
    assert _hits(re.compile(r"\bhsla?\("), TEMPLATES) == []
