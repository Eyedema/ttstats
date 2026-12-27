from django import template
from django.urls import reverse
from django.utils.html import format_html

from .. import player_hues

register = template.Library()


@register.simple_tag
def player_link(player, css="", label=None):
    """Link to a player's profile, or plain text if that player is gone.

    MatchParticipant.player cascades on delete, so removing a player strips
    their participant rows and leaves their old matches with an empty side.
    Templates then called `{% url 'player_detail' <empty> %}`, which raises
    NoReverseMatch -- a 500 on the match list for everyone, permanently,
    triggered by an ordinary admin deletion.

    `label` overrides the link text; it defaults to the player's own str,
    and falls back to a placeholder when there is no player at all.
    """
    text = label if label is not None else (str(player) if player else "Unknown player")
    if player is not None and getattr(player, "pk", None):
        return format_html(
            '<a href="{}" class="{}">{}</a>',
            reverse("pingpong:player_detail", args=[player.pk]),
            css,
            text,
        )
    return format_html('<span class="{}">{}</span>', css, text)


@register.simple_tag
def player_url(player, anchor=""):
    """The player's profile URL, or "" if that player is gone.

    For a link `player_link` cannot make (a whole row, a section of the page):
    `{% player_url player "achievements" as url %}`, then a plain element
    instead of `<a>` when `url` is empty.
    """
    if not getattr(player, "pk", None):
        return ""
    url = reverse("pingpong:player_detail", args=[player.pk])
    return f"{url}#{anchor}" if anchor else url


@register.filter
def hue(player):
    """CSS hue class for a player, safe when the player is gone.

    `{{ player.hue_class }}` works on a real Player, but a deleted participant
    leaves `None` in the template and would render an empty class -- the bar
    then draws in whatever `--hue` an ancestor happened to set. This falls back
    to slot 1 explicitly.
    """
    return player_hues.hue_class(getattr(player, "pk", None))


@register.simple_tag
def player_bar(player, css="hue-bar"):
    """The 4px identity bar that prefixes rivalry and confirmation rows."""
    return format_html('<span class="{} {}" aria-hidden="true"></span>', hue(player), css)


@register.filter
def side_in(player, match):
    """1 or 2, the side `player` is on in `match`, or None if they did not play.

    Reads the lists `views.cache_side_players` attached, so it costs no query;
    a match that skipped that call has no sides here and answers None.
    """
    if player:
        for side, players in (
            (1, getattr(match, "cached_team1_players", ())),
            (2, getattr(match, "cached_team2_players", ())),
        ):
            if player in players:
                return side
    return None
