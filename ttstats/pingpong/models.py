# Create your models here.
import uuid
from datetime import timedelta

from django.contrib.auth.models import User
from django.db import models
from django.core.exceptions import ValidationError
from django.db.models import Count, Exists, F, OuterRef, Q
from django.utils import timezone

from . import match_state, player_hues, seasons
from .managers import ChampionshipManager, ClubDataManager, GameManager, LiveLobbyManager, LiveMatchManager, MatchManager, PlayerManager, ScheduledMatchManager, SeasonStandingManager

# Email verification token expires after 24 hours
VERIFICATION_TOKEN_EXPIRY = timedelta(hours=24)


class ClubStampedMixin:
    """Stamp the viewer's active club onto a row that does not have one.

    **The epic scoped every read and originally wired no writes.** With `clubs`
    on, a row created through the UI got `club=NULL`, and the scoped managers
    filter on `club=<active club>` -- which NULL never matches. The thing you
    just created was invisible the instant you created it: exactly the "data
    appearing to vanish" failure tenancy exists to prevent, arriving through
    the one door nobody was watching.

    Done at the model layer rather than in each view on purpose. There are five
    scoped models reachable from a dozen creation paths (views, the admin,
    `register_entry`, `generate_schedule`, future code), and the failure mode of
    the per-view approach is a path somebody forgot -- which is silent, and
    which is how this was missed in the first place.

    Three rules, and all three matter:

    * **An explicit club always wins.** Stamping fills a blank; it never
      overrules a caller who said what they meant. The backfill and any future
      data fix depend on that.
    * **No viewer means no stamping.** A management command, a migration, the
      backfill itself -- same contract the managers keep, and without it this
      would fight `backfill_clubs` for control of the column.
    * **Flag off means no stamping**, so the pre-cutover path stays exactly as
      it was.

    A *null* club on an existing row is filled in on save, which is the repair
    case: `backfill_clubs` would do the same thing later, and leaving it null
    keeps the row invisible in the meantime.
    """

    def save(self, *args, **kwargs):
        if self.club_id is None:
            from pingpong import flags
            from ttstats.middleware import get_current_club, get_current_user

            user = get_current_user()
            if user is not None and flags.is_enabled("clubs", user):
                club = get_current_club()
                if club is not None:
                    self.club_id = club.pk
                    update_fields = kwargs.get("update_fields")
                    if update_fields is not None:
                        kwargs["update_fields"] = set(update_fields) | {"club"}
        return super().save(*args, **kwargs)


class ClubManager(models.Manager):
    """Clubs are not row-level filtered.

    A club row is a name and a slug; the *data* inside it is what tenancy
    protects, and that is enforced by the managers in managers.py. Filtering
    the club table itself would only break the switcher, which has to be able
    to list the clubs a user belongs to.
    """

    def for_user(self, user):
        """The clubs `user` is actually a member of. Empty for anonymous/None.

        This is the tenancy boundary for club *selection*: nothing may resolve
        an active club that does not come out of this queryset.
        """
        if not user or not getattr(user, "is_authenticated", False):
            return self.none()
        return self.filter(memberships__user=user).order_by("name")


class Club(models.Model):
    """A group of people who play together.

    The unit of tenancy. Before this existed the only boundary in the app was
    "matches I participated in", `Player` was one global pool, and the Everyone
    screen was a directory of every account in the database -- workable for
    exactly one friend group and a privacy problem for two.
    """

    name = models.CharField(max_length=100)
    slug = models.SlugField(
        max_length=100,
        unique=True,
        help_text="URL-safe identifier. Derived from the name if left blank.",
    )
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        "Player",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="clubs_created",
    )

    objects = ClubManager()

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self._unique_slug_for(self.name)
        super().save(*args, **kwargs)

    @staticmethod
    def _unique_slug_for(name):
        """A slug from `name`, suffixed until it is free.

        Two clubs called "Sunday Bashers" is an entirely reasonable thing for
        two unrelated groups to do, and the second one must not fail to save.
        """
        from django.utils.text import slugify

        base = slugify(name) or "club"
        slug, suffix = base, 2
        while Club.objects.filter(slug=slug).exists():
            slug = f"{base}-{suffix}"
            suffix += 1
        return slug

    # -- permissions ---------------------------------------------------------
    #
    # On the model rather than scattered across views, following
    # `Player.user_can_edit` and `PlayerManager.editable_by`. Every role check
    # in the app goes through these methods -- the ticket's "one shared helper,
    # not an inline is_staff comparison copied per view".

    def membership_for(self, user):
        """This user's membership, or None. The basis of every check below."""
        if not user or not getattr(user, "is_authenticated", False):
            return None
        return self.memberships.filter(user=user).first()

    def role_for(self, user):
        membership = self.membership_for(user)
        return membership.role if membership else None

    def user_is_member(self, user):
        return self.membership_for(user) is not None

    def user_can_administer(self, user):
        """May this user invite, remove, edit settings, change roles?

        **Django staff get no special standing here.** `is_staff` is global and
        a club is not; a staff account that is not in this club has no business
        administering it. This is the S1.4 decision applied consistently -- see
        CLAUDE.md. A staff member who needs to run a club joins it.
        """
        membership = self.membership_for(user)
        return bool(membership and membership.is_admin)

    def user_is_owner(self, user):
        membership = self.membership_for(user)
        return bool(membership and membership.is_owner)

    @property
    def owner_count(self):
        return self.memberships.filter(role=ClubRole.OWNER).count()

    def __str__(self):
        return self.name


class ClubRole(models.TextChoices):
    """What a member may do inside their club.

    Before this, `user.is_staff` was the only privilege distinction in the app
    -- and staff is global, so it cannot express "runs our club". Every club
    needs its own administrator who is not a Django superuser.

    The ordering matters: `ClubRole.rank()` compares them, so an admin cannot
    act on an owner.
    """

    OWNER = "owner", "Owner"
    ADMIN = "admin", "Admin"
    MEMBER = "member", "Member"

    @staticmethod
    def rank(role):
        """Higher outranks lower. Unknown/None is below everything."""
        return {ClubRole.OWNER: 3, ClubRole.ADMIN: 2, ClubRole.MEMBER: 1}.get(role, 0)


class ClubMembership(models.Model):
    """A user's membership of a club, and the role they hold in it.

    Keyed on `User` rather than `Player` because membership is about who may
    *log in and see* the club, and the app supports Players with no linked
    User (guests entered by someone else). Those players belong to a club via
    `Player.club`; they do not have a membership because they cannot sign in.

    **A role is per membership, never per user.** Someone can run one club and
    be an ordinary member of another, and conflating the two is how a person
    ends up administering a club they merely play in.
    """

    club = models.ForeignKey(
        Club,
        on_delete=models.PROTECT,
        related_name="memberships",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="club_memberships",
    )
    role = models.CharField(
        max_length=16,
        choices=ClubRole.choices,
        default=ClubRole.MEMBER,
        db_index=True,
    )
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["club__name", "user__username"]
        constraints = [
            models.UniqueConstraint(
                fields=["club", "user"], name="unique_club_membership"
            )
        ]

    @property
    def is_admin(self):
        """Owner or admin. The single question most callers actually have."""
        return self.role in (ClubRole.OWNER, ClubRole.ADMIN)

    @property
    def is_owner(self):
        return self.role == ClubRole.OWNER

    def outranks(self, other):
        return ClubRole.rank(self.role) > ClubRole.rank(other.role)

    def __str__(self):
        return f"{self.user.username} in {self.club.name} ({self.get_role_display()})"


class Location(ClubStampedMixin, models.Model):
    """Location where matches are played"""

    name = models.CharField(max_length=100)
    address = models.TextField(blank=True)
    # A table belongs to a place a club plays. Nullable until S1.2 backfills.
    club = models.ForeignKey(
        "Club",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_index=True,
        related_name="locations",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Player(ClubStampedMixin, models.Model):
    """General player model"""

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="Link to Django user if they have an account",
    )
    name = models.CharField(max_length=100)
    nickname = models.CharField(max_length=50, blank=True)
    playing_style = models.CharField(
        max_length=50,
        choices=[
            ("normal", "Normal"),
            ("hard_rubber", "Hard rubber"),
            ("unknown", "Unknown"),
        ],
        default="normal",
    )
    notes = models.TextField(blank=True, help_text="Strengths, weaknesses, etc.")
    created_at = models.DateTimeField(auto_now_add=True)

    # The primary scoping column. Nullable until S1.2 backfills; PROTECT
    # because a club holding players must not be deletable out from under them.
    club = models.ForeignKey(
        "Club",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_index=True,
        related_name="players",
    )

    objects = PlayerManager()

    def user_can_edit(self, user):
        """Check if given user can edit this player"""
        if not user or not user.is_authenticated:
            return False
        if user.is_staff or user.is_superuser:
            return True
        if self.user and self.user == user:
            return True
        return False

    @property
    def win_rate(self):
        matches = self.matches_won.count()
        total = self.matches_played.count()
        return round(matches / total * 100, 1) if total else 0

    # --- Identity hue -------------------------------------------------------
    # Every player owns one colour, permanently, and the UI leans on it to say
    # *who* before it says *what*. Derived from the pk rather than stored, so
    # there is no field to migrate and no way for two players to collide.
    # See player_hues.py for the palette and the reasoning.

    @property
    def hue_class(self):
        return player_hues.hue_class(self.pk)

    @property
    def hue_hex(self):
        return player_hues.hue_hex(self.pk)

    @property
    def hue_ink(self):
        return player_hues.hue_ink(self.pk)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.nickname if self.nickname else self.name


