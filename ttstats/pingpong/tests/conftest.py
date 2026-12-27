import factory
import pytest
from datetime import date, time, timedelta
from django.contrib.auth.models import User
from django.core.cache import cache as django_cache
from django.test import Client
from factory.django import DjangoModelFactory

from pingpong import live_scoring
from pingpong.achievement_definitions import ACHIEVEMENT_DEFINITIONS
from pingpong.models import Achievement, Championship, ChampionshipEntry, ChampionshipEntryMember, Club, ClubMembership, ClubRole, Game, JobRun, LiveLobby, LiveScorer, Location, Match, MatchConfirmation, Player, PlayerRating, ScheduledMatch, Season, SeasonStanding, Side
from pingpong.services import create_live_match, set_match_sides, set_scheduled_match_sides


# ---------------------------------------------------------------------------
# Factories
# ---------------------------------------------------------------------------

class UserFactory(DjangoModelFactory):
    class Meta:
        model = User

    username = factory.Sequence(lambda n: f"user{n}")
    email = factory.LazyAttribute(lambda o: f"{o.username}@example.com")

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        password = kwargs.pop("password", "testpass123")
        manager = cls._get_manager(model_class)
        return manager.create_user(*args, password=password, **kwargs)


class ClubFactory(DjangoModelFactory):
    """A tenancy boundary. Deliberately NOT a default anywhere else: every
    other factory leaves `club` None so the ~35 pre-tenancy test files keep
    asserting pre-tenancy behaviour without modification."""

    class Meta:
        model = Club

    name = factory.Sequence(lambda n: f"Club {n}")
    slug = factory.Sequence(lambda n: f"club-{n}")
    description = ""


class ClubMembershipFactory(DjangoModelFactory):
    class Meta:
        model = ClubMembership

    club = factory.SubFactory(ClubFactory)
    user = factory.SubFactory(UserFactory)
    # The model default. Pass role=ClubRole.OWNER/ADMIN where the test is
    # about permissions -- least privilege is the right default here.
    role = ClubRole.MEMBER


class SeasonFactory(DjangoModelFactory):
    """A club season. Nothing else defaults to one, so existing tests are
    unaffected: each call makes its own club unless given one, and the dates
    step 100 days per instance from 1990 so seasons sharing a club never
    overlap (and never contain a match a test dated "now")."""

    class Meta:
        model = Season

    club = factory.SubFactory(ClubFactory)
    name = factory.Sequence(lambda n: f"Season {n}")
    starts_on = factory.Sequence(lambda n: date(1990, 1, 1) + timedelta(days=100 * n))
    ends_on = factory.LazyAttribute(lambda o: o.starts_on + timedelta(days=89))
    archived_at = None


class JobRunFactory(DjangoModelFactory):
    """A scheduled-job log row; pass ``started_at`` to age it."""

    class Meta:
        model = JobRun

    name = factory.Sequence(lambda n: f"job_{n}")
    status = JobRun.Status.SUCCESS


class LocationFactory(DjangoModelFactory):
    class Meta:
        model = Location

    name = factory.Sequence(lambda n: f"Location {n}")
    address = factory.Faker("address")
    notes = ""


class PlayerFactory(DjangoModelFactory):
    class Meta:
        model = Player

    name = factory.Sequence(lambda n: f"Player {n}")
    nickname = ""
    playing_style = "normal"
    # None by default on purpose. Every pre-tenancy test must keep describing
    # pre-tenancy behaviour; pass club= explicitly where tenancy is the subject.
    club = None

    class Params:
        with_user = factory.Trait(
            user=factory.SubFactory(UserFactory),
        )


class PlayerRatingFactory(DjangoModelFactory):
    """A PlayerRating row: all-time singles unless told otherwise. For tests
    that need a player to arrive with format history already in place.

    Unrated (NULL Glicko state) by default; pass `glicko_rating`, `rd`,
    `volatility` and `last_rated_on` for a rated row."""

    class Meta:
        model = PlayerRating

    player = factory.SubFactory(PlayerFactory)
    club = None
    season = None
    format = "singles"
    matches = 0


