"""Tests for the web push transport layer and its models.

Everything that touches the network goes through `pywebpush.webpush`, which is
patched here. The point of `push.py` being a thin transport is that these
tests can be exhaustive about failure modes without any of the event logic
getting in the way -- see test_notifications.py for the other half.
"""

import pytest
from unittest.mock import MagicMock, patch

from django.test import override_settings

from pingpong.models import NotificationKind, NotificationPreference, PushSubscription
from pingpong import push

from .conftest import UserFactory

# Fake keys: push.webpush_enabled() only checks that both are non-empty, and
# webpush() itself is always mocked, so these never have to be valid.
with_vapid = override_settings(
    VAPID_PUBLIC_KEY='test-public-key',
    VAPID_PRIVATE_KEY='test-private-key',
    VAPID_ADMIN_EMAIL='mailto:test@example.com',
)


def make_subscription(user, endpoint='https://fcm.googleapis.com/fcm/send/abc'):
    return PushSubscription.objects.create(
        user=user, endpoint=endpoint, p256dh='p256dh-key', auth='auth-key'
    )


def webpush_error(status_code):
    """A WebPushException carrying an HTTP status, as pywebpush raises."""
    from pywebpush import WebPushException

    exc = WebPushException('boom')
    exc.response = MagicMock(status_code=status_code)
    return exc


@pytest.mark.django_db
class TestNotificationPreference:
    def test_for_user_creates_a_row_on_demand(self):
        user = UserFactory()
        NotificationPreference.objects.filter(user=user).delete()

        prefs = NotificationPreference.for_user(user)

        assert prefs.pk is not None
        assert NotificationPreference.objects.filter(user=user).count() == 1

    def test_for_user_is_idempotent(self):
        user = UserFactory()

        first = NotificationPreference.for_user(user)
        second = NotificationPreference.for_user(user)

        assert first.pk == second.pk

    def test_created_by_signal_on_user_creation(self):
        user = UserFactory()

        assert NotificationPreference.objects.filter(user=user).exists()

    def test_wants_reads_the_matching_field(self):
        prefs = NotificationPreference.for_user(UserFactory())
        prefs.push_match_result = False
        prefs.save()

        assert prefs.wants(NotificationKind.MATCH_CONFIRMATION) is True
        assert prefs.wants(NotificationKind.MATCH_RESULT) is False

    def test_overtake_is_off_by_default(self):
        # The one notification that fires without the user having done
        # anything, so it has to be opted into.
        prefs = NotificationPreference.for_user(UserFactory())

        assert prefs.wants(NotificationKind.LEADERBOARD_OVERTAKE) is False

    def test_season_ended_is_on_by_default(self):
        # Once per season per player, and muting it still leaves the email:
        # push is the quieter channel, so on is the conservative default.
        prefs = NotificationPreference.for_user(UserFactory())

        assert prefs.wants(NotificationKind.SEASON_ENDED) is True

    def test_unknown_kind_defaults_to_wanted(self):
        # A new notification type shipped without its preference field should
        # be noisy and get noticed, not silently deliver to nobody.
        prefs = NotificationPreference.for_user(UserFactory())

        assert prefs.wants('some_kind_that_does_not_exist') is True


@pytest.mark.django_db
class TestPushSubscriptionModel:
    def test_subscription_info_matches_pywebpush_shape(self):
        sub = make_subscription(UserFactory())

        assert sub.subscription_info == {
            'endpoint': 'https://fcm.googleapis.com/fcm/send/abc',
            'keys': {'p256dh': 'p256dh-key', 'auth': 'auth-key'},
        }

    def test_endpoint_is_unique(self):
        from django.db import IntegrityError

        user = UserFactory()
        make_subscription(user)

        with pytest.raises(IntegrityError):
            make_subscription(UserFactory())