def format_side_label(players):
    """Human-readable name for a side: "Ada", "Ada and Bob", "Ada and Bob (+1)"."""
    players = list(players)
    if not players:
        return ""
    if len(players) == 1:
        return str(players[0])
    if len(players) == 2:
        return f"{players[0]} and {players[1]}"
    return f"{players[0]} and {players[1]} (+{len(players) - 2})"


class SideLabelMixin:
    """Side labels for anything exposing players_on(side)."""

    def side_label(self, side):
        return format_side_label(self.players_on(side)) or f"Side {int(side)}"

    @property
    def side1_label(self):
        return self.side_label(Side.ONE)

    @property
    def side2_label(self):
        return self.side_label(Side.TWO)


class Side(models.IntegerChoices):
    """Which half of a match a player or result belongs to.

    Replaces pointing at a Team object: a side is a position within one match,
    not an entity, so an integer says what an FK could only imply.
    """

    ONE = 1, "Side 1"
    TWO = 2, "Side 2"

    # live_scoring.py is deliberately Django-free, so it names sides "team1"
    # and "team2" as plain strings. The translation between that vocabulary
    # and this one lives here, once: writing `Side.ONE if side == "team1"`
    # inline is how the two halves of the app drift apart, and a side that is
    # silently wrong produces statistics nobody can spot by inspection.
    @classmethod
    def from_live(cls, name):
        """`"team1"`/`"team2"` (live_scoring's vocabulary) -> Side. None passes through."""
        if name is None:
            return None
        if name == "team1":
            return cls.ONE
        if name == "team2":
            return cls.TWO
        raise ValueError(f"Unknown live side: {name!r}")

    @classmethod
    def to_live(cls, side):
        """Side -> `"team1"`/`"team2"`. None passes through."""
        if side is None:
            return None
        return "team1" if int(side) == int(cls.ONE) else "team2"


class Match(ClubStampedMixin, SideLabelMixin, models.Model):
    """Individual match between two players"""

    is_double = models.BooleanField(default=False)

    championship = models.ForeignKey(
        'Championship',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='matches',
        help_text="Championship this match belongs to (if any)"
    )
    date_played = models.DateTimeField(default=timezone.now)
    location = models.ForeignKey(
        Location, on_delete=models.SET_NULL, null=True, blank=True
    )

    match_type = models.CharField(
        max_length=20,
        choices=[
            ("casual", "Casual"),
            ("practice", "Practice"),
            ("tournament", "Tournament"),
        ],
        default="casual",
    )

    # Best of format (best of 3, 5, 7, etc.)
    best_of = models.IntegerField(default=5, help_text="Best of how many games?")

    winner_side = models.PositiveSmallIntegerField(
        choices=Side.choices, null=True, blank=True, db_index=True
    )

    # Championship entry per side, so standings never have to reverse-map a
    # match to an entry by intersecting player sets.
    side1_entry = models.ForeignKey(
        'ChampionshipEntry', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='%(class)s_as_side1',
    )
    side2_entry = models.ForeignKey(
        'ChampionshipEntry', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='%(class)s_as_side2',
    )

    confirmations = models.ManyToManyField(Player, through='MatchConfirmation', related_name="player_matchconfirmations")

    # Denormalized cache fields for performance
    is_confirmed = models.BooleanField(default=False, db_index=True)
    team1_score_cache = models.IntegerField(default=0)
    team2_score_cache = models.IntegerField(default=0)

    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Live scoreboard mode (in-match scoring)
    is_live = models.BooleanField(default=False, db_index=True)
    live_state = models.JSONField(null=True, blank=True)
    scorekeeper = models.ForeignKey(
        Player,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="live_matches",
        help_text="Player driving the live scoreboard for this match",
    )
    # Highest client op ``seq`` the live endpoints have applied (KAN-77). Ops
    # at or below it are duplicate deliveries and are acknowledged, never
    # re-applied. Deliberately a column of its own rather than a key in
    # ``live_state``: that is nulled at match end, and the most dangerous
    # duplicate is a retried match point arriving after it. Written with a
    # queryset ``.update()`` in the op's own transaction, like ``live_state``.
    live_applied_seq = models.PositiveIntegerField(null=True, blank=True)
    # Match-wide revision of the live state (KAN-149): +1 for every op that
    # changed it, from any scorer's stream. Duplicates, gaps and rule
    # rejections leave it alone. Pollers compare it to decide whether to
    # re-fetch. Written with the state, in the same queryset ``.update()``.
    #
    # On a NON-live match it is the revision of the recorded games: +1 per list
    # the between-games recorder applies (``services.replace_games``). The live
    # endpoints refuse non-live matches, so the two uses never meet. The old
    # game form and the admin do not bump it, which is why the recorder's
    # endpoint compares the games as well.
    live_rev = models.PositiveIntegerField(default=0)

    # Set the first time the "match confirmed, here is your Elo" push goes
    # out. Three separate signal paths can reach that point for the same
    # match, and two of them can run concurrently when both players confirm
    # at once, so exactly-once needs a persisted flag rather than an in-memory
    # one. Written with a conditional queryset .update(), which makes it an
    # atomic compare-and-set -- see notifications.notify_match_confirmed.
    result_notified_at = models.DateTimeField(null=True, blank=True, editable=False)

    # Denormalized rather than derived through MatchParticipant, so scoping is
    # an indexed column filter and not a join on every query -- the same reason
    # ChampionshipEntryMember carries its own championship FK.
    #
    # A match whose participants span two clubs is representable on purpose:
    # the UI forbids it, but a future data fix needs somewhere to put the
    # intermediate state.
    club = models.ForeignKey(
        "Club",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_index=True,
        related_name="matches",
    )

    # The match this one was started from with "Rematch" (KAN-127). Query the
    # reverse side as ``Match.all_objects.filter(rematch_of=...)``: the
    # ``rematches`` accessor uses the default manager, which hides live matches.
    rematch_of = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rematches",
    )

    all_objects = models.Manager()
    objects = MatchManager()
    live_objects = LiveMatchManager()

    def user_can_edit(self, user):
        """Check if user can edit this match"""
        if not user or not user.is_authenticated:
            return False
        if user.is_staff or user.is_superuser:
            return True
        try:
            return self.participants.filter(player__user_id=user.pk).exists()
        except AttributeError:
            return False

    def user_can_view(self, user):
        """Check if user can view this match"""
        # Same as edit for now (could be different)
        return self.user_can_edit(user)

    class Meta:
        default_manager_name = 'objects'
        ordering = ["-date_played"]
        verbose_name_plural = "matches"

    def __str__(self):
        return f"{self.side1_label} vs {self.side2_label} - {self.date_played.date()}"

    @property
    def side1_score(self):
        """Games won by side 1. Reads the cache recompute() maintains."""
        return self.team1_score_cache

    @property
    def side2_score(self):
        return self.team2_score_cache

    # Legacy names, kept because templates and emails read them.
    team1_score = side1_score
    team2_score = side2_score

    @property
    def winner_label(self):
        return self.side_label(self.winner_side) if self.winner_side else ""

    @property
    def is_shared(self):
        """True when more than one non-revoked ``LiveScorer`` writes to it.

        Reads the prefetch cache when the live views loaded the scorers
        (``live_ops.load_scorers``), so it costs nothing there.
        """
        return sum(1 for s in self.live_scorers.all() if s.revoked_at is None) > 1

    @property
    def is_rematchable(self):
        """Whether the same players can go again (KAN-127).

        About the match only; the caller checks that the user played in it.
        A championship match belongs to a schedule. A deleted player leaves a
        side short, and a match with an empty side can never be completed.
        """
        if self.winner_side is None or self.championship_id is not None:
            return False
        per_side = 2 if self.is_double else 1
        return all(len(side) == per_side for side in self.sides())

    def can_rematch(self, player):
        """Whether to offer ``player`` the rematch buttons."""
        return self.is_rematchable and player in self.all_players

    def players_on(self, side):
        """Players on one side of the match, read from MatchParticipant.

        Returns a queryset; callers that only need to iterate should prefer
        `sides()`, which answers both sides from one query.
        """
        return Player.objects.filter(
            match_participations__match_id=self.pk,
            match_participations__side=side,
        )

    def sides(self):
        """(side 1 players, side 2 players) as lists, from one query, memoized.

        `players_on()` is a queryset, so every call is another round trip --
        and the completion pipeline asked for a side seven times per save
        (several times in the rating pipeline,
        twice in cache invalidation, and again for the labels). This answers
        all of them once.

        Reads the prefetch cache when `participants` is already loaded, so a
        list view that prefetched participants pays nothing at all here.

        Memoized like `_confirmation_state`, and dropped by the same
        `refresh_from_db`. Participants do not change during a save; anything
        that does change them goes through `services.set_match_sides`, which
        operates on a freshly loaded match.
        """
        memo = getattr(self, "_sides_memo", None)
        if memo is not None:
            return memo

        cache = getattr(self, "_prefetched_objects_cache", None)
        if cache is not None and "participants" in cache:
            participants = cache["participants"]
        else:
            # Everything the completion pipeline reads off a player, joined in
            # one go: `club` for the cache key namespace, `user__profile` for
            # the verified/notify checks. All 1:1 or many-to-one against at
            # most four participant rows, so the join stays cheap.
            participants = MatchParticipant.objects.filter(
                match_id=self.pk
            ).select_related(
                "player", "player__club", "player__user", "player__user__profile"
            )

        side1, side2 = [], []
        for participant in participants:
            (side1 if participant.side == Side.ONE else side2).append(
                participant.player
            )

        memo = (side1, side2)
        self._sides_memo = memo
        return memo

    @property
    def all_players(self):
        """Everyone in the match, both sides.

        A list, off the same memoized read as `sides()`. Every caller iterates
        it -- none uses a queryset method -- and as a queryset it was another
        round trip each time the completion pipeline asked, which it does
        three times per save.
        """
        side1, side2 = self.sides()
        return side1 + side2

    @property
    def side1_players(self):
        return self.players_on(Side.ONE)

    @property
    def side2_players(self):
        return self.players_on(Side.TWO)

    def _confirmation_state(self):
        """(side1 verified ids, side2 verified ids, confirmed ids), in one query.

        These three sets used to be three separate queries, and the properties
        below asked for them constantly -- `match_confirmed` alone cost three,
        and the completion pipeline reads it about eight times per save. One
        query over the participant rows answers all three, because a
        confirmation is only ever meaningful for somebody who played.

        **Memoized on the instance**, so repeated reads within one save are
        free. The memo is dropped by `refresh_from_db()` and by
        `invalidate_confirmation_state()`, which is what the confirmation
        signal calls after writing a new row -- anything that changes who has
        confirmed must clear it, or the pipeline decides against a stale
        picture of who still owes an answer.
        """
        memo = getattr(self, "_confirmation_state_memo", None)
        if memo is not None:
            return memo

        rows = MatchParticipant.objects.filter(match_id=self.pk).annotate(
            has_confirmed=Exists(
                MatchConfirmation.objects.filter(
                    match_id=self.pk, player_id=OuterRef("player_id")
                )
            )
        ).values_list(
            "player_id",
            "side",
            # LEFT JOINs: a player with no user, or no profile, yields None,
            # which is falsy -- exactly the old `filter(email_verified=True)`
            # semantics, where such a player simply never appeared.
            "player__user__profile__email_verified",
            "has_confirmed",
        )

        side1, side2, confirmed = set(), set(), set()
        for player_id, side, verified, has_confirmed in rows:
            if verified:
                (side1 if side == Side.ONE else side2).add(player_id)
            if has_confirmed:
                confirmed.add(player_id)

        memo = (side1, side2, confirmed)
        self._confirmation_state_memo = memo
        return memo

    def invalidate_confirmation_state(self):
        """Drop the memo. Call after writing MatchConfirmation rows."""
        self._confirmation_state_memo = None

    def invalidate_participant_cache(self):
        """Drop everything derived from the participant rows.

        `sides()` and `_confirmation_state()` both read those rows and both
        memoize. Anything that rewrites them -- `services.set_match_sides` is
        the only path that does -- must clear both, or the instance keeps
        answering with the line-up it had before the edit.
        """
        self._sides_memo = None
        self._confirmation_state_memo = None
        cache = getattr(self, "_prefetched_objects_cache", None)
        if cache is not None:
            cache.pop("participants", None)

    def _verified_player_ids(self, side):
        """Ids of players on ``side`` whose email is verified."""
        side1, side2, _ = self._confirmation_state()
        return side1 if side == Side.ONE else side2

    def _confirmed_player_ids(self):
        _, _, confirmed = self._confirmation_state()
        return confirmed

    @property
    def team1_confirmed(self):
        """All verified Team 1 members have confirmed"""
        side1, _, confirmed = self._confirmation_state()
        return match_state.side_confirmed(side1, confirmed)

    @property
    def team2_confirmed(self):
        """All verified Team 2 members have confirmed"""
        _, side2, confirmed = self._confirmation_state()
        return match_state.side_confirmed(side2, confirmed)

    @property
    def match_confirmed(self):
        """Every verified player on both teams has confirmed."""
        side1, side2, confirmed = self._confirmation_state()
        return match_state.confirmation_complete(side1, side2, confirmed)

    def should_auto_confirm(self):
        return match_state.should_auto_confirm(
            has_winner=bool(self.winner_side),
            already_confirmed=self.match_confirmed,
            side1_has_verified=bool(self._verified_player_ids(Side.ONE)),
            side2_has_verified=bool(self._verified_player_ids(Side.TWO)),
        )

    def get_unverified_players(self):
        unverified = []

        all_players = self.all_players

        for player in all_players:
            if not player.user or not player.user.profile.email_verified:
                unverified.append(player)

        return unverified

    def _game_wins(self):
        """Games won per side. Uses Game.all_objects so the GameManager's
        user/is_live filters don't hide our own children.

        One aggregate rather than two COUNTs: this runs inside `save()`, so it
        is on the hot path of every game added to every match.
        """
        totals = Game.all_objects.filter(match_id=self.pk).aggregate(
            side1=Count("pk", filter=Q(winner_side=Side.ONE)),
            side2=Count("pk", filter=Q(winner_side=Side.TWO)),
        )
        return totals["side1"] or 0, totals["side2"] or 0

    def recompute(self, save=True):
        """Single source of truth for winner, score caches and is_confirmed.

        With ``save=True`` the new values are written with a queryset update so
        no pre/post_save signal fires -- callers are usually inside one. With
        ``save=False`` the instance is only mutated, for use from ``save()``.

        Live matches skip winner detection: the scoreboard endpoint flips
        is_live=False at match-end, then the normal pipeline picks the winner up.
        """
        if not self.pk:
            return

        if not self.is_live:
            side1_wins, side2_wins = self._game_wins()
            self.team1_score_cache = side1_wins
            self.team2_score_cache = side2_wins

            decided = match_state.winner_side(side1_wins, side2_wins, self.best_of)
            if decided is not None:
                self.winner_side = decided
            # An undecided result deliberately leaves an existing winner in
            # place rather than clearing it, matching long-standing behaviour.

        self.is_confirmed = self.match_confirmed

        if save:
            Match.all_objects.filter(pk=self.pk).update(
                team1_score_cache=self.team1_score_cache,
                team2_score_cache=self.team2_score_cache,
                winner_side=self.winner_side,
                is_confirmed=self.is_confirmed,
            )

    @classmethod
    def from_db(cls, db, field_names, values):
        """Remember the persisted winner so `pre_save` needn't re-read it.

        `track_match_winner_change` used to answer "was the winner already
        set?" with a fresh `Match.objects.get()` on every single save. That was
        a wasted query, and worse, it went through the *scoped* manager -- so a
        match the current viewer could not see raised DoesNotExist and silently
        skipped the entire completion pipeline. Tracking the loaded value costs
        nothing and cannot be filtered out from under us.
        """
        instance = super().from_db(db, field_names, values)
        # Guard against .only()/.defer(): touching a deferred field here would
        # trigger the very query this exists to avoid.
        if "winner_side" in field_names:
            instance._loaded_winner_side = instance.winner_side
        return instance

    def refresh_from_db(self, *args, **kwargs):
        # Both caches describe rows that have just been re-read. Keeping either
        # across a refresh is how the pipeline ends up deciding against a stale
        # picture of who has confirmed.
        self._confirmation_state_memo = None
        self._sides_memo = None
        super().refresh_from_db(*args, **kwargs)
        self._loaded_winner_side = self.winner_side

    def save(self, *args, **kwargs):
        if self.pk and not self.is_live:
            self.recompute(save=False)
        super().save(*args, **kwargs)
        # A second save() of the same instance must see the winner as already
        # persisted, matching what the old re-read from the database reported.
        self._loaded_winner_side = self.winner_side