class SeasonStandingFactory(DjangoModelFactory):
    """A frozen final-table row (KAN-51). `player_name` defaults to the
    player's name at creation, as rollover freezes it; `matches` is
    `wins + losses`."""

    class Meta:
        model = SeasonStanding

    season = factory.SubFactory(SeasonFactory)
    format = "singles"
    player = factory.SubFactory(PlayerFactory)
    player_name = factory.LazyAttribute(lambda o: o.player.name if o.player else "Deleted player")
    rank = 1
    rating = 1500
    wins = 1
    losses = 0
    matches = factory.LazyAttribute(lambda o: o.wins + o.losses)
    notified_at = None


class MatchFactory(DjangoModelFactory):
    """Factory for Match. Sets side-1 and side-2 participants.

    Usage:
        # Singles (one player per side):
        match = MatchFactory(player1=p1, player2=p2)

        # Explicit sides:
        match = MatchFactory(team1_players=[p1], team2_players=[p2])

        # With confirmation:
        match = MatchFactory(player1=p1, player2=p2, confirmed=True)

        # For doubles:
        match = MatchFactory(
            is_double=True,
            team1_players=[p1, p2],
            team2_players=[p3, p4]
        )
    """
    class Meta:
        model = Match

    best_of = 5
    match_type = "casual"

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        # Extract special kwargs
        player1 = kwargs.pop('player1', None)
        player2 = kwargs.pop('player2', None)
        team1_players = kwargs.pop('team1_players', None)
        team2_players = kwargs.pop('team2_players', None)
        confirmed = kwargs.pop('confirmed', False)

        # Remove old-style confirmation kwargs (no longer exist on model)
        kwargs.pop('player1_confirmed', None)
        kwargs.pop('player2_confirmed', None)

        side1 = team1_players or [player1 or PlayerFactory(with_user=True)]
        side2 = team2_players or [player2 or PlayerFactory(with_user=True)]

        match = super()._create(model_class, *args, **kwargs)
        set_match_sides(match, side1, side2)
        match.save()  # recompute now that the sides exist

        if confirmed:
            confirm_match(match)

        return match


class LiveScorerFactory(DjangoModelFactory):
    """A phone's op stream on a live match (KAN-149).

    Defaults to a guest on side 2; pass ``role=LiveScorer.Role.HOST`` and
    ``side=Side.ONE`` for a host. ``live_match()`` creates the host row for
    you -- use this for the second scorer, or for a hand-built shape.
    """

    class Meta:
        model = LiveScorer

    match = factory.SubFactory(MatchFactory, is_live=True)
    player = factory.SubFactory(PlayerFactory, with_user=True)
    side = Side.TWO
    role = LiveScorer.Role.GUEST


class LiveLobbyFactory(DjangoModelFactory):
    """A shared-scoring lobby (KAN-151), open for ``LOBBY_TTL``. Pass
    ``club=`` explicitly in tenancy tests; the token is generated on save."""

    class Meta:
        model = LiveLobby

    host = factory.SubFactory(PlayerFactory, with_user=True)
    best_of = 5


class GameFactory(DjangoModelFactory):
    class Meta:
        model = Game

    match = factory.SubFactory(MatchFactory)
    game_number = factory.Sequence(lambda n: n + 1)
    team1_score = 11
    team2_score = 5


