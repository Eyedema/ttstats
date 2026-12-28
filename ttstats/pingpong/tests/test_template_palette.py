"""What no template may bring back (KAN-171, KAN-185).

Dark is the app's base theme and light the override, so a colour that does not
resolve through the CSS variables in app.css is wrong in one of them: white
cards under near-white text shipped that way. What the page finally looks like
is asserted in a browser, by tests/e2e/theme-readability*.spec.js.

The rest is the old style, screen by screen removed in KAN-170: emoji, soft
cards, amber that is not live, two names for one thing. An exception goes in
the allow list next to its rule, with its reason.
"""

import ast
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


COMMENT = re.compile(
    r"\{%\s*comment.*?endcomment\s*%\}|\{#.*?#\}|<!--.*?-->|/\*.*?\*/|(?<!:)//[^\n]*", re.DOTALL
)


def _code(path):
    """A template without its comments, on the same lines."""
    return COMMENT.sub(lambda m: "\n" * m.group().count("\n"), path.read_text())


def _template_hits(pattern, text_of=_code):
    """{template: what matched}, for comparing with an allow list."""
    found = {}
    for path in TEMPLATES:
        hits = [m.group() for m in pattern.finditer(text_of(path))]
        if hits:
            found[str(path.relative_to(APP / "templates"))] = hits
    return found


def _unexpected(pattern, allowed):
    """Hits outside `allowed` ({template: reason}), plus entries nobody needs."""
    found = _template_hits(pattern)
    return {
        **{name: hits for name, hits in found.items() if name not in allowed},
        **{name: "allowed, but no longer used" for name in allowed if name not in found},
    }


# --- Raw colours ------------------------------------------------------------

RAW_COLOUR = re.compile(
    r"(?<![&\w])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b(?!-)"
    r"|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(\s*[\d.]"
)
_FIRST_PAINT = (
    "the page background before app.css loads, and <meta theme-color>, "
    "which cannot read a CSS variable"
)
RAW_COLOUR_ALLOWED = {
    "pingpong/base.html": _FIRST_PAINT,
    "pingpong/offline.html": _FIRST_PAINT,
    "pingpong/_error_base.html": _FIRST_PAINT,
    "registration/base_auth.html": _FIRST_PAINT,
}


def test_no_template_uses_a_raw_colour():
    assert _unexpected(RAW_COLOUR, RAW_COLOUR_ALLOWED) == {}


def test_the_allowed_raw_colours_are_the_palette_s_own():
    """Only the page background and its text, in the two themes."""
    used = {c for hits in _template_hits(RAW_COLOUR).values() for c in hits}
    assert used == {"#0b1220", "#f4f1ea", "#0f172a"}


# --- Emoji ------------------------------------------------------------------

# Pictographs and the "show as emoji" selector. Arrows and the leaderboard's
# triangles are plain text and stay.
EMOJI = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\u2b00-\u2bff\ufe0f\u20e3]")


def test_no_template_uses_emoji():
    assert _unexpected(EMOJI, {}) == {}


# --- Soft shapes ------------------------------------------------------------

SOFT_CLASS = re.compile(
    r"(?<![\w-])(?:shadow|drop-shadow|rounded|bg-gradient)(?:-[\w\[\]./#-]+)?(?![\w-])"
)
SOFT_CSS = re.compile(r"\b(?:box-shadow|text-shadow|border-radius|[a-z-]*gradient\()")
SOFT_CSS_ALLOWED = {
    "pingpong/match_form.html": "restyles Tom Select: square corners, the app's focus ring, "
                                "a bar on the chosen option; no blur",
    "pingpong/match_games.html": "a hard inner outline marks the winner you tapped; no blur",
}


def test_no_template_uses_shadows_gradients_or_rounded_corners():
    assert _unexpected(SOFT_CLASS, {}) == {}


def test_inline_css_draws_no_soft_shapes():
    assert _unexpected(SOFT_CSS, SOFT_CSS_ALLOWED) == {}