class MatchConfirmation(models.Model):
    match = models.ForeignKey(Match, on_delete=models.CASCADE)
    player = models.ForeignKey(Player, on_delete=models.CASCADE)
    confirmed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('match', 'player')  # Players need to confirm only once


class MatchParticipant(models.Model):
    """A player's place in a match. Replaces the Team indirection."""

    match = models.ForeignKey(
        Match, on_delete=models.CASCADE, related_name="participants"
    )
    player = models.ForeignKey(
        Player, on_delete=models.CASCADE, related_name="match_participations"
    )
    side = models.PositiveSmallIntegerField(choices=Side.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["match", "player"], name="uniq_match_player"
            )
        ]
        indexes = [
            models.Index(fields=["match", "side"]),
            models.Index(fields=["player", "match"]),
        ]

    def __str__(self):
        return f"{self.player} on side {self.side} of match {self.match_id}"


class Game(models.Model):
    """Individual game within a match"""

    match = models.ForeignKey(Match, on_delete=models.CASCADE, related_name="games")
    game_number = models.IntegerField(help_text="1st game, 2nd game, etc.")
    team1_score = models.IntegerField(default=0)
    team2_score = models.IntegerField(default=0)

    winner_side = models.PositiveSmallIntegerField(
        choices=Side.choices, null=True, blank=True
    )

    duration_minutes = models.IntegerField(null=True, blank=True)

    all_objects = models.Manager()
    objects = GameManager()

    class Meta:
        default_manager_name = 'objects'
        ordering = ["game_number"]
        unique_together = ["match", "game_number"]

    def __str__(self):
        return f"Game {self.game_number}: {self.team1_score}-{self.team2_score}"

    @property
    def winner_label(self):
        """Name of the side that won this game, resolved via the parent match."""
        if not self.winner_side:
            return ""
        return self.match.side_label(self.winner_side)

    def set_winner_from_scores(self):
        """The side with more points won. ``save()`` calls it; bulk writes,
        which skip ``save()``, must (``services.replace_games``)."""
        if self.team1_score > self.team2_score:
            self.winner_side = Side.ONE
        elif self.team2_score > self.team1_score:
            self.winner_side = Side.TWO

    def save(self, *args, **kwargs):
        # Auto-determine which side won this game
        self.set_winner_from_scores()

        super().save(*args, **kwargs)

        # Update match winner
        self.match.save()


