"""The account pages in the new design (KAN-184): markup only.

What the browser makes of them (the passkey button, no JavaScript, both themes)
is in tests/e2e/account-pages*.spec.js.
"""
import re

import pytest
from django.test import Client
from django.urls import reverse
from django_otp_webauthn.models import WebAuthnCredential

from pingpong.models import ClubRole, PushSubscription

from .conftest import ClubFactory, ClubMembershipFactory, PlayerFactory, UserFactory

LOGIN = reverse("login")
SIGNUP = reverse("pingpong:signup")
PASSKEYS = reverse("pingpong:passkey_management")
NOTIFICATIONS = reverse("pingpong:notification_settings")
CLUB = reverse("pingpong:club_settings")

NEW_ACCOUNT = {
    "username": "newbie", "email": "newbie@example.com", "full_name": "New Player",
    "nickname": "", "playing_style": "hard_rubber",
    "password1": "Str0ngP@ssw0rd!", "password2": "Str0ngP@ssw0rd!",
}


def _html(response):
    assert response.status_code == 200
    return response.content.decode()


def _control(html, name):
    return re.search(rf'<(?:input|select)[^>]*\bname="{name}"[^>]*>', html).group()


@pytest.fixture
def owner(settings):
    """A verified club owner with a player, logged in: (client, club)."""
    settings.FEATURE_FLAGS = {"clubs": True, "tenancy_canary": False}
    club = ClubFactory()
    player = PlayerFactory(with_user=True, club=club)
    ClubMembershipFactory(club=club, user=player.user, role=ClubRole.OWNER)
    client = Client()
    client.force_login(player.user)
    client.user = player.user
    return client, club


@pytest.mark.django_db
class TestEveryPage:
    def _pages(self, owner):
        client, _ = owner
        WebAuthnCredential.objects.create(
            user=client.user, credential_id=b"1", public_key=b"k", name="Phone"
        )
        return {
            "login": _html(Client().get(LOGIN)),
            "signup": _html(Client().get(SIGNUP)),
            "verify": _html(Client().post(SIGNUP, NEW_ACCOUNT)),
            "passkeys": _html(client.get(PASSKEYS)),
            "notifications": _html(client.get(NOTIFICATIONS)),
            "club": _html(client.get(CLUB)),
        }

    def test_tab_title_names_the_app(self, owner):
        for name, html in self._pages(owner).items():
            title = re.search(r"<title>(.*?)</title>", html).group(1)
            assert title.endswith(" - TTStats"), name

    def test_no_emoji_and_no_old_card_classes(self, owner):
        old = re.compile("[\U0001f300-\U0001faff\u26a0]|rounded-|shadow-sm|bg-card|bg-primary")
        for name, html in self._pages(owner).items():
            body = html[html.index("<main"):html.index("</main>")]
            assert not old.search(body), (name, old.search(body))

    def test_the_top_bars_title_is_not_repeated(self, owner):
        pages = self._pages(owner)
        for name, title in (
            ("passkeys", "Passkeys"), ("notifications", "Notifications"), ("club", "Club settings"),
        ):
            html = pages[name]
            assert re.search(rf'vt-title[^>]*>{title}<', html), name
            body = html[html.index("<main"):html.index("</main>")]
            assert title not in re.findall(r"<h\d[^>]*>\s*(.*?)\s*</h\d>", body), name


@pytest.mark.django_db
class TestLogin:
    def test_without_the_script_only_the_password_form_is_rendered(self):
        """A passkey button that nothing drives would be a dead end."""
        html = _html(Client().get(LOGIN))
        visible = re.sub(r"<template.*?</template>", "", html, flags=re.S)
        assert 'id="passkey-verification-placeholder"' in visible
        assert 'id="passkey-verification-button"' not in visible
        assert "btn-paddle" in re.search(r'<button type="submit"[^>]*>', visible).group()

    def test_the_hooks_the_passkey_script_needs(self):
        html = _html(Client().get(LOGIN + "?next=/pingpong/matches/"))
        available = re.search(
            r'<template id="passkey-verification-available-template">(.*?)</template>', html, re.S
        ).group(1)
        assert 'id="passkey-verification-button"' in available
        assert re.search(r'id="passkey-verification-status-message"[^>]*\bhidden\b', available)
        # The script sets the button's textContent: an icon inside would be lost.
        assert "<svg" not in re.search(r"<button.*?</button>", available, re.S).group()
        assert 'id="passkey-verification-unavailable-template"' in html
        assert '"autocompleteLoginFieldSelector": "#id_username"' in html
        assert '<input type="hidden" name="next" value="/pingpong/matches/">' in html

    def test_fields_help_the_phone_fill_them_in(self):
        html = _html(Client().get(LOGIN))
        assert 'autocomplete="username"' in _control(html, "username")
        assert 'autocapitalize="none"' in _control(html, "username")
        assert 'autocomplete="current-password"' in _control(html, "password")
        for name in ("username", "password"):
            assert "field-input" in _control(html, name)

    def test_a_wrong_password_says_so_and_keeps_the_username(self):
        html = _html(Client().post(LOGIN, {"username": "ada", "password": "nope"}))
        assert "Wrong username or password" in html
        assert 'value="ada"' in _control(html, "username")
        assert "nope" not in html

    def test_an_empty_password_is_said_at_the_field(self):
        html = _html(Client().post(LOGIN, {"username": "ada", "password": ""}))
        assert "This field is required." in html
        assert "Wrong username or password" not in html