class ScheduledMatchFactory(DjangoModelFactory):
    """Factory for ScheduledMatch. Sets side-1 and side-2 participants.

    Usage:
        # Singles (one player per side):
        sm = ScheduledMatchFactory(player1=p1, player2=p2)

        # Explicit sides:
        sm = ScheduledMatchFactory(team1_players=[p1], team2_players=[p2])
    """
    class Meta:
        model = ScheduledMatch

    scheduled_date = factory.LazyFunction(lambda: date.today() + timedelta(days=7))
    scheduled_time = factory.LazyFunction(lambda: time(14, 0))

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        # Extract special kwargs
        player1 = kwargs.pop('player1', None)
        player2 = kwargs.pop('player2', None)
        team1_players = kwargs.pop('team1_players', None)
        team2_players = kwargs.pop('team2_players', None)

        side1 = team1_players or [player1 or PlayerFactory(with_user=True)]
        side2 = team2_players or [player2 or PlayerFactory(with_user=True)]

        scheduled = super()._create(model_class, *args, **kwargs)
        set_scheduled_match_sides(scheduled, side1, side2)
        scheduled.save()
        return scheduled


class ChampionshipFactory(DjangoModelFactory):
    """Factory for Championship.

    Usage:
        # Basic singles championship
        champ = ChampionshipFactory()

        # With entries (each entry is a list of players)
        champ = ChampionshipFactory(with_entries=[[p1], [p2], [p3]])

        # Private championship
        champ = ChampionshipFactory(is_public=False)
    """
    class Meta:
        model = Championship

    name = factory.Sequence(lambda n: f"Championship {n}")
    championship_type = Championship.ChampionshipType.SINGLES
    is_public = True
    max_participants = 8
    start_date = factory.LazyFunction(lambda: date.today() + timedelta(days=14))
    registration_deadline = factory.LazyFunction(lambda: date.today() + timedelta(days=7))
    status = Championship.Status.REGISTRATION

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        participants = kwargs.pop('with_participants', None)
        entries = kwargs.pop('with_entries', None)
        created_by = kwargs.pop('created_by', None)

        if created_by:
            kwargs['created_by'] = created_by

        championship = super()._create(model_class, *args, **kwargs)

        # with_participants is an alias for with_entries kept for older call
        # sites; both take lists of player lists.
        if participants:
            entries = entries or list(participants)

        for players in entries or []:
            entry = ChampionshipEntry.objects.create(championship=championship)
            ChampionshipEntryMember.objects.bulk_create([
                ChampionshipEntryMember(
                    entry=entry, player=p, championship=championship
                )
                for p in players
            ])

        return championship


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def create_match(side1_players, side2_players, **kwargs):
    """Create a Match with the given sides. For raw-ORM style tests."""
    match = Match.objects.create(**kwargs)
    set_match_sides(match, side1_players, side2_players)
    match.save()
    return match


def live_match(player1=None, player2=None, *, best_of=5, started=False,
               initial_server="team1", shared=False, verified=True, **match_kwargs):
    """A live singles match created the way production creates one.

    Goes through ``services.create_live_match``, so it carries its host
    ``LiveScorer`` row (player1, side 1). ``shared=True`` adds player2 as a
    guest scorer on side 2 and takes ``can_score_both`` off the host, the
    shape the join flow (KAN-152) produces. ``started=True`` picks
    ``initial_server``. Both players are email-verified unless
    ``verified=False``.
    """
    player1 = player1 or PlayerFactory(with_user=True)
    player2 = player2 or PlayerFactory(with_user=True)
    if verified:
        for p in (player1, player2):
            if p.user_id:
                p.user.profile.email_verified = True
                p.user.profile.save()
    match = create_live_match(
        Match(best_of=best_of, **match_kwargs),
        scorekeeper=player1,
        side1_players=[player1],
        side2_players=[player2],
        can_score_both=not shared,
    )
    if shared:
        LiveScorerFactory(match=match, player=player2, side=Side.TWO)
    if started:
        state = live_scoring.set_initial_server(match.live_state, initial_server)
        Match.all_objects.filter(pk=match.pk).update(live_state=state)
    match.refresh_from_db()
    return match


def get_match_players(match):
    """Get (player1, player2) tuple for singles matches.

    Returns the first player from each side.
    """
    return match.side1_players.first(), match.side2_players.first()