class PointEvent(models.Model):
    """One point of one live-scored match, as the server decided it.

    ``Match.live_state["events"]`` looks like a history but is not one: it is
    capped at ``live_scoring.MAX_EVENTS``, it exists only to power Undo, and
    it is set to NULL the moment the match completes. Nothing about a match
    that happened before this table existed can ever be recovered, which is
    why this ships recording silently ahead of anything that reads it.

    **The persisted log is the source of truth, never `live_state`.** Rows are
    written one per point at the moment the point is applied -- not
    reconstructed at match end, which the cap makes impossible.

    ``sequence`` is 1-based, contiguous and gapless across the whole match
    (not per game), which is what makes "no gaps and no duplicates" usable as
    an integrity check. Undo *deletes* the trailing row rather than appending
    a compensating one, so the property is preserved by construction -- see
    ``live_ops._undo``.

    **Club scoping reaches through the match rather than duplicating the
    column.** ``Match`` already denormalizes ``club`` because it is filtered
    directly on every page; a point row is only ever read for a match already
    resolved through the club-scoped manager, so a second copy here would buy
    no index and add a column that can disagree with its parent.
    """

    match = models.ForeignKey(
        Match, on_delete=models.CASCADE, related_name="point_events"
    )
    game_number = models.IntegerField(help_text="Which game of the match this point belongs to")

    scoring_side = models.PositiveSmallIntegerField(choices=Side.choices)

    # Derived from live_scoring.current_server() BEFORE the point is applied.
    # Taken afterwards it names whoever serves *next*, which is the single
    # easiest bug to ship here and is undetectable in the data.
    #
    # Nullable only for the degenerate case of a point applied with no
    # initial_server recorded; apply_point() refuses to run in that state, so
    # in practice it is always set.
    serving_side = models.PositiveSmallIntegerField(
        choices=Side.choices, null=True, blank=True
    )

    # The score of the game this point belongs to, *after* this point. At a
    # game-ending point that is the game's final score -- live_state has
    # already reset the in-progress counters to 0-0 by then, so these are
    # taken from the completed-game payload instead.
    team1_score = models.PositiveSmallIntegerField()
    team2_score = models.PositiveSmallIntegerField()

    sequence = models.PositiveIntegerField(
        help_text="1-based position of this point within the match"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # When the scorekeeper's device says the point was played (KAN-89): the
    # op's ``client_ts``, clamped to [match day - 1 day, now], null when
    # absent or unparseable. A point synced after a dead spell reaches the
    # server minutes late, so ``created_at`` (server time) stops meaning "when
    # it happened"; momentum and duration features should prefer this when set.
    client_recorded_at = models.DateTimeField(null=True, blank=True)
    # Who tapped the point (KAN-150): the scorer whose stream applied it, on
    # every match including single-scorer ones. Null on rows from before the
    # field existed (never backfilled) and if the player is deleted.
    recorded_by = models.ForeignKey(
        "Player",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_points",
    )

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["match", "sequence"], name="uniq_point_match_sequence"
            )
        ]
        indexes = [
            models.Index(fields=["match", "sequence"]),
            models.Index(fields=["match", "game_number"]),
        ]

    def __str__(self):
        return (
            f"Match {self.match_id} #{self.sequence}: game {self.game_number} "
            f"point to side {self.scoring_side} ({self.team1_score}-{self.team2_score})"
        )

    @property
    def served_and_won(self):
        """True when the scoring side was also the serving side."""
        if self.serving_side is None:
            return None
        return self.scoring_side == self.serving_side


class LiveScorer(models.Model):
    """One phone's op stream on a live match (KAN-149).

    Every scorer numbers its own ops from 1 (``applied_seq`` is the highest
    applied), so two phones scoring one match never look like gaps to each
    other. The match row lock still serializes the streams.

    A match with no rows at all is the legacy shape: its stream is
    ``Match.live_applied_seq`` and its only scorer is ``Match.scorekeeper``.

    **Not club-stamped.** It is only ever reached through a match that came
    through the club-scoped manager, so it is transitively safe (like
    ``PointEvent``).
    """

    class Role(models.TextChoices):
        HOST = "host", "Host"
        GUEST = "guest", "Guest"

    match = models.ForeignKey(
        Match, on_delete=models.CASCADE, related_name="live_scorers"
    )
    player = models.ForeignKey(
        Player, on_delete=models.PROTECT, related_name="live_scorer_rows"
    )
    side = models.PositiveSmallIntegerField(choices=Side.choices)
    role = models.CharField(max_length=8, choices=Role.choices)
    applied_seq = models.PositiveIntegerField(default=0)
    # True for a solo scorer, who scores both sides. The join flow (KAN-152)
    # creates both rows with False; S13.6's takeover sets it on the survivor.
    can_score_both = models.BooleanField(default=False)
    revoked_at = models.DateTimeField(null=True, blank=True)
    joined_at = models.DateTimeField(default=timezone.now)
    # Presence. Written at most every live_ops.SEEN_EVERY, so polling does not
    # turn into a write per poll.
    last_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["joined_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["match", "player"], name="uniq_live_scorer_match_player"
            )
        ]

    def __str__(self):
        return f"{self.role} {self.player_id} on side {self.side} of match {self.match_id}"


# How long a shared-scoring lobby's join link works (KAN-151). Long enough to
# find the opponent and get them signed up; short enough that a link left in
# a chat is dead by the next session at the table.
LOBBY_TTL = timedelta(minutes=30)


class LiveLobby(ClubStampedMixin, models.Model):
    """A live match waiting for its opponent (KAN-151 / KAN-152).

    The host starts it without picking anyone and shows a QR code of the join
    link; whoever opens ``/pingpong/live/join/<token>/`` and is in the club
    becomes side 2, and ``services.start_shared_match`` creates the match.

    **The token is a bearer credential**, like ``ClubInvite.token``: shown
    only on the host's lobby page, never logged, scrubbed from Sentry
    (``TOKEN_PATH_PREFIXES``). Expiry is lazy: an open lobby past
    ``expires_at`` *reads* as expired (``current_status``); no job flips it.
    At most one open lobby per host, enforced by the database too.
    """

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        JOINED = "joined", "Joined"
        CANCELLED = "cancelled", "Cancelled"
        EXPIRED = "expired", "Expired"

    host = models.ForeignKey(
        Player, on_delete=models.PROTECT, related_name="live_lobbies"
    )
    club = models.ForeignKey(
        "Club",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_index=True,
        related_name="live_lobbies",
    )
    best_of = models.IntegerField(default=5)
    location = models.ForeignKey(
        Location, on_delete=models.SET_NULL, null=True, blank=True
    )
    token = models.CharField(max_length=64, unique=True, db_index=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.OPEN
    )
    match = models.OneToOneField(
        Match,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lobby",
    )
    # KAN-157: listed on Today for the rest of the club, who can join by pk
    # without the token. The host opts out on the match form; off means only
    # a token holder can join.
    open_to_club = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()

    all_objects = models.Manager()
    objects = LiveLobbyManager()

    class Meta:
        default_manager_name = "objects"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["host"],
                condition=Q(status="open"),
                name="uniq_open_lobby_per_host",
            )
        ]

    def save(self, *args, **kwargs):
        if not self.token:
            self.token = uuid.uuid4().hex
        if self.expires_at is None:
            self.expires_at = (self.created_at or timezone.now()) + LOBBY_TTL
        super().save(*args, **kwargs)

    @property
    def is_expired(self):
        return timezone.now() >= self.expires_at

    @property
    def current_status(self):
        """The status as of now: an open lobby past its expiry reads as expired."""
        if self.status == self.Status.OPEN and self.is_expired:
            return self.Status.EXPIRED
        return self.status

    @property
    def is_open(self):
        return self.current_status == self.Status.OPEN

    @property
    def ended_reason(self):
        """Why the link no longer works, in words the holder can act on."""
        status = self.current_status
        if status == self.Status.EXPIRED:
            return "This link has expired. Ask for a new code."
        if status == self.Status.CANCELLED:
            return "This match was cancelled. Ask for a new code."
        if status == self.Status.JOINED:
            return "Someone else has already joined this match."
        return ""

    def __str__(self):
        return f"Lobby {self.pk} by player {self.host_id} ({self.current_status})"


