"""The app's own 404, 403, expired-form and 500 pages (KAN-183).

pytest-django runs with DEBUG=False, which is what makes Django use them. The
e2e server runs with DEBUG=True, so the 404 and the 500 never show there; the
403 and the expired form do (tests/e2e/error-pages.spec.js).
"""
import re

import pytest
from django.core.cache.backends.locmem import LocMemCache
from django.core.exceptions import PermissionDenied
from django.core.signals import got_request_exception
from django.test import Client, RequestFactory
from django.urls import reverse

from pingpong import error_views, offline
from pingpong.models import Match
from pingpong.views import DashboardView

from .conftest import MatchFactory, PlayerFactory, UserFactory

VIEWERS = ("anonymous", "member", "no_player", "staff")
LOGIN = "/accounts/login/"
TODAY = "/pingpong/"


def _client(viewer="anonymous", **kwargs):
    client = Client(raise_request_exception=False, **kwargs)
    if viewer == "member":
        client.force_login(PlayerFactory(with_user=True).user)
    elif viewer == "no_player":
        client.force_login(UserFactory())
    elif viewer == "staff":
        client.force_login(UserFactory(is_staff=True))
    return client


def _links(response):
    return re.findall(r'<a href="([^"]*)"', response.content.decode())


def _assert_error_page(response, status, heading):
    assert response.status_code == status
    assert response["Content-Type"].startswith("text/html")
    html = response.content.decode()
    assert "data-error-page" in html
    assert heading in re.sub(r"\s+", " ", html)
    assert len(re.findall(r"<h1", html)) == 1
    # Readable in both themes with no stylesheet, and never a source of the
    # worker's identity, a token or a script.
    assert "prefers-color-scheme: light" in html
    assert "<script" not in html
    assert "ttstats-identity" not in html
    assert "csrfmiddlewaretoken" not in html
    assert offline.SNAPSHOT_HEADER not in response
    assert offline.IDENTITY_HEADER not in response
    assert _links(response)
    return html


def _raise(exc):
    def get(self, request, *args, **kwargs):
        raise exc

    return get


@pytest.mark.django_db
@pytest.mark.parametrize("viewer", VIEWERS)
class TestEveryViewer:
    def test_404(self, viewer):
        client = _client(viewer)
        response = client.get("/pingpong/no-such-page/")
        _assert_error_page(response, 404, "This page isn't here")
        assert _links(response) == [TODAY, reverse("pingpong:match_list")]
        for url in _links(response):
            assert client.get(url, follow=True).status_code == 200

    def test_403(self, viewer, monkeypatch):
        client = _client(viewer)
        with monkeypatch.context() as patched:
            patched.setattr(
                DashboardView, "dispatch", _raise(PermissionDenied("internal reason"))
            )
            response = client.get(TODAY)
        html = _assert_error_page(response, 403, "You can't do that")
        assert "wait a little" in html
        assert "internal reason" not in html
        assert _links(response) == [LOGIN if viewer == "anonymous" else TODAY]
        assert client.get(_links(response)[0], follow=True).status_code == 200

    def test_expired_form(self, viewer):
        client = _client(viewer, enforce_csrf_checks=True)
        page = "http://testserver" + LOGIN + "?next=/pingpong/matches/&a=1"
        response = client.post(LOGIN, {}, headers={"referer": page})
        html = _assert_error_page(response, 403, "This page was open too long")
        assert "Nothing was saved" in html
        assert _links(response) == [page.replace("&", "&amp;")]
        assert "<form" not in html

    def test_500(self, viewer, monkeypatch):
        client = _client(viewer)
        with monkeypatch.context() as patched:
            patched.setattr(DashboardView, "dispatch", _raise(RuntimeError("kaboom")))
            response = client.get(TODAY)
        html = _assert_error_page(response, 500, "Something broke on our side")
        assert "reported" in html
        assert "kaboom" not in html
        assert _links(response) == ["", TODAY]


@pytest.mark.django_db
class TestNotFound:
    def test_missing_and_hidden_match_are_identical(self):
        hidden = MatchFactory()
        client = _client("member")
        first = client.get(reverse("pingpong:match_detail", args=[hidden.pk]))
        gone = client.get(reverse("pingpong:match_detail", args=[hidden.pk + 999]))

        assert Match.objects.filter(pk=hidden.pk).exists()
        assert first.status_code == gone.status_code == 404
        assert first.content == gone.content

    def test_costs_no_query(self, django_assert_num_queries):
        with django_assert_num_queries(0):
            response = error_views.page_not_found(RequestFactory().get("/x/"), None)
        assert response.status_code == 404


