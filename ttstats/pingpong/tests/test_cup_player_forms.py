"""The cup form and the player form (KAN-184): what is shown, and where errors go.

The rules themselves are in test_championship_views.py and test_views.py. What
only a browser can answer is in tests/e2e/cup-player-forms*.spec.js.
"""
import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from pingpong.forms import ChampionshipCreateForm
from pingpong.models import Championship, Player

from .conftest import ChampionshipFactory, LocationFactory, PlayerFactory, UserFactory

CREATE = "pingpong:championship_create"
FRAGMENT = "pingpong:championship_participants_fragment"

pytestmark = pytest.mark.django_db


@pytest.fixture
def me():
    return PlayerFactory(with_user=True, name="Me Myself")


@pytest.fixture
def client(me, auth_client):
    return auth_client(me.user)


def _day(offset):
    return (timezone.now().date() + timedelta(days=offset)).isoformat()


def _cup(**overrides):
    data = {
        "name": "Spring Cup",
        "description": "",
        "championship_type": "singles",
        "is_public": "on",
        "max_participants": "8",
        "start_date": _day(14),
        "registration_deadline": _day(7),
        "location": "",
        **overrides,
    }
    return {name: value for name, value in data.items() if value is not None}


def _html(response):
    assert response.status_code == 200
    return response.content.decode()


def _wrapper(html, field):
    """The _field.html block around ``field``: label, control and errors."""
    start = html.rindex("<div", 0, re.search(rf'<label [^>]*for="id_{field}"', html).start())
    start = html.rindex('<div class="space-y-2', 0, start)
    following = html.find('<div class="space-y-2', start + 1)
    return html[start:following if following > 0 else None]


def _pages(client, me):
    cup = ChampionshipFactory(created_by=me, name="Old Cup")
    return {
        "New cup": client.get(reverse(CREATE)),
        "Edit cup": client.get(reverse("pingpong:championship_edit", args=[cup.pk])),
        "New player": client.get(reverse("pingpong:player_add")),
        "Edit player": client.get(reverse("pingpong:player_edit", args=[me.pk])),
    }


class TestEveryFormPage:
    def test_titles(self, client, me):
        for title, response in _pages(client, me).items():
            html = _html(response)
            assert re.search(r"<title>\s*[^<]+ - TTStats\s*</title>", html), title
            assert re.search(r'vt-title[^>]*>' + title + "<", html), title

    def test_nothing_of_the_old_design(self, client, me):
        for title, response in _pages(client, me).items():
            main = _html(response).split("<main", 1)[1].split("</main>")[0]
            for old in ("rounded", "shadow-", "gradient", "bg-primary", "bg-card", "Tips", "<h1", "<h3"):
                assert old not in main, (title, old)

    def test_every_control_has_the_shared_style(self, client, me):
        for title, response in _pages(client, me).items():
            main = _html(response).split("<main", 1)[1].split("</main>")[0]
            controls = re.findall(r"<(?:input|select|textarea)\b[^>]*>", main)
            shown = [c for c in controls if 'type="hidden"' not in c and 'type="checkbox"' not in c]
            assert shown, title
            assert all("field-input" in control for control in shown), title