class MatchPointSummary(models.Model):
    """One match's point-level record, rolled up per player (KAN-30 / S2.4).

    A career serve win rate means scanning every point a player has ever
    played -- 60-100 rows per match, tens of thousands within a season, and the
    slowest query in the app. This is the same denormalization the ``Match``
    row already uses for ``is_confirmed`` and the score caches: a derived
    value, maintained on a known write path, so no screen ever runs the naive
    query.

    **The raw log stays the source of truth.** These rows are a cache. They are
    rebuildable at any time from ``PointEvent`` by ``rebuild_point_rollups``,
    and ``point_rollups.check_match`` compares the two.

    **Keyed per player, not per side.** A side needs a join through
    ``MatchParticipant`` to answer "this player's career", which is the query
    that matters; a player id is an indexed column filter. Same reasoning as
    ``ChampionshipEntryMember`` carrying its own championship FK. In doubles
    both partners get the side's figures, which is the honest best available:
    the scoreboard records which *side* served, and recording the individual
    would need UI that does not exist.

    Every count is stored alongside its denominator, because
    ``point_stats.combine_side_stats`` folds by summing numerators and
    denominators. Storing a rate instead would make a career figure an average
    of averages -- a three-point match weighted like a five-game one.
    """

    match = models.ForeignKey(
        Match, on_delete=models.CASCADE, related_name="point_summaries"
    )
    player = models.ForeignKey(
        Player, on_delete=models.CASCADE, related_name="point_summaries"
    )
    side = models.PositiveSmallIntegerField(choices=Side.choices)

    serve_won = models.PositiveIntegerField(default=0)
    serve_total = models.PositiveIntegerField(default=0)
    receive_won = models.PositiveIntegerField(default=0)
    receive_total = models.PositiveIntegerField(default=0)
    points_won = models.PositiveIntegerField(default=0)
    points_total = models.PositiveIntegerField(default=0)
    games_won = models.PositiveIntegerField(default=0)
    games_total = models.PositiveIntegerField(default=0)
    deuce_won = models.PositiveIntegerField(default=0)
    deuce_total = models.PositiveIntegerField(default=0)

    # Records of a single best. These are maxima, never sums -- adding two
    # players' longest runs would invent a run nobody played.
    comebacks = models.PositiveIntegerField(default=0)
    largest_deficit_overcome = models.PositiveIntegerField(default=0)
    longest_run = models.PositiveIntegerField(default=0)

    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["match", "player"], name="uniq_point_summary_match_player"
            )
        ]
        indexes = [
            models.Index(fields=["player"]),
            models.Index(fields=["match"]),
        ]

    def __str__(self):
        return f"Point summary for {self.player} in match {self.match_id}"


class UserProfile(models.Model):
    """Extended user profile for additional information"""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    email_verified = models.BooleanField(default=False)
    email_verification_token = models.CharField(max_length=64, blank=True)
    email_verification_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def create_verification_token(self):
        self.email_verification_token = uuid.uuid4().hex
        self.email_verification_sent_at = timezone.now()
        return self.email_verification_token

    def verify_email(self, token):
        """Verify email with token. Returns True if successful, False if invalid/expired."""
        if self.email_verification_token != token:
            return False

        # Check if token has expired (24 hours)
        if self.email_verification_sent_at:
            if timezone.now() - self.email_verification_sent_at > VERIFICATION_TOKEN_EXPIRY:
                return False

        self.email_verified = True
        self.email_verification_token = ""
        self.save()
        return True

    def is_token_expired(self):
        """Check if the verification token has expired."""
        if not self.email_verification_sent_at:
            return True
        return timezone.now() - self.email_verification_sent_at > VERIFICATION_TOKEN_EXPIRY

    def __str__(self):
        return f"Profile of {self.user.username}"


class ScheduledMatch(ClubStampedMixin, SideLabelMixin, models.Model):
    """A match scheduled for the future"""

    championship = models.ForeignKey(
        'Championship',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='scheduled_matches',
        help_text="Championship this match belongs to (if any)"
    )
    scheduled_date = models.DateField(help_text="Date of the scheduled match")
    scheduled_time = models.TimeField(help_text="Time of the scheduled match")
    location = models.ForeignKey(
        Location, on_delete=models.SET_NULL, null=True, blank=True
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        Player,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="scheduled_matches_created",
    )

    # Round number for championship scheduling
    round_number = models.IntegerField(
        null=True,
        blank=True,
        help_text="Round/matchday number within a championship"
    )

    # Track if emails were sent
    # Championship entry per side, so standings never have to reverse-map a
    # match to an entry by intersecting player sets.
    side1_entry = models.ForeignKey(
        'ChampionshipEntry', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='%(class)s_as_side1',
    )
    side2_entry = models.ForeignKey(
        'ChampionshipEntry', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='%(class)s_as_side2',
    )

    notification_sent = models.BooleanField(default=False)

    # Link to actual match if scheduled match was converted
    match = models.OneToOneField(
        "Match",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="scheduled_from",
        help_text="Linked match if this scheduled match was converted to a played match"
    )

    # Denormalized for the same reason as Match.club.
    club = models.ForeignKey(
        "Club",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_index=True,
        related_name="scheduled_matches",
    )

    all_objects = models.Manager()
    objects = ScheduledMatchManager()

    class Meta:
        default_manager_name = 'objects'
        ordering = ["scheduled_date", "scheduled_time"]
        verbose_name = "Scheduled Match"
        verbose_name_plural = "Scheduled Matches"

    def __str__(self):
        return f"{self.side1_label} vs {self.side2_label} - {self.scheduled_date} at {self.scheduled_time}"

    @property
    def scheduled_datetime(self):
        """Combine date and time into a datetime object"""
        from datetime import datetime
        return datetime.combine(self.scheduled_date, self.scheduled_time)

    def user_can_view(self, user):
        """Check if user can view this scheduled match"""
        if not user or not user.is_authenticated:
            return False
        if user.is_staff or user.is_superuser:
            return True
        try:
            user_player = user.player
            return self.participants.filter(player=user_player).exists()
        except (AttributeError, Player.DoesNotExist):
            return False

    def user_can_edit(self, user):
        """Check if user can edit this scheduled match"""
        return self.user_can_view(user)

    def players_on(self, side):
        """Players on one side, read from ScheduledMatchParticipant."""
        return Player.objects.filter(
            scheduled_match_participations__scheduled_match_id=self.pk,
            scheduled_match_participations__side=side,
        )

    @property
    def side1_players(self):
        return self.players_on(Side.ONE)

    @property
    def side2_players(self):
        return self.players_on(Side.TWO)

    @property
    def is_converted(self):
        """Check if this scheduled match has been converted to a played match"""
        return self.match is not None

    @property
    def is_fully_confirmed(self):
        """Check if linked match exists and is fully confirmed"""
        return bool(self.match and self.match.match_confirmed)


class ScheduledMatchParticipant(models.Model):
    """A player's place in a scheduled match. Mirrors MatchParticipant."""

    scheduled_match = models.ForeignKey(
        ScheduledMatch, on_delete=models.CASCADE, related_name="participants"
    )
    player = models.ForeignKey(
        Player, on_delete=models.CASCADE, related_name="scheduled_match_participations"
    )
    side = models.PositiveSmallIntegerField(choices=Side.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scheduled_match", "player"],
                name="uniq_scheduled_match_player",
            )
        ]
        indexes = [models.Index(fields=["scheduled_match", "side"])]

    def __str__(self):
        return (
            f"{self.player} on side {self.side} "
            f"of scheduled match {self.scheduled_match_id}"
        )


class EloHistory(models.Model):
    """Track Elo rating changes for each player in each match"""

    match = models.ForeignKey(
        Match,
        on_delete=models.CASCADE,
        related_name='elo_history'
    )
    player = models.ForeignKey(
        Player,
        on_delete=models.CASCADE,
        related_name='elo_history'
    )
    old_rating = models.IntegerField(help_text="Elo before match")
    new_rating = models.IntegerField(help_text="Elo after match")
    rating_change = models.IntegerField(help_text="Elo change (can be negative)")
    k_factor = models.FloatField(help_text="K-factor used in calculation")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "Elo History"
        verbose_name_plural = "Elo Histories"
        # Prevent duplicate entries
        unique_together = ('match', 'player')

    def __str__(self):
        sign = '+' if self.rating_change >= 0 else ''
        return f"{self.player} {sign}{self.rating_change} ({self.match})"


class Achievement(models.Model):
    """Definition of an achievement/badge that players can earn."""

    class Tier(models.TextChoices):
        NONE = 'none', 'None'
        BRONZE = 'bronze', 'Bronze'
        SILVER = 'silver', 'Silver'
        GOLD = 'gold', 'Gold'

    slug = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=255)
    tier = models.CharField(max_length=10, choices=Tier.choices, default=Tier.NONE)
    group = models.SlugField(max_length=60)
    icon = models.CharField(max_length=60, default='award')
    threshold = models.IntegerField(default=1)
    sort_order = models.IntegerField(default=0)

    class Meta:
        ordering = ['group', 'sort_order']

    def __str__(self):
        if self.tier != self.Tier.NONE:
            return f"{self.name} ({self.get_tier_display()})"
        return self.name


class PlayerAchievement(models.Model):
    """Records when a player earned an achievement."""

    player = models.ForeignKey(Player, on_delete=models.CASCADE, related_name='player_achievements')
    achievement = models.ForeignKey(Achievement, on_delete=models.CASCADE, related_name='player_achievements')
    match = models.ForeignKey(
        'Match', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='achievements_awarded',
    )
    awarded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('player', 'achievement')
        ordering = ['-awarded_at']

    def __str__(self):
        return f"{self.player} - {self.achievement}"


def awaiting_confirmation():
    """`not match.match_confirmed` as SQL, to annotate a Match queryset with.

    Somebody verified who played has not confirmed. The property asks one query
    per match, which a championship page paid once per result.
    """
    return Exists(
        MatchParticipant.objects.filter(
            match_id=OuterRef("pk"), player__user__profile__email_verified=True
        ).exclude(
            Exists(
                MatchConfirmation.objects.filter(
                    match_id=OuterRef("match_id"), player_id=OuterRef("player_id")
                )
            )
        )
    )