class TestIsPushEndpoint:
    @pytest.mark.parametrize('url', [
        'https://fcm.googleapis.com/fcm/send/abc',
        'https://updates.push.services.mozilla.com/wpush/v2/abc',
        'https://web.push.apple.com/abc',
        'https://wns2-par02p.notify.windows.com/w/?token=abc',
    ])
    def test_accepts_real_push_services(self, url):
        assert push.is_push_endpoint(url) is True

    @pytest.mark.parametrize('url', [
        'http://fcm.googleapis.com/fcm/send/abc',
        'https://192.168.1.10/abc',
        'https://[::1]/abc',
        'https://localhost:8000/abc',
        'https:///abc',
        'https://redis:6379/',                       # a compose service name
        'https://127.1/abc',                         # other spellings of
        'https://2130706433/abc',                    # 127.0.0.1
        'https://localhost./abc',
        'https://push.example.com/abc',
        'https://evil-fcm.googleapis.com/abc',
        'https://fcm.googleapis.com.evil.com/abc',
        'https://evilpush.apple.com/abc',
        'https://fcm.googleapis.com:8443/abc',
        'https://fcm.googleapis.com:port/abc',
        'https://user@fcm.googleapis.com/abc',
        # urlsplit reads Google's host here, urllib3 reads evil.com.
        'https://evil.com\\@fcm.googleapis.com/abc',
        '',
        None,
        42,
    ])
    def test_refuses_anything_else(self, url):
        assert push.is_push_endpoint(url) is False


@pytest.mark.django_db
class TestSendRefusesAStoredBadEndpoint:
    @with_vapid
    def test_never_posts_and_prunes_the_row(self):
        # A row stored before subscribe validated the endpoint.
        sub = make_subscription(UserFactory(), endpoint='http://redis:6379/')

        with patch('pywebpush.webpush') as mock_webpush:
            result = push.send_to_subscription(sub, {'title': 'hi'})

        assert result is False
        assert not mock_webpush.called
        assert not PushSubscription.objects.filter(pk=sub.pk).exists()


@pytest.mark.django_db
class TestRedirectsAreNotFollowed:
    @with_vapid
    def test_the_session_given_to_pywebpush_stops_at_the_redirect(self):
        import requests
        from requests.adapters import BaseAdapter

        contacted = []

        class Redirects(BaseAdapter):
            """Every URL answers 307 to an address inside the network."""

            def send(self, request, **kwargs):
                contacted.append(request.url)
                response = requests.Response()
                response.status_code = 307
                response.headers['Location'] = 'http://redis:6379/'
                response.url, response.request = request.url, request
                response._content = b''
                return response

            def close(self):
                pass

        sub = make_subscription(UserFactory())
        with patch('pywebpush.webpush') as mock_webpush:
            push.send_to_subscription(sub, {'title': 'hi'})
        session = mock_webpush.call_args.kwargs['requests_session']
        session.mount('https://', Redirects())
        session.mount('http://', Redirects())

        assert session.post(sub.endpoint, timeout=1).status_code == 307
        assert contacted == [sub.endpoint]


class TestWebpushEnabled:
    def test_false_without_keys(self):
        with override_settings(VAPID_PUBLIC_KEY='', VAPID_PRIVATE_KEY=''):
            assert push.webpush_enabled() is False

    def test_false_with_only_one_key(self):
        with override_settings(VAPID_PUBLIC_KEY='pub', VAPID_PRIVATE_KEY=''):
            assert push.webpush_enabled() is False

    @with_vapid
    def test_true_with_both_keys(self):
        assert push.webpush_enabled() is True


class TestBuildPayload:
    def test_tag_defaults_to_kind(self):
        payload = push.build_payload(
            title='T', body='B', url='/u/', kind='match_result'
        )

        assert payload['tag'] == 'match_result'

    def test_explicit_tag_wins(self):
        payload = push.build_payload(
            title='T', body='B', url='/u/', kind='match_result', tag='match-7'
        )

        assert payload['tag'] == 'match-7'


