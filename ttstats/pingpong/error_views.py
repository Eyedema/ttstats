"""The app's own 404, 403, expired-form and 500 pages (KAN-183).

The installed app has no address bar and no Back button, so Django's bare
error pages are a dead end there. Wired in `ttstats/urls.py` (`handler403/404/
500`) and `settings/base.py` (`CSRF_FAILURE_VIEW`).

Every page is rendered WITHOUT a request, like the offline page: no context
processors, so no query, no session, no CSRF token, and nothing that a visitor
without an account or a player could break. The 500 runs when the database or
Redis may be down. Only the 403 looks at the user, to offer Log in or Today.

The exception's own message is never shown: a 404 must not say whether the
thing exists.
"""
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.exceptions import DisallowedHost
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils.http import url_has_allowed_host_and_scheme

STYLESHEET = "pingpong/css/app.css"


def _stylesheet_url():
    """The compiled CSS, or "" if the manifest cannot name it.

    `{% static %}` would raise there, and an error inside the 500 page leaves
    the visitor with nothing. The inline styles in `_error_base.html` suffice.
    """
    try:
        return staticfiles_storage.url(STYLESHEET)
    except Exception:
        return ""


def _render(template, status, **context):
    context["stylesheet_url"] = _stylesheet_url()
    return HttpResponse(render_to_string(template, context), status=status)


def _form_page_url(request):
    """The page the failed POST was sent from, if it is one of ours, else "".

    The Referer is untrusted, so it is checked like a `?next=`. It is kept
    absolute: its path alone could be `//elsewhere`.
    """
    referer = request.headers.get("Referer", "")
    try:
        ours = url_has_allowed_host_and_scheme(
            referer, {request.get_host()}, require_https=request.is_secure()
        )
    except DisallowedHost:
        return ""
    return referer if ours else ""


def page_not_found(request, exception):
    return _render("404.html", 404)


def permission_denied(request, exception):
    """Also what a rate limit raises (`Ratelimited` is a PermissionDenied)."""
    user = getattr(request, "user", None)
    return _render(
        "403.html", 403, logged_in=bool(user and user.is_authenticated)
    )


def csrf_failure(request, reason=""):
    """Django logs `reason`; the page only says how to carry on.

    The link is a plain GET of the page that held the form, so it cannot send
    the form again. Not this URL: many only accept a POST and answer 405.
    """
    return _render("403_csrf.html", 403, form_url=_form_page_url(request))


def server_error(request):
    """Reads the method and two headers only: no user, session or query."""
    if request.method in ("GET", "HEAD"):
        # href="" is the page itself, query string included.
        return _render("500.html", 500, can_retry=True, retry_url="")
    form_url = _form_page_url(request)
    return _render("500.html", 500, can_retry=bool(form_url), retry_url=form_url)