class Championship(ClubStampedMixin, models.Model):
    """Championship model"""

    class Status(models.TextChoices):
        REGISTRATION = 'registration', 'Registration Open'
        SCHEDULED = 'scheduled', 'Scheduled'
        IN_PROGRESS = 'in_progress', 'In Progress'
        COMPLETED = 'completed', 'Completed'
        CANCELLED = 'cancelled', 'Cancelled'

    class ChampionshipType(models.TextChoices):
        SINGLES = 'singles', 'Singles (1v1)'
        DOUBLES = 'doubles', 'Doubles (2v2)'

    name = models.CharField(max_length=200, help_text="Championship name")
    description = models.TextField(blank=True, help_text="Championship description and rules")

    # Championship settings
    championship_type = models.CharField(
        max_length=20,
        choices=ChampionshipType.choices,
        default=ChampionshipType.SINGLES,
        help_text="Singles or Doubles championship"
    )
    is_public = models.BooleanField(
        default=True,
        help_text="Public championship allow anyone to register. Private championships have fixed participants."
    )
    max_participants = models.IntegerField(
        default=8,
        help_text="Maximum number of participants (players or teams)"
    )

    # Dates
    start_date = models.DateField(help_text="Championship start date")
    end_date = models.DateField(null=True, blank=True, help_text="Expected or actual end date")
    registration_deadline = models.DateField(
        null=True,
        blank=True,
        help_text="Last day to register (only for public championships)"
    )

    # Status
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.REGISTRATION
    )


    # Matches
    # Note: matches are linked via ForeignKey in Match model

    # Creator and timestamps
    created_by = models.ForeignKey(
        Player,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='championships_created'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Location (optional)
    location = models.ForeignKey(
        Location,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Default location for championship matches"
    )

    # `is_public` means open to anyone *in this club* once scoping lands --
    # cross-club anything is explicitly out of scope for the epic.
    club = models.ForeignKey(
        "Club",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        db_index=True,
        related_name="championships",
    )

    all_objects = models.Manager()
    objects = ChampionshipManager()

    class Meta:
        default_manager_name = 'objects'
        ordering = ['-start_date', '-created_at']

    def __str__(self):
        return f"{self.name} ({self.get_status_display()})"

    @property
    def is_registration_open(self):
        """Check if registration is still open"""
        if not self.is_public:
            return False
        if self.status != self.Status.REGISTRATION:
            return False
        if self.registration_deadline:
            from django.utils import timezone
            return timezone.now().date() <= self.registration_deadline
        return True

    @property
    def current_participants_count(self):
        """Get current number of participants"""
        return self.entries.count()

    @property
    def is_full(self):
        """Check if championship is at capacity"""
        return self.current_participants_count >= self.max_participants

    @property
    def required_entry_size(self):
        return 1 if self.championship_type == self.ChampionshipType.SINGLES else 2

    def can_register(self, players):
        """Whether ``players`` may enter as one competitor."""
        players = list(players)
        if not self.is_registration_open:
            return False
        if self.is_full:
            return False
        if len(players) != self.required_entry_size:
            return False
        if len({p.pk for p in players}) != len(players):
            return False
        # One entry per player per championship (also a DB constraint).
        if self.entry_members.filter(player__in=players).exists():
            return False
        return True

    def register_entry(self, players, display_name=""):
        """Create an entry for ``players``. Returns the entry, or None."""
        players = list(players)
        if not self.can_register(players):
            return None
        entry = ChampionshipEntry.objects.create(
            championship=self, display_name=display_name
        )
        ChampionshipEntryMember.objects.bulk_create(
            [
                ChampionshipEntryMember(entry=entry, player=p, championship=self)
                for p in players
            ]
        )
        return entry

    def generate_schedule(self):
        """Generate the round-robin schedule (home and away legs).

        The pairing itself lives in championship_scheduling as a pure
        function; this method only turns pairings into rows.
        """
        from datetime import timedelta, time

        from .championship_scheduling import round_robin_double_rounds

        entries = list(self.entries.prefetch_related("members__player"))
        if len(entries) < 2:
            return False

        ScheduledMatch.all_objects.filter(championship=self).delete()

        all_rounds = round_robin_double_rounds(entries)
        match_time = time(hour=18, minute=0)

        to_create = []
        for round_num, pairings in all_rounds:
            round_date = self.start_date + timedelta(weeks=round_num - 1)
            for entry1, entry2 in pairings:
                to_create.append(ScheduledMatch(
                    championship=self,
                    side1_entry=entry1,
                    side2_entry=entry2,
                    scheduled_date=round_date,
                    scheduled_time=match_time,
                    location=self.location,
                    created_by=self.created_by,
                    round_number=round_num,
                ))
        created = ScheduledMatch.all_objects.bulk_create(to_create)

        # bulk_create does not fire post_save, so the participant rows the
        # save hook would have written have to be built explicitly.
        participant_rows = [
            ScheduledMatchParticipant(
                scheduled_match=scheduled, player_id=member.player_id, side=side
            )
            for scheduled in created
            for side, entry in (
                (Side.ONE, scheduled.side1_entry),
                (Side.TWO, scheduled.side2_entry),
            )
            for member in entry.members.all()
        ]
        ScheduledMatchParticipant.objects.bulk_create(
            participant_rows, ignore_conflicts=True
        )

        if all_rounds:
            last_round_num = all_rounds[-1][0]
            self.end_date = self.start_date + timedelta(weeks=last_round_num - 1)
            self.save(update_fields=['end_date'])

        return True

    def get_standings(self, entries=None, matches=None):
        """Calculate championship standings.

        Ranked by points (3 per win), then game difference, then games won,
        then fewest games lost. Only matches every verified player confirmed
        count.

        A caller that has them already passes the ``entries`` and the
        ``matches``, annotated with ``waiting=awaiting_confirmation()``.
        """
        if entries is None:
            entries = self.entries.prefetch_related('members__player')
        if matches is None:
            matches = Match.all_objects.filter(championship=self).annotate(
                waiting=awaiting_confirmation()
            )
        confirmed = [m for m in matches if not m.waiting]

        standings = []
        for entry in entries:
            played = wins = losses = games_won = games_lost = 0

            for match in confirmed:
                if match.side1_entry_id == entry.pk:
                    my_side, mine, theirs = (
                        Side.ONE, match.team1_score_cache, match.team2_score_cache
                    )
                elif match.side2_entry_id == entry.pk:
                    my_side, mine, theirs = (
                        Side.TWO, match.team2_score_cache, match.team1_score_cache
                    )
                else:
                    continue

                played += 1
                games_won += mine
                games_lost += theirs
                if match.winner_side == my_side:
                    wins += 1
                else:
                    losses += 1

            standings.append({
                'entry': entry,
                'team': entry,  # legacy key, still used by templates
                'played': played,
                'wins': wins,
                'losses': losses,
                'games_won': games_won,
                'games_lost': games_lost,
                'game_difference': games_won - games_lost,
                'points': wins * 3,
            })

        standings.sort(
            key=lambda x: (x['points'], x['game_difference'], x['games_won'], -x['games_lost']),
            reverse=True
        )

        return standings

    def check_completion(self):
        """Check if all championship matches are completed and confirmed.
        If so, auto-transition to 'completed' status.
        """
        if self.status != self.Status.IN_PROGRESS:
            return False

        total_scheduled = ScheduledMatch.all_objects.filter(championship=self).count()
        if total_scheduled == 0:
            return False

        # Check all scheduled matches are converted
        converted = ScheduledMatch.all_objects.filter(
            championship=self, match__isnull=False
        ).count()
        if converted < total_scheduled:
            return False

        # Check all linked matches are won and confirmed
        championship_matches = Match.all_objects.filter(
            championship=self
        ).prefetch_related(
            'confirmations',
            'participants__player__user__profile',
        )
        for match in championship_matches:
            # No verified player means "confirmed" even before it is played.
            if match.winner_side is None or not match.match_confirmed:
                return False

        self.status = self.Status.COMPLETED
        self.save(update_fields=['status'])
        return True

    def user_can_view(self, user):
        """Check if user can view this championship"""
        if not user or not user.is_authenticated:
            return False
        if self.is_public:
            return True
        if user.is_staff or user.is_superuser:
            return True
        # Check if user is a participant
        try:
            player = user.player
            return self.entry_members.filter(player=player).exists()
        except (AttributeError, Player.DoesNotExist):
            return False

    def user_can_edit(self, user):
        """Check if user can edit this championship.

        The creator keeps their existing power. A **club admin** gains it too:
        running the club is exactly the authority to run its competitions, and
        without this a championship whose creator leaves becomes uneditable by
        anyone but a Django superuser.

        Staff keep the bypass they have always had here. That is a *global*
        privilege on a per-object check, which is the pre-tenancy shape; the
        club filter has already decided which championships this user can see
        at all, so staff cannot reach another club's through it.
        """
        if not user or not user.is_authenticated:
            return False
        if user.is_staff or user.is_superuser:
            return True
        try:
            player = user.player
        except (AttributeError, Player.DoesNotExist):
            return False
        if self.created_by == player:
            return True
        return bool(self.club and self.club.user_can_administer(user))


class ChampionshipEntry(models.Model):
    """One competitor in a championship: a player, or a pair for doubles.

    Replaces registering a Team. An entry belongs to exactly one championship,
    so the same people entering two championships are two entries -- which is
    what lets the database enforce one entry per player per championship.
    """

    championship = models.ForeignKey(
        Championship, on_delete=models.CASCADE, related_name="entries"
    )
    display_name = models.CharField(
        max_length=100, blank=True, help_text="Optional team name for this entry"
    )
    seed = models.PositiveSmallIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["seed", "created_at"]
        verbose_name_plural = "championship entries"

    @property
    def players(self):
        return Player.objects.filter(championship_entries__entry=self)

    def __str__(self):
        return self.display_name or format_side_label(self.players) or "Entry"


class ChampionshipEntryMember(models.Model):
    """A player belonging to a championship entry.

    ``championship`` is denormalized from ``entry`` so the database can enforce
    that a player appears in at most one entry per championship -- impossible
    with the old M2M(Team), where a player could register two singleton teams.
    """

    entry = models.ForeignKey(
        ChampionshipEntry, on_delete=models.CASCADE, related_name="members"
    )
    player = models.ForeignKey(
        Player, on_delete=models.CASCADE, related_name="championship_entries"
    )
    championship = models.ForeignKey(
        Championship, on_delete=models.CASCADE, related_name="entry_members"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["entry", "player"], name="uniq_entry_player"
            ),
            models.UniqueConstraint(
                fields=["championship", "player"], name="uniq_championship_player"
            ),
        ]

    def __str__(self):
        return f"{self.player} in {self.entry}"