class TestCupForm:
    def test_the_edit_form_names_the_status_like_the_cup_page(self, client, me):
        cup = ChampionshipFactory(created_by=me, status="in_progress")
        page = _html(client.get(reverse("pingpong:championship_detail", args=[cup.pk])))
        form = _html(client.get(reverse("pingpong:championship_edit", args=[cup.pk])))
        assert "Running" in page
        assert re.search(r'<option value="in_progress" selected>\s*Running\s*</option>', form)

    def test_only_optional_fields_are_folded(self, client):
        """A required field in closed <details> blocks the submit in silence."""
        folded = _html(client.get(reverse(CREATE))).split("<details", 1)[1].split("</details>")[0]
        assert set(re.findall(r'name="(\w+)"', folded)) == {"location", "description"}
        assert "required" not in folded
        assert not re.match(r"[^>]* open", folded)

    @pytest.mark.parametrize("sent", [{"location": "999999"}, {"description": "Bring a bat"}])
    def test_the_fold_is_open_when_it_holds_something(self, client, sent):
        html = _html(client.post(reverse(CREATE), _cup(name="", **sent)))
        assert re.search(r"<details[^>]* open", html)

    def test_a_folded_error_is_beside_its_field(self, client):
        html = _html(client.post(reverse(CREATE), _cup(location="999999")))
        assert "Select a valid choice" in _wrapper(html, "location")

    @pytest.mark.parametrize("field, sent, message", [
        ("registration_deadline", {"registration_deadline": ""}, "Registration deadline is required"),
        ("registration_deadline", {"registration_deadline": _day(14)}, "Registration deadline must be before"),
        ("start_date", {"start_date": _day(-3), "registration_deadline": _day(-5)}, "must be in the future"),
    ])
    def test_a_date_error_is_beside_its_field(self, client, field, sent, message):
        html = _html(client.post(reverse(CREATE), _cup(**sent)))
        assert message in _wrapper(html, field)
        assert html.count(message) == 1

    def test_a_private_cup_without_players_says_so_in_the_picker(self, client):
        html = _html(client.post(reverse(CREATE), _cup(is_public=None)))
        picker = html.split('id="private-participants-section"')[1].split("</fieldset>")[0]
        assert "must have at least 2 players" in picker

    def test_too_many_players_is_beside_the_maximum(self, client):
        players = [PlayerFactory().pk for _ in range(3)]
        html = _html(client.post(reverse(CREATE), _cup(
            is_public=None, max_participants="2", private_participants=players,
        )))
        assert "exceeds maximum (2)" in _wrapper(html, "max_participants")
        assert html.count("checked") >= 3  # still ticked

    def test_an_error_is_never_in_a_part_the_page_hides(self, client):
        """`data-when` is what the page's CSS hides on. A private cup can be
        refused for its deadline, which only an open cup shows."""
        html = _html(client.post(reverse(CREATE), _cup(
            is_public=None, registration_deadline=_day(20),
        ))).split("<main", 1)[1]
        assert 'data-when="private"' in html
        assert 'data-when="public"' not in html
        assert "Registration deadline must be before" in _wrapper(html, "registration_deadline")

    def test_the_rules_did_not_move(self, me):
        """Same single message as before, now on a field."""
        form = ChampionshipCreateForm(_cup(registration_deadline=""))
        assert dict(form.errors) == {
            "registration_deadline": ["Registration deadline is required for an open cup"]
        }

    def test_both_kinds_are_on_the_page_without_script(self, client):
        html = _html(client.get(reverse(CREATE)))
        assert 'data-when="public"' in html and 'data-when="private"' in html
        assert "display: none" not in html.split("<main", 1)[1]

    def test_editing_keeps_the_choices(self, client, me):
        hall = LocationFactory(name="The Garage")
        cup = ChampionshipFactory(created_by=me, location=hall, status=Championship.Status.IN_PROGRESS)
        html = _html(client.get(reverse("pingpong:championship_edit", args=[cup.pk])))
        assert re.search(rf'<option value="{hall.pk}" selected>The Garage', html)
        assert re.search(r'<option value="in_progress" selected>', html)
        assert "<details" not in html.split("<main", 1)[1].split("</main>")[0]

    def test_numbers_bring_up_the_number_keyboard(self, client):
        field = re.search(r'<input[^>]*name="max_participants"[^>]*>', _html(client.get(reverse(CREATE)))).group()
        assert 'inputmode="numeric"' in field


class TestPicker:
    def test_a_row_is_a_label_with_the_players_tile(self, client):
        long = PlayerFactory(name="Wolfeschlegelsteinhausenbergerdorff")
        html = _html(client.get(reverse(FRAGMENT)))
        row = re.search(rf'<label[^>]*>(?:(?!</label>).)*value="{long.pk}".*?</label>', html, re.S).group()
        assert long.name in row and "hue-fill" in row and "min-h-[44px]" in row

    def test_it_renders_its_own_target(self, client):
        """hx-swap="outerHTML": without the id the second swap finds nothing."""
        for kind in ("singles", "doubles"):
            html = _html(client.get(reverse(FRAGMENT), {"championship_type": kind}))
            assert html.count('id="private-participants-section"') == 1
            assert 'data-when="private"' in html

    def test_doubles_says_what_to_do_instead(self, client):
        assert "enter themselves with a partner" in _html(
            client.get(reverse(FRAGMENT), {"championship_type": "doubles"})
        )

    def test_queries_do_not_grow_with_the_players(self, client, django_assert_num_queries):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        client.get(reverse(FRAGMENT))  # the first request fills caches
        with CaptureQueriesContext(connection) as few:
            client.get(reverse(FRAGMENT))
        for _ in range(8):
            PlayerFactory()
        with django_assert_num_queries(len(few)):
            client.get(reverse(FRAGMENT))


class TestPlayerForm:
    ADD = "pingpong:player_add"

    def test_a_blank_name_is_refused_beside_the_field(self, client):
        html = _html(client.post(reverse(self.ADD), {
            "name": "  ", "nickname": "Ace", "playing_style": "hard_rubber", "notes": "Fast",
        }))
        assert "This field is required." in _wrapper(html, "name")
        assert 'value="Ace"' in html
        assert re.search(r'<option value="hard_rubber" selected>', html)
        assert ">\nFast</textarea>" in html

    def test_the_fields_are_the_same(self, client, me):
        html = _html(client.get(reverse(self.ADD))).split("<main", 1)[1]
        names = set(re.findall(r'name="(\w+)"', html.split("</main>")[0]))
        assert names == {"csrfmiddlewaretoken", "name", "nickname", "playing_style", "notes"}

    def test_an_unlisted_style_is_still_refused(self, client):
        client.post(reverse(self.ADD), {"name": "X", "playing_style": "chop"})
        assert not Player.objects.filter(name="X").exists()

    def test_cancel_goes_back_to_where_you_came_from(self, client, auth_client):
        other = PlayerFactory(name="Ada")
        staff = auth_client(PlayerFactory(user=UserFactory(is_staff=True), name="Boss").user)
        html = _html(staff.get(reverse("pingpong:player_edit", args=[other.pk])))
        cancel = re.search(r'<a href="([^"]+)" class="btn-[^>]*>(?:(?!</a>).)*Cancel', html, re.S)
        assert cancel.group(1) == reverse("pingpong:player_detail", args=[other.pk])