def confirm_match(match, players=None):
    """Create MatchConfirmation records for specified (or all) players.

    Args:
        match: Match instance to confirm
        players: Optional list of players to confirm. If None, confirms all
                 players from both teams.

    Returns:
        List of created MatchConfirmation records
    """
    if players is None:
        players = list(match.all_players)

    confirmations = []
    for player in players:
        confirmation, created = MatchConfirmation.objects.get_or_create(
            match=match,
            player=player
        )
        if created:
            confirmations.append(confirmation)

    return confirmations


def confirm_match_silent(match, players=None):
    """Create MatchConfirmation records WITHOUT triggering signals.

    Use this when you want to set up test data without triggering rating updates.
    Uses bulk_create which bypasses Django signals.

    Args:
        match: Match instance to confirm
        players: Optional list of players to confirm. If None, confirms all
                 players from both teams.

    Returns:
        List of created MatchConfirmation records
    """
    if players is None:
        players = list(match.all_players)

    confirmations = [
        MatchConfirmation(match=match, player=player)
        for player in players
    ]
    return MatchConfirmation.objects.bulk_create(confirmations, ignore_conflicts=True)


def confirm_side(match, side):
    """Confirm all players on one side of a match.

    Args:
        match: Match instance
        side: 1 or 2 (or Side.ONE / Side.TWO)

    Returns:
        List of created MatchConfirmation records
    """
    return confirm_match(match, players=list(match.players_on(side)))


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _clear_cache():
    """Clear Django cache before each test to prevent cross-test contamination."""
    django_cache.clear()
    yield
    django_cache.clear()


@pytest.fixture(autouse=True)
def _clear_flag_memo():
    """Drop any leftover per-request feature-flag memo.

    `flags.request_scope()` clears itself, but a test that calls `is_enabled()`
    outside a request (most of them do) never opens a scope, and one that
    manipulates the thread-local by hand can leave one behind. Same shape as
    the `_thread_locals.user` cleanup `test_managers.py` already needs.
    """
    from ttstats.middleware import _thread_locals

    for attr in ("flag_memo",):
        if hasattr(_thread_locals, attr):
            delattr(_thread_locals, attr)
    yield
    for attr in ("flag_memo",):
        if hasattr(_thread_locals, attr):
            delattr(_thread_locals, attr)


@pytest.fixture
def user(db):
    return UserFactory()


@pytest.fixture
def staff_user(db):
    return UserFactory(is_staff=True)


@pytest.fixture
def superuser(db):
    return UserFactory(is_staff=True, is_superuser=True)


@pytest.fixture
def verified_user(db):
    u = UserFactory()
    u.profile.email_verified = True
    u.profile.save()
    return u


@pytest.fixture
def player(db):
    return PlayerFactory()


@pytest.fixture
def player_with_user(db):
    return PlayerFactory(with_user=True)


@pytest.fixture
def location(db):
    return LocationFactory()


@pytest.fixture
def match(db):
    return MatchFactory()


@pytest.fixture
def complete_match(db):
    """A match with 3 games where team1 wins (best of 5)."""
    m = MatchFactory()
    GameFactory(match=m, game_number=1, team1_score=11, team2_score=5)
    GameFactory(match=m, game_number=2, team1_score=11, team2_score=9)
    GameFactory(match=m, game_number=3, team1_score=11, team2_score=7)
    m.refresh_from_db()
    return m


@pytest.fixture
def auth_client(db):
    """Return a function that creates a logged-in test client for a given user."""
    def _make(user):
        c = Client()
        c.force_login(user)
        return c
    return _make


@pytest.fixture
def seeded_achievements(db):
    """Every achievement. Migration 0021 seeds them, but a transactional test
    earlier on the same worker flushes them; ask for them by name."""
    for definition in ACHIEVEMENT_DEFINITIONS:
        Achievement.objects.get_or_create(slug=definition["slug"], defaults=definition)