class NotificationKind(models.TextChoices):
    """The push notifications a user can be sent, and can switch off.

    The value is stored on NotificationPreference as the suffix of a boolean
    field (`push_<value>`), so adding a kind means adding the matching field
    and a migration. `NotificationPreference.wants()` does the lookup, so no
    caller needs to know that.
    """

    MATCH_CONFIRMATION = 'match_confirmation', 'A match is waiting for your confirmation'
    MATCH_RESULT = 'match_result', 'A match you played was confirmed'
    SCHEDULED_MATCH = 'scheduled_match', 'A match was scheduled for you'
    LEADERBOARD_OVERTAKE = 'leaderboard_overtake', 'Someone passed you on the leaderboard'
    SEASON_ENDED = 'season_ended', 'A season ended (your final rank)'


class NotificationPreference(models.Model):
    """Per-user opt-outs, one boolean per NotificationKind.

    Rows are created by the same post_save signal that creates UserProfile,
    but `for_user()` also creates on demand so a user who predates this
    feature never hits a missing-row crash.
    """

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name='notification_preference'
    )
    push_match_confirmation = models.BooleanField(default=True)
    push_match_result = models.BooleanField(default=True)
    push_scheduled_match = models.BooleanField(default=True)
    # Off by default: it is the one notification that fires without the user
    # having done anything, so opting in should be a deliberate act.
    push_leaderboard_overtake = models.BooleanField(default=False)
    # On by default: at most once per season, rate limited to one a day, and
    # muting it still leaves the email, so push is the quieter channel.
    push_season_ended = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @classmethod
    def for_user(cls, user):
        prefs, _ = cls.objects.get_or_create(user=user)
        return prefs

    def wants(self, kind):
        """True if the user still wants pushes of this kind.

        An unknown kind returns True rather than False: a new notification
        type shipped without its preference field should be noisy and get
        noticed, not silently deliver to nobody.
        """
        return getattr(self, f'push_{kind}', True)

    def __str__(self):
        return f"Notification preferences for {self.user.username}"


class PushSubscription(models.Model):
    """One browser's Web Push endpoint for one user.

    A user has as many rows as they have installed browsers/devices. The
    endpoint URL is the identity: it is what the push service gave the
    browser, and re-subscribing on the same device returns the same one, so
    it is unique and upserted on rather than duplicated.
    """

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='push_subscriptions'
    )
    # Push endpoints are long and have no meaningful bound, hence TextField.
    endpoint = models.TextField(unique=True)
    # The two keys from the browser's PushSubscription, base64url, unpadded.
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=255)
    user_agent = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    # Reset to 0 on every success. Only a 404/410 from the push service
    # deletes a row; this counter is for diagnosing the flaky ones.
    failure_count = models.IntegerField(default=0)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user'])]

    @property
    def device_name(self):
        """The user agent as a person would say it: "iPhone, Safari".

        First match wins, because user agents name each other: Edge and Opera
        say Chrome, Chrome says Safari, Android says Linux.
        """
        def first(names):
            return next((name for sign, name in names if sign in self.user_agent), None)

        device = first([
            ('iPhone', 'iPhone'), ('iPad', 'iPad'), ('Android', 'Android'),
            ('Macintosh', 'Mac'), ('Windows', 'Windows'), ('CrOS', 'Chromebook'),
            ('Linux', 'Linux'),
        ])
        browser = first([
            ('Edg', 'Edge'), ('OPR/', 'Opera'), ('SamsungBrowser', 'Samsung Internet'),
            ('Firefox', 'Firefox'), ('FxiOS', 'Firefox'), ('CriOS', 'Chrome'),
            ('Chrome', 'Chrome'), ('Safari', 'Safari'),
        ])
        return ', '.join(filter(None, [device, browser])) or 'Unknown device'

    @property
    def subscription_info(self):
        """The dict shape pywebpush expects, rebuilt from the stored columns."""
        return {
            'endpoint': self.endpoint,
            'keys': {'p256dh': self.p256dh, 'auth': self.auth},
        }

    def __str__(self):
        return f"Push subscription for {self.user.username} ({self.endpoint[:40]}...)"


class JobRun(models.Model):
    """One invocation of a scheduled job (KAN-37 / T3.6), written by `jobs.run_job`.

    The run log answers "did the nightly job run, when, and what did it do?"
    without shell access to the host. Operational, not club data: it has no
    club and no row-level manager, and it is only shown in the admin.
    Dry runs write no row.
    """

    class Status(models.TextChoices):
        RUNNING = 'running', 'Running'
        SUCCESS = 'success', 'Succeeded'
        FAILED = 'failed', 'Failed'
        # Lock held by another run, or the cache was unreachable (fail closed).
        SKIPPED = 'skipped', 'Skipped'
        # Found still RUNNING by the next holder of the lock: the process died.
        INTERRUPTED = 'interrupted', 'Interrupted'

    name = models.CharField(max_length=100)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    # Not auto_now_add, so retention tests (and the admin) can set it.
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    summary = models.TextField(blank=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ['-started_at']
        indexes = [models.Index(fields=['name', '-started_at'])]

    def __str__(self):
        return f"{self.name} {self.status} at {self.started_at:%Y-%m-%d %H:%M}"


class FeatureFlagOverride(models.Model):
    """Per-user override of a flag declared in ``settings.FEATURE_FLAGS``.

    Wins in both directions, which is what makes it both the staff-only
    rollout mechanism and the per-user kill switch. It cannot invent a flag:
    ``flags.is_enabled`` rejects an undeclared name before ever looking here,
    so a stale row for a retired flag is inert rather than dangerous.
    """

    name = models.CharField(
        max_length=64,
        db_index=True,
        help_text="Flag name, as declared in settings.FEATURE_FLAGS",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="feature_flag_overrides",
    )
    enabled = models.BooleanField(default=True)
    note = models.CharField(
        max_length=200,
        blank=True,
        help_text="Why this override exists (e.g. 'tenancy rollout, staff phase')",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "user_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["name", "user"], name="unique_flag_override_per_user"
            )
        ]

    def __str__(self):
        state = "on" if self.enabled else "off"
        return f"{self.name}={state} for {self.user.username}"


CLUB_INVITE_DEFAULT_VALIDITY = timedelta(days=14)


class ClubInvite(models.Model):
    """A shareable link that lets someone join a club.

    This is what makes onboarding a second group self-serve, which is the point
    of the whole tenancy epic: no admin creating accounts by hand, no shell.

    Token generation follows the `UserProfile.email_verification_token`
    precedent already working in production -- `uuid.uuid4().hex`, 32 hex
    characters of CSPRNG output. Expiry is a stored timestamp rather than an
    interval computed at read time, because an invite's lifetime is a property
    of the invite, not of whenever someone happens to open it.

    A link forwarded to the wrong person is the expected failure, not an exotic
    one, which is why expiry, revocation and a use cap are all in scope rather
    than optional.
    """

    club = models.ForeignKey(
        Club, on_delete=models.CASCADE, related_name="invites"
    )
    token = models.CharField(max_length=64, unique=True, db_index=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="club_invites_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    max_uses = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Leave blank for unlimited uses until expiry.",
    )
    uses = models.PositiveIntegerField(default=0)
    note = models.CharField(
        max_length=120,
        blank=True,
        help_text="Who this was sent to, for your own records.",
    )

    class Meta:
        ordering = ["-created_at"]

    @classmethod
    def issue(cls, club, created_by, validity=None, max_uses=None, note=""):
        return cls.objects.create(
            club=club,
            created_by=created_by,
            token=uuid.uuid4().hex,
            expires_at=timezone.now() + (validity or CLUB_INVITE_DEFAULT_VALIDITY),
            max_uses=max_uses,
            note=note,
        )

    # -- state ---------------------------------------------------------------

    @property
    def is_revoked(self):
        return self.revoked_at is not None

    @property
    def is_expired(self):
        return timezone.now() >= self.expires_at

    @property
    def is_used_up(self):
        return self.max_uses is not None and self.uses >= self.max_uses

    @property
    def is_valid(self):
        return not (self.is_revoked or self.is_expired or self.is_used_up)

    @property
    def invalid_reason(self):
        """Why this link no longer works, in words a recipient can act on.

        Deliberately specific. "This invite is no longer valid" tells someone
        holding a link nothing about whether to ask for a new one or check the
        date, and the distinction is not sensitive -- the token holder already
        has the token.
        """
        if self.is_revoked:
            return "This invite has been revoked by a club admin."
        if self.is_expired:
            return "This invite has expired. Ask a club admin for a new link."
        if self.is_used_up:
            return "This invite has already been used."
        return ""

    def revoke(self):
        if self.revoked_at is None:
            self.revoked_at = timezone.now()
            self.save(update_fields=["revoked_at"])

    def claim(self):
        """Consume one use, atomically. True if the claim succeeded.

        A conditional queryset `.update()`, which the database evaluates as a
        single compare-and-set -- the same shape `Match.result_notified_at`
        uses for exactly-once push. Two people opening the same single-use link
        at the same moment is a real race, and `if invite.is_used_up: ...` in
        Python loses it every time.

        An unlimited invite still counts uses; it just has no ceiling to test.
        """
        rows = ClubInvite.objects.filter(
            pk=self.pk,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).filter(
            models.Q(max_uses__isnull=True) | models.Q(uses__lt=models.F("max_uses"))
        ).update(uses=models.F("uses") + 1)

        if rows:
            self.refresh_from_db(fields=["uses"])
        return bool(rows)

    def __str__(self):
        return f"Invite to {self.club.name} ({'valid' if self.is_valid else 'invalid'})"