@pytest.mark.django_db
class TestSignup:
    def test_fields_help_the_phone_fill_them_in(self):
        html = _html(Client().get(SIGNUP))
        for name, value in (
            ("username", "username"), ("email", "email"), ("full_name", "name"),
            ("nickname", "nickname"), ("password1", "new-password"),
            ("password2", "new-password"),
        ):
            assert f'autocomplete="{value}"' in _control(html, name), name
        assert 'type="email"' in _control(html, "email")

    def test_help_is_text_and_does_not_repeat_the_label(self):
        html = _html(Client().get(SIGNUP))
        assert "At least 8 characters" in html
        assert "&lt;ul&gt;" not in html and "for verification" not in html

    def test_an_error_is_next_to_its_field_and_the_choices_survive(self):
        html = _html(Client().post(SIGNUP, {**NEW_ACCOUNT, "email": "nope"}))
        field = html[html.index('name="email"'):html.index('name="full_name"')]
        assert "Enter a valid email address." in field
        assert 'value="newbie"' in _control(html, "username")
        assert '<option value="hard_rubber" selected>' in html

    def test_the_verify_page_names_the_address_and_leads_to_login(self):
        html = _html(Client().post(SIGNUP, NEW_ACCOUNT))
        assert "newbie@example.com" in html
        assert f'href="{LOGIN}?next={reverse("pingpong:dashboard")}"' in html


@pytest.mark.django_db
class TestPasskeyPage:
    def test_without_the_script_there_is_no_button_but_a_reason(self, owner):
        html = _html(owner[0].get(PASSKEYS))
        visible = re.sub(r"<template.*?</template>", "", html, flags=re.S)
        assert 'id="passkey-register-button"' not in visible
        assert "Adding a passkey needs JavaScript." in visible
        for hook in (
            "passkey-registration-placeholder", "passkey-registration-available-template",
            "passkey-registration-unavailable-template", "passkey-register-button",
            "passkey-register-status-message",
        ):
            assert html.count(f'id="{hook}"') == 1, hook

    def test_each_delete_button_names_its_passkey(self, owner):
        client, _ = owner
        for name in ("Phone", "Laptop"):
            WebAuthnCredential.objects.create(
                user=client.user, credential_id=name.encode(), public_key=b"k", name=name
            )
        html = _html(client.get(PASSKEYS))
        assert 'aria-label="Delete Phone"' in html and 'aria-label="Delete Laptop"' in html


@pytest.mark.django_db
class TestNotificationPage:
    def test_every_device_state_starts_hidden(self, owner):
        client, _ = owner
        PushSubscription.objects.create(
            user=client.user, endpoint="https://push.invalid/1", p256dh="p", auth="a"
        )
        html = _html(client.get(NOTIFICATIONS))
        states = re.findall(r'<div data-push-state="([\w-]+)" class="([^"]*)"', html)
        assert {name for name, _ in states} == {
            "on", "off", "denied", "ios-install", "unsupported", "unconfigured",
        }
        assert all("hidden" in css.split() for _, css in states)
        assert "Unknown device" in html


@pytest.mark.django_db
class TestClubSettings:
    def test_each_members_role_is_a_labelled_select_on_their_role(self, owner):
        client, club = owner
        admin = ClubMembershipFactory(
            club=club, user=UserFactory(username="grace"), role=ClubRole.ADMIN
        )
        ClubMembershipFactory(club=club, user=UserFactory(username="linus"), role=ClubRole.MEMBER)
        html = _html(client.get(CLUB))

        assert html.count('name="role"') == 2, "one per member the owner outranks, not themselves"
        select = re.search(
            rf'<select[^>]*id="id_member_{admin.pk}_role".*?</select>', html, re.S
        ).group()
        assert "field-input" in select
        assert re.findall(r'value="(\w+)" selected', select) == [ClubRole.ADMIN]
        assert re.search(
            rf'<label[^>]*for="id_member_{admin.pk}_role">Role of grace</label>', html
        )
        assert 'aria-label="Remove linus"' in html

    def test_setting_a_role_from_the_page_works(self, owner):
        client, club = owner
        target = ClubMembershipFactory(club=club, user=UserFactory(), role=ClubRole.MEMBER)
        response = client.post(
            reverse("pingpong:club_member_role", args=[target.pk]), {"role": ClubRole.ADMIN},
            follow=True,
        )
        assert re.search(r'value="admin" selected', _html(response))