def test_the_stylesheet_has_no_blurred_shadow():
    """A raised surface is a hard 2px rule: `x y 0 colour`, never a blur."""
    css = (APP / "assets/app.css").read_text()
    config = (APP.parents[1] / "tailwind.config.js").read_text()
    shadows = re.findall(r"box-shadow:\s*([^;]+);", re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL))
    shadows += re.findall(r"'([^']*)'", re.search(r"boxShadow: \{(.*?)\n      \}", config, re.DOTALL).group(1))
    assert shadows
    assert [v for v in shadows if not re.match(r"(inset )?-?\d+(px)? -?\d+(px)? 0 ", v)] == []


# --- Amber is live now, nowhere else ----------------------------------------

AMBER_CLASS = re.compile(r"(?<![\w-])[a-z]+(?:-[xytrbl])?-(?:ball|warning)(?![\w-])|--ball|['\"]ball['\"]")
LIVE_MARK = re.compile(r"(?<![\w-])(?:label-live|live-dot)(?![\w-])")
LIVE_MARK_ALLOWED = {
    "pingpong/base.html": "the header's dot while a match is live",
    "pingpong/dashboard.html": "Today's card for the match you are scoring",
    "pingpong/_match_row.html": "a live match in a list",
    "pingpong/scoreboard.html": "the live scoreboard",
}


def test_amber_only_comes_from_the_live_components():
    """`.label-live` and `.live-dot` are the only amber a template may use."""
    assert _unexpected(AMBER_CLASS, {}) == {}


def test_live_marks_are_only_where_live_matches_are():
    assert _unexpected(LIVE_MARK, LIVE_MARK_ALLOWED) == {}


# --- One name per thing -----------------------------------------------------

OLD_NAME = re.compile(r"\bchampionships?\b|\bmatch history\b|\btable tennis tracker\b", re.I)
SPOKEN_ATTRIBUTE = re.compile(r"\b(?:aria-label|alt|title|placeholder|label)=(\"[^\"]*\"|'[^']*')")


def _words(path):
    """What a template puts in front of a person: its text, and the attributes
    and tag arguments that are read out or shown."""
    code = re.sub(r"<(script|style)\b.*?</\1>", " ", _code(path), flags=re.DOTALL)
    spoken = " ".join(SPOKEN_ATTRIBUTE.findall(code))
    text = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", " ", code, flags=re.DOTALL)
    return re.sub(r"<[^>]*>", " ", text) + spoken


def test_templates_say_cup_and_ttstats():
    """"Cup", "All matches" and "TTStats", never the older names."""
    assert _template_hits(OLD_NAME, _words) == {}


# models.py is left out: its help texts are the admin's, and rewording one is a
# migration. The forms people see replace them.
SPOKEN_PYTHON = (
    "views.py", "forms.py", "emails.py", "notifications.py", "championships.py",
    "live_lobby_views.py", "match_games_views.py", "season_views.py", "error_views.py",
)


def _sentences(path):
    """String literals with a space in them that are not docstrings."""
    tree = ast.parse(path.read_text())
    docstrings = {
        id(node.value) for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    return [
        (f"{path.name}:{node.lineno}", node.value.strip()) for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and " " in node.value and id(node) not in docstrings
    ]


def test_messages_forms_and_emails_say_cup_and_ttstats():
    said = [line for name in SPOKEN_PYTHON for line in _sentences(APP / name)]
    assert len(said) > 100
    assert [line for line in said if OLD_NAME.search(line[1])] == []


# --- Icons ------------------------------------------------------------------

def test_every_icon_has_a_size():
    """An <svg> without one fills its container: 300 px of "no connection"."""
    unsized = [
        f"{path.relative_to(APP)}: {tag}"
        for path in TEMPLATES
        for tag in re.findall(r"\{%\s*icon [^%]*%\}", _code(path))
        if "size=" not in tag and not re.search(r"\bw-\d+ h-\d+", tag)
    ]
    assert unsized == []