class Season(models.Model):
    """A club's rating period (KAN-9; docs/decisions/kan-9-seasons.md).

    Both dates are inclusive and are UTC dates: a match belongs to the season
    containing `date_played.date()`. Seasons in one club never overlap, and
    the **database** enforces it (an exclusion constraint on PostgreSQL,
    triggers on SQLite -- migration 0038), because "a match belongs to exactly
    one season" must not depend on every write path remembering to check.

    Once archived, the dates are frozen: matches have been ranked against
    them, and moving a boundary would silently move matches between seasons.
    """

    club = models.ForeignKey(
        "Club", on_delete=models.PROTECT, related_name="seasons"
    )
    name = models.CharField(max_length=100)
    starts_on = models.DateField()
    ends_on = models.DateField()
    archived_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    all_objects = models.Manager()
    objects = ClubDataManager()

    class Meta:
        default_manager_name = "objects"
        ordering = ["-starts_on"]
        constraints = [
            models.CheckConstraint(
                condition=Q(ends_on__gte=F("starts_on")),
                name="season_ends_on_or_after_starts_on",
            ),
        ]
        indexes = [models.Index(fields=["club", "starts_on"])]

    def __str__(self):
        return f"{self.name} ({self.starts_on} to {self.ends_on})"

    @classmethod
    def for_day(cls, club_id, day):
        """The club's season containing `day` (a date or a UTC datetime), or None.

        Reads `all_objects`: callers pass the club of a row they already hold
        (a match), so this is transitively club-scoped, and a write path must
        resolve the *match's* season whatever club the viewer has active.
        """
        if club_id is None:
            return None
        return seasons.resolve_season(day, cls.all_objects.filter(club_id=club_id))

    def clean(self):
        super().clean()
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on:
            raise ValidationError({"ends_on": "A season cannot end before it starts."})

        if self.pk:
            stored = Season.all_objects.filter(pk=self.pk).values(
                "club_id", "starts_on", "ends_on", "archived_at"
            ).first()
            if stored and stored["archived_at"] is not None and (
                stored["club_id"], stored["starts_on"], stored["ends_on"]
            ) != (self.club_id, self.starts_on, self.ends_on):
                raise ValidationError(
                    "An archived season's club and dates cannot be changed."
                )

        if self.club_id and self.starts_on and self.ends_on:
            clash = Season.all_objects.filter(
                club_id=self.club_id,
                starts_on__lte=self.ends_on,
                ends_on__gte=self.starts_on,
            ).exclude(pk=self.pk).first()
            if clash:
                raise ValidationError(f"Overlaps {clash}.")


class RatingFormat(models.TextChoices):
    SINGLES = "singles", "Singles"
    DOUBLES = "doubles", "Doubles"


class PlayerRating(models.Model):
    """A player's rating in one format, all-time or in one season (KAN-47).

    `season=NULL` is the **all-time** rating for the format. Written only by
    `rating_pipeline.apply_match_ratings` (and rebuilt by `recalculate_ratings`);
    displayed only through `ratings.py`.

    `glicko_rating`, `rd`, `volatility` and `last_rated_on` are the Glicko-2
    state (docs/decisions/kan-63-glicko2.md). NULL means "no Glicko state yet":
    the row is *unrated*, which is not the same as 1500-with-history. `matches`
    counts the rated matches in the scope. The peak is not stored; it is the
    max `RatingChange.glicko_new_rating` of the row.
    """

    player = models.ForeignKey(
        Player, on_delete=models.CASCADE, related_name="ratings"
    )
    club = models.ForeignKey(
        "Club", on_delete=models.PROTECT, null=True, blank=True,
        related_name="player_ratings",
    )
    season = models.ForeignKey(
        Season, on_delete=models.PROTECT, null=True, blank=True,
        related_name="player_ratings",
    )
    format = models.CharField(max_length=10, choices=RatingFormat.choices)
    matches = models.IntegerField(default=0)
    glicko_rating = models.FloatField(null=True, blank=True)
    rd = models.FloatField(null=True, blank=True)
    volatility = models.FloatField(null=True, blank=True)
    last_rated_on = models.DateField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    all_objects = models.Manager()
    objects = ClubDataManager()

    class Meta:
        default_manager_name = "objects"
        constraints = [
            # Two conditional constraints rather than nulls_distinct=False,
            # which SQLite (the test database) does not support.
            models.UniqueConstraint(
                fields=["player", "season", "format"],
                condition=Q(season__isnull=False),
                name="playerrating_one_per_season_format",
            ),
            models.UniqueConstraint(
                fields=["player", "format"],
                condition=Q(season__isnull=True),
                name="playerrating_one_all_time_per_format",
            ),
        ]
        indexes = [
            # The leaderboard read: one club, one season (or all-time), one
            # format, best first.
            models.Index(
                fields=["club", "season", "format", "-glicko_rating"],
                name="playerrating_leaderboard",
            ),
        ]

    def __str__(self):
        scope = self.season.name if self.season_id else "all-time"
        shown = round(self.glicko_rating) if self.glicko_rating is not None else "unrated"
        return f"{self.player} {self.format} {scope}: {shown}"


class RatingChange(models.Model):
    """The audit trail for `PlayerRating`, one row per player per scope per match.

    The `glicko_*` columns are the history; NULL when the projection was
    skipped. The `elo_*` columns are the frozen Elo mirror from before KAN-73:
    never written again and NULL on every newer row. `EloHistory` stays the
    immutable legacy trail (lifetime, combined). The unique `(match, rating)`
    is what makes a concurrent second confirmation roll back instead of
    applying a match twice, and its existence is the "already applied" guard.
    """

    match = models.ForeignKey(
        Match, on_delete=models.CASCADE, related_name="rating_changes"
    )
    player = models.ForeignKey(
        Player, on_delete=models.CASCADE, related_name="rating_changes"
    )
    rating = models.ForeignKey(
        PlayerRating, on_delete=models.CASCADE, related_name="changes"
    )
    # Frozen Elo history (pre-KAN-73); never written, NULL on newer rows.
    elo_old_rating = models.IntegerField(null=True, blank=True)
    elo_new_rating = models.IntegerField(null=True, blank=True)
    elo_change = models.IntegerField(null=True, blank=True)
    elo_k_factor = models.FloatField(null=True, blank=True)
    # Glicko-2 history (KAN-71); NULL when the projection was skipped.
    glicko_old_rating = models.FloatField(null=True, blank=True)
    glicko_new_rating = models.FloatField(null=True, blank=True)
    glicko_change = models.IntegerField(null=True, blank=True)
    glicko_rd_before = models.FloatField(null=True, blank=True)  # inflated to the match day
    glicko_rd_after = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["match", "rating"], name="ratingchange_once_per_match_rating"
            ),
        ]

    def __str__(self):
        change = f"{self.glicko_change:+d}" if self.glicko_change is not None else "unrated"
        return f"{self.player} {change} ({self.rating.format}, match {self.match_id})"


class SeasonStanding(models.Model):
    """One row of a season's frozen final table (KAN-51, S4.6).

    Written once, by `season_rollover`, when the season is archived, and
    **never recomputed or updated** afterwards (only `notified_at` is ever
    set). A late confirmation still moves `PlayerRating`, and `recalculate_ratings`
    may rebuild every rating, but the archive is the record as it stood at
    rollover.

    `player` is SET_NULL and `player_name` is the display name at freeze time,
    so deleting or renaming a player never changes or empties a past table.
    `notified_at` is the exactly-once claim for the "season ended" message: a
    conditional `.update()` across the player's rows in the season, the same
    shape as `Match.result_notified_at`.
    """

    season = models.ForeignKey(
        Season, on_delete=models.PROTECT, related_name="standings"
    )
    format = models.CharField(max_length=10, choices=RatingFormat.choices)
    player = models.ForeignKey(
        Player, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="season_standings",
    )
    player_name = models.CharField(max_length=100)
    rank = models.PositiveIntegerField()
    rating = models.IntegerField()
    matches = models.PositiveIntegerField()
    wins = models.PositiveIntegerField()
    losses = models.PositiveIntegerField()
    # Which system `rating` was frozen under (KAN-71); `rd` is set for Glicko.
    rating_system = models.CharField(max_length=10, default="glicko2")
    rd = models.FloatField(null=True, blank=True)
    notified_at = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    all_objects = models.Manager()
    objects = SeasonStandingManager()

    class Meta:
        default_manager_name = "objects"
        ordering = ["season", "format", "rank", "-wins", "player_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["season", "format", "player"],
                name="seasonstanding_one_per_season_format_player",
            ),
        ]
        indexes = [
            models.Index(fields=["season", "format", "rank"], name="seasonstanding_table"),
        ]

    def __str__(self):
        return f"{self.season.name} {self.format} #{self.rank}: {self.player_name}"