@pytest.mark.django_db
class TestForbidden:
    def test_login_limit_shows_it(self, settings):
        settings.RATELIMIT_ENABLE = True
        client = _client()
        for _ in range(6):
            response = client.post(LOGIN, {"username": "x", "password": "y"})
        _assert_error_page(response, 403, "You can't do that")
        assert _links(response) == [LOGIN]


@pytest.mark.django_db
class TestExpiredForm:
    """Where "Reload the page" goes: the page that held the form, by GET."""

    def _post(self, url=LOGIN, **headers):
        return _client(enforce_csrf_checks=True).post(url, {}, headers=headers)

    def test_post_only_url_goes_back_to_the_form(self):
        # A GET on /accounts/logout/ is a blank 405.
        response = self._post("/accounts/logout/", referer="http://testserver/pingpong/")
        assert _links(response) == ["http://testserver/pingpong/"]

    @pytest.mark.parametrize("referer", [
        "https://evil.example/pingpong/",
        "http://testserver.evil.example/",
        "//evil.example/",
        "javascript:alert(1)",
        "http://[broken",
    ])
    def test_foreign_referer_is_never_linked(self, referer):
        response = self._post(referer=referer)
        _assert_error_page(response, 403, "This page was open too long")
        assert _links(response) == [TODAY]

    def test_no_referer_falls_back_to_today(self):
        response = self._post()
        assert _links(response) == [TODAY]
        assert "Reload the page" not in response.content.decode()


class TestServerError:
    """No `django_db` mark: any query raises, as with the database down."""

    @pytest.fixture
    def no_cache(self, monkeypatch):
        def down(self, *args, **kwargs):
            raise ConnectionError("cache is down")

        for name in ("get", "set", "add", "incr", "delete", "touch", "has_key"):
            monkeypatch.setattr(LocMemCache, name, down)

    def test_renders_with_database_and_cache_down(self, no_cache):
        client = _client()
        client.cookies["sessionid"] = "a" * 32  # makes the session a query
        response = client.get(TODAY)
        _assert_error_page(response, 500, "Something broke on our side")

    def test_renders_without_the_stylesheet_in_the_manifest(self, monkeypatch):
        def missing(name, *args, **kwargs):
            raise ValueError(f"Missing staticfiles manifest entry for {name!r}")

        monkeypatch.setattr(error_views.staticfiles_storage, "url", missing)
        response = error_views.server_error(RequestFactory().get("/x/"))
        html = _assert_error_page(response, 500, "Something broke on our side")
        assert "stylesheet" not in html

    def test_never_reads_the_user_or_the_session(self):
        class Untouchable:
            def __getattr__(self, name):
                raise AssertionError(f"read .{name}")

        request = RequestFactory().get("/x/")
        request.user = request.session = Untouchable()
        assert error_views.server_error(request).status_code == 500

    def test_after_a_post_try_again_goes_to_the_form(self):
        # "" would GET the POST's URL, often a blank 405.
        request = RequestFactory().post(
            "/pingpong/matches/1/rematch/",
            headers={"referer": "http://testserver/pingpong/matches/1/"},
        )
        response = error_views.server_error(request)
        assert _links(response) == ["http://testserver/pingpong/matches/1/", TODAY]

    def test_a_refused_host_does_not_break_it(self):
        request = RequestFactory().post(
            "/x/", headers={"host": "nope.example", "referer": "http://nope.example/"}
        )
        assert _links(error_views.server_error(request)) == [TODAY]


@pytest.mark.django_db
class TestNothingElseChanged:
    def test_500_still_signals_so_sentry_reports_it(self, monkeypatch):
        seen = []

        def listen(sender, **kwargs):
            seen.append(True)

        got_request_exception.connect(listen)
        try:
            monkeypatch.setattr(DashboardView, "dispatch", _raise(RuntimeError("x")))
            assert _client().get(TODAY).status_code == 500
        finally:
            got_request_exception.disconnect(listen)
        assert seen == [True]

    def test_500_page_makes_no_query(self, django_assert_num_queries):
        with django_assert_num_queries(0):
            error_views.server_error(RequestFactory().get("/x/"))

    def test_admin_still_sends_a_visitor_to_its_login(self):
        response = _client().get("/admin/no-such/")
        assert response.status_code == 302
        assert "/admin/login/" in response["Location"]