@pytest.mark.django_db
class TestSendToSubscription:
    @with_vapid
    def test_success_stamps_last_success_and_clears_failures(self):
        sub = make_subscription(UserFactory())
        sub.failure_count = 3
        sub.save()

        with patch('pywebpush.webpush') as mock_webpush:
            result = push.send_to_subscription(sub, {'title': 'hi'})

        assert result is True
        assert mock_webpush.called
        sub.refresh_from_db()
        assert sub.last_success_at is not None
        assert sub.failure_count == 0

    @with_vapid
    @pytest.mark.parametrize('status', [404, 410])
    def test_gone_status_prunes_the_subscription(self, status):
        # A dead device must not linger: it would keep the user looking
        # "reachable" and so keep suppressing their email fallback forever.
        sub = make_subscription(UserFactory())

        with patch('pywebpush.webpush', side_effect=webpush_error(status)):
            result = push.send_to_subscription(sub, {'title': 'hi'})

        assert result is False
        assert not PushSubscription.objects.filter(pk=sub.pk).exists()

    @with_vapid
    def test_transient_status_keeps_the_row_and_counts_the_failure(self):
        sub = make_subscription(UserFactory())

        with patch('pywebpush.webpush', side_effect=webpush_error(500)):
            result = push.send_to_subscription(sub, {'title': 'hi'})

        assert result is False
        sub.refresh_from_db()
        assert sub.failure_count == 1

    @with_vapid
    def test_unexpected_exception_is_swallowed(self):
        # A dead push service must never be able to fail a match save.
        sub = make_subscription(UserFactory())

        with patch('pywebpush.webpush', side_effect=OSError('DNS is down')):
            result = push.send_to_subscription(sub, {'title': 'hi'})

        assert result is False
        sub.refresh_from_db()
        assert sub.failure_count == 1

    def test_no_op_when_push_is_not_configured(self):
        sub = make_subscription(UserFactory())

        with override_settings(VAPID_PUBLIC_KEY='', VAPID_PRIVATE_KEY=''):
            with patch('pywebpush.webpush') as mock_webpush:
                result = push.send_to_subscription(sub, {'title': 'hi'})

        assert result is False
        assert not mock_webpush.called


@pytest.mark.django_db
class TestSendToUser:
    @with_vapid
    def test_delivers_to_every_device(self):
        user = UserFactory()
        make_subscription(user, 'https://fcm.googleapis.com/fcm/send/one')
        make_subscription(user, 'https://fcm.googleapis.com/fcm/send/two')

        with patch('pywebpush.webpush') as mock_webpush:
            delivered = push.send_to_user(
                user, kind=NotificationKind.MATCH_RESULT,
                title='T', body='B', url='/u/',
            )

        assert delivered == 2
        assert mock_webpush.call_count == 2

    @with_vapid
    def test_returns_zero_with_no_devices(self):
        user = UserFactory()

        delivered = push.send_to_user(
            user, kind=NotificationKind.MATCH_RESULT, title='T', body='B', url='/u/'
        )

        assert delivered == 0

    @with_vapid
    def test_muted_kind_is_not_sent(self):
        user = UserFactory()
        make_subscription(user)
        prefs = NotificationPreference.for_user(user)
        prefs.push_match_result = False
        prefs.save()

        with patch('pywebpush.webpush') as mock_webpush:
            delivered = push.send_to_user(
                user, kind=NotificationKind.MATCH_RESULT,
                title='T', body='B', url='/u/',
            )

        assert delivered == 0
        assert not mock_webpush.called

    @with_vapid
    def test_respect_preferences_false_bypasses_the_mute(self):
        # The "send a test" button: the user just pressed it, so they want
        # this one regardless of what they have muted.
        user = UserFactory()
        make_subscription(user)
        prefs = NotificationPreference.for_user(user)
        prefs.push_match_result = False
        prefs.save()

        with patch('pywebpush.webpush'):
            delivered = push.send_to_user(
                user, kind=NotificationKind.MATCH_RESULT,
                title='T', body='B', url='/u/', respect_preferences=False,
            )

        assert delivered == 1

    @with_vapid
    def test_none_user_is_not_an_error(self):
        assert push.send_to_user(
            None, kind=NotificationKind.MATCH_RESULT, title='T', body='B', url='/u/'
        ) == 0

    @with_vapid
    def test_partial_delivery_counts_only_what_worked(self):
        user = UserFactory()
        make_subscription(user, 'https://fcm.googleapis.com/fcm/send/one')
        make_subscription(user, 'https://fcm.googleapis.com/fcm/send/two')

        with patch('pywebpush.webpush', side_effect=[None, webpush_error(500)]):
            delivered = push.send_to_user(
                user, kind=NotificationKind.MATCH_RESULT,
                title='T', body='B', url='/u/',
            )

        assert delivered == 1


def _send(user, kind, **kwargs):
    return push.send_to_user(user, kind=kind, title='T', body='B', url='/u/', **kwargs)


