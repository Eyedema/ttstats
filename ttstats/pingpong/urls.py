from django.urls import path
from . import live_lobby_views, match_games_views, season_views, views

app_name = "pingpong"

urlpatterns = [
    # Auth
    path("signup/", views.PlayerRegistrationView.as_view(), name="signup"),
    path("login/", views.CustomLoginView.as_view(), name="login"),
    path("verify-email/<str:token>/", views.EmailVerifyView.as_view(), name="email_verify"),
    path("resend-verification/", views.EmailResendVerificationView.as_view(), name="email_resend_verification"),

    # Core pages
    path("", views.DashboardView.as_view(), name="dashboard"),
    # Play is a tab, not a link in a list: the one screen that starts a
    # match. See PlayView and TAB_FOR_URL_NAME.
    path("play/", views.PlayView.as_view(), name="play"),
    path("leaderboard/", views.LeaderboardView.as_view(), name="leaderboard"),
    path("ratings/", views.HowRatingsWorkView.as_view(), name="how_ratings_work"),
    path("head-to-head/", views.HeadToHeadStatsView.as_view(), name="head_to_head"),
    path("calendar/", views.CalendarView.as_view(), name="calendar"),

    # Players
    path("players/", views.PlayerListView.as_view(), name="player_list"),
    path("players/add/", views.PlayerCreateView.as_view(), name="player_add"),
    path("players/<int:pk>/", views.PlayerDetailView.as_view(), name="player_detail"),
    path("players/<int:pk>/edit/", views.PlayerUpdateView.as_view(), name="player_edit"),

    # Matches
    path("matches/", views.MatchListView.as_view(), name="match_list"),
    path("matches/add/", views.MatchCreateView.as_view(), name="match_add"),
    # htmx: live validation of the match form, saving nothing.
    path("matches/validate/", views.MatchValidateView.as_view(), name="match_validate"),
    path("matches/<int:pk>/", views.MatchDetailView.as_view(), name="match_detail"),
    path("matches/<int:pk>/edit/", views.MatchUpdateView.as_view(), name="match_edit"),
    path("matches/<int:pk>/rematch/", views.match_rematch, name="match_rematch"),
    path(
        "matches/<int:match_pk>/add-game/",
        views.GameCreateView.as_view(),
        name="game_add",
    ),
    # Between-games recorder: game scores only, no points.
    path("matches/<int:pk>/games/", match_games_views.MatchGamesView.as_view(), name="match_games"),
    path("matches/<int:pk>/games/sync/", match_games_views.MatchGamesSyncView.as_view(), name="match_games_sync"),
    path('match/<int:pk>/confirm/', views.match_confirm, name='match_confirm'),

    # Live scoreboard (KAN-4)
    path("matches/<int:pk>/live/", views.LiveScoreboardView.as_view(), name="live_scoreboard"),
    path("matches/<int:pk>/live/start/", views.LiveStartView.as_view(), name="live_start"),
    path("matches/<int:pk>/live/point/", views.LivePointView.as_view(), name="live_point"),
    path("matches/<int:pk>/live/state/", views.LiveStateView.as_view(), name="live_state"),
    path("matches/<int:pk>/live/side-switch/", views.LiveSideSwitchView.as_view(), name="live_side_switch"),
    path("matches/<int:pk>/live/undo/", views.LiveUndoView.as_view(), name="live_undo"),
    path("matches/<int:pk>/live/sync/", views.LiveSyncView.as_view(), name="live_sync"),
    path(
        "matches/<int:pk>/live/scorers/<int:player_pk>/remove/",
        views.LiveRemoveScorerView.as_view(),
        name="live_remove_scorer",
    ),
    # Shared live scoring (KAN-151 / KAN-152). The lobby is host-only; the
    # join URL carries a bearer token (TOKEN_PATH_PREFIXES in sentry.py).
    path("live/lobby/new/", live_lobby_views.LiveLobbyCreateView.as_view(), name="live_lobby_create"),
    path("live/lobby/<int:pk>/", live_lobby_views.LiveLobbyView.as_view(), name="live_lobby"),
    path("live/lobby/<int:pk>/status/", live_lobby_views.LiveLobbyStatusView.as_view(), name="live_lobby_status"),
    path("live/lobby/<int:pk>/cancel/", live_lobby_views.LiveLobbyCancelView.as_view(), name="live_lobby_cancel"),
    path("live/lobby/<int:pk>/join/", live_lobby_views.LiveLobbyClubJoinView.as_view(), name="live_lobby_join"),
    path("live/join/", live_lobby_views.LiveJoinResumeView.as_view(), name="live_join_resume"),
    path("live/join/<str:token>/", live_lobby_views.LiveJoinView.as_view(), name="live_join"),
    path("matches/schedule/", views.ScheduledMatchCreateView.as_view(), name="match_schedule"),
    path("scheduled-matches/<int:pk>/", views.ScheduledMatchDetailView.as_view(), name="scheduled_match_detail"),
    path("scheduled-matches/<int:scheduled_match_pk>/convert/", views.ScheduledMatchConvertView.as_view(), name="scheduled_match_convert"),
    path("scheduled-matches/<int:pk>/edit/", views.ScheduledMatchEditView.as_view(), name="scheduled_match_edit"),

    # Club administration (KAN-17). Not a tab: a club is a context, not a
    # destination -- see TAB_FOR_URL_NAME.
    path("club/switch/", views.ClubSwitchView.as_view(), name="club_switch"),
    path("club/settings/", views.ClubSettingsView.as_view(), name="club_settings"),
    path(
        "club/members/<int:membership_id>/role/",
        views.ClubMemberRoleView.as_view(),
        name="club_member_role",
    ),
    path(
        "club/members/<int:membership_id>/remove/",
        views.ClubMemberRemoveView.as_view(),
        name="club_member_remove",
    ),

    path(
        "club/invites/new/",
        views.ClubInviteCreateView.as_view(),
        name="club_invite_create",
    ),
    path(
        "club/invites/<int:invite_id>/revoke/",
        views.ClubInviteRevokeView.as_view(),
        name="club_invite_revoke",
    ),
    # The accept link. Deliberately short and outside /club/ -- this is the URL
    # people paste into WhatsApp.
    path(
        "join/<str:token>/",
        views.ClubInviteAcceptView.as_view(),
        name="club_invite_accept",
    ),

    # Passkey management
    path("passkeys/", views.PasskeyManagementView.as_view(), name="passkey_management"),

    # Push notifications. The service worker and manifest are NOT here -- they
    # have to be served from the site root to get a usable scope, so they live
    # in the project urls.py.
    path("notifications/", views.NotificationSettingsView.as_view(), name="notification_settings"),
    path("push/subscribe/", views.PushSubscribeView.as_view(), name="push_subscribe"),
    path("push/unsubscribe/", views.PushUnsubscribeView.as_view(), name="push_unsubscribe"),
    path("push/test/", views.PushTestView.as_view(), name="push_test"),

    path('championships/', views.ChampionshipListView.as_view(), name='championship_list'),
    path('championships/create/', views.ChampionshipCreateView.as_view(), name='championship_create'),
    # htmx fragment: the participant picker, re-rendered when the type changes.
    path(
        'championships/participants-fragment/',
        views.ChampionshipParticipantsFragmentView.as_view(),
        name='championship_participants_fragment',
    ),
    path('championships/<int:pk>/', views.ChampionshipDetailView.as_view(), name='championship_detail'),
    path('championships/<int:pk>/edit/', views.ChampionshipEditView.as_view(), name='championship_edit'),
    path('championships/<int:pk>/register/', views.ChampionshipRegisterView.as_view(), name='championship_register'),
    path('championships/<int:pk>/unregister/', views.ChampionshipUnregisterView.as_view(), name='championship_unregister'),
    path('championships/<int:pk>/start/', views.ChampionshipStartView.as_view(), name='championship_start'),

    # Season archive (KAN-51): frozen final tables, read-only.
    path('seasons/', season_views.SeasonArchiveListView.as_view(), name='season_archive'),
    path('seasons/<int:pk>/', season_views.SeasonArchiveDetailView.as_view(), name='season_archive_detail'),
]