@pytest.mark.django_db
class TestSendToUserRateLimit:
    """The daily limits (KAN-38) are enforced here, in the one send path every
    notify_* goes through. A suppressed push counts as not delivered, so the
    caller's email fallback still applies."""

    @with_vapid
    def test_second_season_ended_push_in_a_day_is_suppressed(self, caplog):
        caplog.set_level('INFO', logger='pingpong.notification_limits')
        user = UserFactory()
        make_subscription(user)

        with patch('pywebpush.webpush') as mock_webpush:
            first = _send(user, NotificationKind.SEASON_ENDED)
            second = _send(user, NotificationKind.SEASON_ENDED)

        assert (first, second) == (1, 0)
        assert mock_webpush.call_count == 1
        assert 'suppressed' in caplog.text

    @with_vapid
    def test_existing_kinds_are_not_limited_in_normal_use(self):
        # A long club night: many confirmation and result pushes for one
        # player. None may be suppressed.
        user = UserFactory()
        make_subscription(user)

        with patch('pywebpush.webpush'):
            delivered = [
                _send(user, kind)
                for _ in range(10)
                for kind in (NotificationKind.MATCH_CONFIRMATION, NotificationKind.MATCH_RESULT)
            ]

        assert delivered == [1] * 20

    @with_vapid
    @override_settings(NOTIFICATION_DAILY_CEILING=2)
    def test_overall_ceiling_applies(self):
        user = UserFactory()
        make_subscription(user)

        with patch('pywebpush.webpush'):
            delivered = [_send(user, NotificationKind.MATCH_RESULT) for _ in range(3)]

        assert delivered == [1, 1, 0]

    @with_vapid
    def test_fails_closed_when_the_cache_is_down(self):
        from pingpong import notification_limits

        user = UserFactory()
        make_subscription(user)

        with patch.object(notification_limits.cache, 'add', side_effect=ConnectionError('down')), \
                patch('pywebpush.webpush') as mock_webpush:
            delivered = _send(user, NotificationKind.SEASON_ENDED)

        assert delivered == 0
        assert not mock_webpush.called

    @with_vapid
    def test_a_user_with_no_device_does_not_spend_the_budget(self):
        user = UserFactory()
        assert _send(user, NotificationKind.SEASON_ENDED) == 0
        make_subscription(user)

        with patch('pywebpush.webpush'):
            assert _send(user, NotificationKind.SEASON_ENDED) == 1

    @with_vapid
    def test_a_muted_kind_does_not_spend_the_budget(self):
        user = UserFactory()
        make_subscription(user)
        prefs = NotificationPreference.for_user(user)
        prefs.push_season_ended = False
        prefs.save()
        assert _send(user, NotificationKind.SEASON_ENDED) == 0
        prefs.push_season_ended = True
        prefs.save()

        with patch('pywebpush.webpush'):
            assert _send(user, NotificationKind.SEASON_ENDED) == 1

    @with_vapid
    def test_the_user_requested_test_push_bypasses_the_limits(self):
        user = UserFactory()
        make_subscription(user)

        with patch('pywebpush.webpush'):
            _send(user, NotificationKind.SEASON_ENDED)
            delivered = _send(
                user, NotificationKind.SEASON_ENDED, respect_preferences=False
            )

        assert delivered == 1


@pytest.mark.django_db
class TestUserHasPush:
    @with_vapid
    def test_true_with_a_subscription(self):
        user = UserFactory()
        make_subscription(user)

        assert push.user_has_push(user) is True

    @with_vapid
    def test_false_without_a_subscription(self):
        assert push.user_has_push(UserFactory()) is False

    def test_false_when_push_is_not_configured(self):
        user = UserFactory()
        make_subscription(user)

        with override_settings(VAPID_PUBLIC_KEY='', VAPID_PRIVATE_KEY=''):
            assert push.user_has_push(user) is False

    @with_vapid
    def test_false_for_a_muted_kind(self):
        # Muting a push is not the same as asking to hear nothing, so this
        # returning False is what keeps the email fallback firing.
        user = UserFactory()
        make_subscription(user)
        prefs = NotificationPreference.for_user(user)
        prefs.push_match_result = False
        prefs.save()

        assert push.user_has_push(user, NotificationKind.MATCH_RESULT) is False
        assert push.user_has_push(user, NotificationKind.MATCH_CONFIRMATION) is True
