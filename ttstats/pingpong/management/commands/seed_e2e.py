"""Seed a deterministic fixture for the Playwright end-to-end suite.

The e2e suite drives the real app in a real browser engine, so it needs a
known user and a known live match to point at. Refuses to run unless DEBUG is
on, because it creates an account with a published password.
"""
from datetime import date, datetime, time, timedelta, timezone as dt_timezone

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django_otp_webauthn.models import WebAuthnCredential

from pingpong import live_scoring as ls, point_rollups, services
from pingpong.models import (
    Championship, Club, ClubInvite, ClubMembership, ClubRole, FeatureFlagOverride, Game, LiveLobby,
    LiveScorer, Location, Match, MatchConfirmation, Player, PlayerAchievement, PlayerRating,
    PushSubscription, RatingChange, ScheduledMatch, Season, SeasonStanding, Side,
)

E2E_USERNAME = "e2e"
E2E_PASSWORD = "e2e-local-only"
E2E_OPPONENT = "e2e-opponent"
E2E_MOMENTUM_OPPONENT = "e2e-momentum"
# The seasons user (KAN-48/50): same password, a member with season results,
# for the season leaderboard and archive specs.
E2E_SEASONS_USERNAME = "e2e-seasons"
# The Glicko-2 user (KAN-71/72): Glicko state written by the real pipeline and
# a result awaiting their confirmation, for the rating-component specs.
E2E_GLICKO_USERNAME = "e2e-glicko"
# The network-chaos opponent (KAN-83): every offline spec creates and finishes
# its own live match against this player, so those results never touch
# E2E Opponent's, which the season and Glicko specs read.
E2E_CHAOS_OPPONENT = "e2e-chaos"
# Shared scoring (KAN-153): the guest scorer of a seeded two-phone match, so
# the scoreboard's "my side" layout can be opened without the join flow. Since
# KAN-155 it also logs in (same password, its own storageState) as the second
# phone of the two-context specs, and is a member of the e2e club so it may
# join the host's lobbies.
E2E_PARTNER = "e2e-partner"
# KAN-155: a lobby whose link has expired, at a fixed token, so the dead-link
# spec can open it without waiting out LOBBY_TTL. Hosted by E2E Opponent so
# E2E Player's own lobbies (one open per host) never touch it.
E2E_EXPIRED_LOBBY_TOKEN = "e2e0expired0lobby000000000000000"
# Offline reading (KAN-133): the snapshot specs log in and out and switch
# club, so they never use the shared `e2e` session. Readers A and B have the
# offline_snapshots flag on (A in both e2e clubs, for the club switch); the
# third has it explicitly off, for the kill switch. Same password.
E2E_READER = "e2e-reader"
E2E_READER_B = "e2e-reader-b"
E2E_READER_OFF = "e2e-reader-off"
# The calendar user (KAN-177): long names, doubles and a busy day, in a club of
# their own so nobody else's Today or table shows these matches.
E2E_CALENDAR_USERNAME = "e2e-calendar"
E2E_CALENDAR_NAMES = (
    "Bartholomew Oyelaran-Winterbottom", "Anastasia Konstantinopoulou",
    "Maximiliano Featherstonehaugh",
)
# All matches (KAN-179): a member alone in a club with three pages of history,
# every state a row can be in. Dated long ago, so none of it reaches a Today.
E2E_HISTORY_USERNAME = "e2e-history"
E2E_LONG_NAME = "Maximiliana Wolfeschlegelsteinhausenbergerdorff-Featherstonehaugh"
# Cups (KAN-180): a member of a club of its own, so a championship's results
# reach no match list, Today, rating or picker another spec reads. The other
# entrants are guests; the names are as long as real ones get.
E2E_CUPS_USERNAME = "e2e-cups"
E2E_CUP_ENTRANTS = (
    "Bartholomew Featherstonehaugh", "Maximiliana von Hohenzollern",
    "Oluwaseun Adebayo-Williams", "Jo Bo", "Konstantinos Papadopoulos",
    "Anne-Sophie de La Rochefoucauld", "Dmitri Shostakovich-Petrov",
    "Wolfeschlegelsteinhausenbergerdorff", "Srinivasa Ramanujan Iyengar",
    "Guadalupe Hernández-Villanueva", "Mei Mei",
)
# The finished match (KAN-182): a member who has just won, everyone in the match
# verified so the result waits and moves no rating, and a staff member who was
# not in it.
E2E_FINISH_USERNAME = "e2e-finish"
E2E_UMPIRE_USERNAME = "e2e-umpire"
E2E_FINISH_NAMES = (
    "E2E Finisher", "Philippa Finisher-Winterbottom",
    "E2E Finish Rival", "Thaddeus Rival-Featherstonehaugh", "E2E Umpire",
)
# The account pages (KAN-184): passkeys and devices to list and delete, and a
# club of its own to manage. The members have no Player, so they show up nowhere
# else. Each theme's spec deletes the passkey named after it.
E2E_ACCOUNT_USERNAME = "e2e-account"
E2E_ACCOUNT_PASSKEYS = (
    "iPhone light", "iPhone dark", "iPhone nojs",
    "Bartholomew Featherstonehaugh-Winterbottom's old security key",
)
# Every player the seed rates. A re-seed starts them from scratch.
E2E_PLAYER_NAMES = (
    "E2E Player", "E2E Opponent", "E2E Momentum", "E2E Seasons Player",
    "E2E Glicko Player", "E2E Chaos", "E2E Partner",
    "E2E Reader", "E2E Reader B", "E2E Reader Off",
    "E2E Calendar Player", *E2E_CALENDAR_NAMES,
    "E2E History",
    "E2E Cup Player", *E2E_CUP_ENTRANTS,
    *E2E_FINISH_NAMES,
    "E2E Account Player",
)


class Command(BaseCommand):
    help = "Create the fixture the Playwright suite expects (DEBUG only)."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_e2e refuses to run with DEBUG=False.")

        # Idempotent: the suite re-seeds before every run. A live match left
        # over from a previous run would make the scoreboard specs start from
        # a non-zero score, and a finished one (or Elo applied on top of the
        # last run's) would move every rating the season specs assert.
        self._reset_seeded_players()

        user, _ = User.objects.get_or_create(
            username=E2E_USERNAME, defaults={"email": "e2e@example.test"}
        )
        user.set_password(E2E_PASSWORD)
        user.save()
        user.profile.email_verified = True
        user.profile.save()

        player, _ = Player.objects.get_or_create(name="E2E Player")
        player.user = user
        player.save()

        opponent_user, _ = User.objects.get_or_create(
            username=E2E_OPPONENT, defaults={"email": "e2e-opp@example.test"}
        )
        opponent_user.profile.email_verified = True
        opponent_user.profile.save()
        opponent, _ = Player.objects.get_or_create(name="E2E Opponent")
        opponent.user = opponent_user
        opponent.save()

        match = Match.all_objects.create(
            best_of=5,
            is_live=True,
            scorekeeper=player,
            live_state=ls.initial_state(5),
        )
        services.set_match_sides(match, [player], [opponent])

        momentum_match = self._seed_completed_live_match(player)

        chaos_user, _ = User.objects.get_or_create(
            username=E2E_CHAOS_OPPONENT, defaults={"email": "e2e-chaos@example.test"}
        )
        chaos_user.profile.email_verified = True
        chaos_user.profile.save()
        chaos, _ = Player.objects.get_or_create(name="E2E Chaos")
        chaos.user = chaos_user
        chaos.save()

        # A club, so the invite specs have something to point at. Idempotent
        # like everything else here: the suite re-seeds before every run.
        club, _ = Club.objects.get_or_create(
            slug="e2e-club", defaults={"name": "E2E Club"}
        )
        ClubMembership.objects.get_or_create(
            club=club, user=user, defaults={"role": ClubRole.OWNER}
        )
        Player.objects.filter(
            pk__in=[player.pk, opponent.pk, momentum_match.opponent_pk, chaos.pk]
        ).update(club=club)
        Match.all_objects.filter(
            pk__in=[match.pk, momentum_match.pk]
        ).update(club=club)

        # Shared scoring (KAN-151) is flag-gated; the seeded user gets it, the
        # way production rolls it out (a per-user override first).
        FeatureFlagOverride.objects.update_or_create(
            name="shared_scoring", user=user, defaults={"enabled": True, "note": "e2e"}
        )

        # A second club, so the switcher actually has something to switch
        # between. A single-club user sees no switcher by design, which would
        # make the S1.8 specs assert on markup that is correctly absent.
        second, _ = Club.objects.get_or_create(
            slug="e2e-club-two",
            defaults={"name": "E2E Second Club With A Deliberately Long Name"},
        )
        ClubMembership.objects.get_or_create(
            club=second, user=user, defaults={"role": ClubRole.MEMBER}
        )

        shared_match = self._seed_shared_live_match(club, player)
        self._seed_expired_lobby(club, opponent)

        season = self._seed_season(club, player, opponent)
        glicko_match = self._seed_glicko(club, opponent)

        # One live invite and one revoked one, so the suite can render both the
        # working and the dead page without mutating state mid-run.
        ClubInvite.objects.filter(club=club).delete()
        live_invite = ClubInvite.issue(club, user, max_uses=50, note="e2e")
        dead_invite = ClubInvite.issue(club, user, note="e2e revoked")
        dead_invite.revoke()

        archived_season = self._seed_archived_season(club, user, player, opponent)
        reader_match = self._seed_readers(second)
        self._seed_calendar()
        self._seed_history()
        self._seed_cups()
        self._seed_finish()
        self._seed_account()

        # The suite reads these off stdout rather than hard-coding a pk.
        self.stdout.write(f"E2E_USERNAME={E2E_USERNAME}")
        self.stdout.write(f"E2E_PASSWORD={E2E_PASSWORD}")
        self.stdout.write(f"E2E_MATCH_PK={match.pk}")
        self.stdout.write(f"E2E_MOMENTUM_MATCH_PK={momentum_match.pk}")
        self.stdout.write(f"E2E_SHARED_MATCH_PK={shared_match.pk}")
        self.stdout.write(f"E2E_INVITE_TOKEN={live_invite.token}")
        self.stdout.write(f"E2E_REVOKED_INVITE_TOKEN={dead_invite.token}")
        self.stdout.write(f"E2E_CLUB={club.name}")
        self.stdout.write(f"E2E_CLUB_TWO={second.name}")
        self.stdout.write(f"E2E_SEASONS_USERNAME={E2E_SEASONS_USERNAME}")
        self.stdout.write(f"E2E_SEASON={season.name}")
        self.stdout.write(f"E2E_GLICKO_USERNAME={E2E_GLICKO_USERNAME}")
        self.stdout.write(f"E2E_GLICKO_PENDING_MATCH_PK={glicko_match.pk}")
        self.stdout.write(f"E2E_ARCHIVED_SEASON_PK={archived_season.pk}")
        self.stdout.write(f"E2E_READER_MATCH_PK={reader_match.pk}")

    def _reset_seeded_players(self):
        """Back to a fresh database for the seeded players: no matches, no ratings.

        Every match involving them goes (live, finished, seeded or left behind
        by a spec), which cascades RatingChange; their PlayerRating rows go.
        Everything is then rebuilt by the real pipeline below, so a re-run
        writes exactly what the first run wrote. Overrides of the retired
        `seasons` / `glicko2` flags left by an older seed are dropped.
        """
        players = Player.objects.filter(name__in=E2E_PLAYER_NAMES)
        Match.all_objects.filter(participants__player__in=players).distinct().delete()
        PlayerRating.all_objects.filter(player__in=players).delete()
        PlayerAchievement.objects.filter(player__in=players).delete()
        FeatureFlagOverride.objects.filter(name__in=["seasons", "glicko2"]).delete()

    def _seed_shared_live_match(self, club, player):
        """A live match scored on two phones (KAN-153): E2E Player is the
        host on side 1, E2E Partner the guest on side 2, each restricted to
        their own side -- the shape the join flow (KAN-152) leaves behind.
        Not started, so the specs pick a server and never assume a score."""
        partner_user, _ = User.objects.get_or_create(
            username=E2E_PARTNER, defaults={"email": "e2e-partner@example.test"}
        )
        partner_user.set_password(E2E_PASSWORD)
        partner_user.save()
        partner_user.profile.email_verified = True
        partner_user.profile.save()
        ClubMembership.objects.get_or_create(
            club=club, user=partner_user, defaults={"role": ClubRole.MEMBER}
        )
        partner, _ = Player.objects.get_or_create(name="E2E Partner")
        partner.user = partner_user
        partner.club = club
        partner.save()
        match = services.create_live_match(
            Match(best_of=5, club=club),
            scorekeeper=player,
            side1_players=[player],
            side2_players=[partner],
            can_score_both=False,
        )
        LiveScorer.objects.create(
            match=match, player=partner, side=Side.TWO, role=LiveScorer.Role.GUEST
        )
        return match

    def _seed_expired_lobby(self, club, host):
        """A lobby past its expiry at a known token (KAN-155's dead link)."""
        LiveLobby.all_objects.filter(token=E2E_EXPIRED_LOBBY_TOKEN).delete()
        now = timezone.now()
        LiveLobby.all_objects.create(
            token=E2E_EXPIRED_LOBBY_TOKEN,
            host=host,
            club=club,
            best_of=3,
            status=LiveLobby.Status.EXPIRED,
            expires_at=now - timedelta(hours=1),
        )

    def _seed_season(self, club, player, opponent):
        """A current season with confirmed singles results, for the season table.

        Matches are confirmed through the real pipeline (MatchConfirmation ->
        recompute -> apply_match_ratings), so the PlayerRating and RatingChange
        rows the specs read are the ones the app writes. Everyone ends up
        provisional (a handful of matches), and E2E Momentum -- rated
        all-time from the momentum match, which predates the club -- is
        unrated this season. Doubles has nobody, so its empty state renders.
        """
        today = timezone.now().date()
        # update_or_create: a season seeded on an earlier day is moved to
        # cover today, so a current season always exists.
        season, _ = Season.all_objects.update_or_create(
            club=club,
            name="E2E Season",
            defaults={
                "starts_on": today - timedelta(days=30),
                "ends_on": today + timedelta(days=60),
            },
        )

        user, _ = User.objects.get_or_create(
            username=E2E_SEASONS_USERNAME,
            defaults={"email": "e2e-seasons@example.test"},
        )
        user.set_password(E2E_PASSWORD)
        user.save()
        user.profile.email_verified = True
        user.profile.save()
        me, _ = Player.objects.get_or_create(name="E2E Seasons Player")
        me.user = user
        me.club = club
        me.save()
        ClubMembership.objects.get_or_create(
            club=club, user=user, defaults={"role": ClubRole.MEMBER}
        )

        for winner, loser in ((me, opponent), (me, opponent), (player, opponent)):
            match = Match.all_objects.create(club=club, best_of=3)
            services.set_match_sides(match, [winner], [loser])
            for n in (1, 2):
                Game.objects.create(
                    match=match, game_number=n, team1_score=11, team2_score=6
                )
            for p in (winner, loser):
                MatchConfirmation.objects.get_or_create(match=match, player=p)
        return season

    def _seed_glicko(self, club, opponent):
        """The Glicko-2 member: two confirmed wins and one result awaiting them.

        Confirmed through the real pipeline, so the PlayerRating Glicko fields
        and the RatingChange history are the ones the app writes. Two matches
        leave a wide RD: the player is provisional. The last match is the
        opponent's win with only the opponent's confirmation, which is what
        the dashboard and match detail preview ("if agreed").
        """
        user, _ = User.objects.get_or_create(
            username=E2E_GLICKO_USERNAME,
            defaults={"email": "e2e-glicko@example.test"},
        )
        user.set_password(E2E_PASSWORD)
        user.save()
        user.profile.email_verified = True
        user.profile.save()
        me, _ = Player.objects.get_or_create(name="E2E Glicko Player")
        me.user = user
        me.club = club
        me.save()
        ClubMembership.objects.get_or_create(
            club=club, user=user, defaults={"role": ClubRole.MEMBER}
        )

        def play(winner, loser, confirm_by):
            match = Match.all_objects.create(club=club, best_of=3)
            services.set_match_sides(match, [winner], [loser])
            for n in (1, 2):
                Game.objects.create(
                    match=match, game_number=n, team1_score=11, team2_score=7
                )
            for p in confirm_by:
                MatchConfirmation.objects.get_or_create(match=match, player=p)
            return match

        play(me, opponent, [me, opponent])
        play(me, opponent, [me, opponent])
        return play(opponent, me, [opponent])

    def _seed_archived_season(self, club, user, player, opponent):
        """An archived season with a frozen table, for the archive specs (KAN-51).

        The specs run as the `e2e-seasons` user. The rows are written directly rather than through a rollover: the specs are about
        what the archive *renders*, and real matches here would move every
        other spec's leaderboard. Rollover itself is covered in pytest.

        The table carries a shared first place and a deleted player (no
        Player, only the frozen name), the two rows most likely to break.
        """
        SeasonStanding.all_objects.filter(season__club=club).delete()
        Season.all_objects.filter(club=club, name="E2E Spring 2025").delete()
        season = Season.all_objects.create(
            club=club, name="E2E Spring 2025",
            starts_on=date(2025, 1, 1), ends_on=date(2025, 3, 31),
            archived_at=timezone.now(),
        )
        rows = [
            ("singles", player, player.name, 1, 1532, 4, 3, 1),
            ("singles", opponent, opponent.name, 1, 1532, 4, 2, 2),
            ("singles", None, "E2E Departed", 3, 1468, 4, 1, 3),
            ("doubles", player, player.name, 1, 1516, 1, 1, 0),
        ]
        SeasonStanding.all_objects.bulk_create(
            SeasonStanding(
                season=season, format=fmt, player=who, player_name=name,
                rank=rank, rating=rating, matches=matches, wins=wins, losses=losses,
                notified_at=timezone.now(),
            )
            for fmt, who, name, rank, rating, matches, wins, losses in rows
        )
        return season

    def _seed_calendar(self):
        """The calendar user (KAN-177): what is ahead, and a month to page to.

        Two matches in the next days and four on the 15th of next month (more
        than a day cell of the desktop grid shows), so the specs hold on any
        date they run. Played matches are on today's date, one of each result
        and one doubles. They are written in bulk, past the rating signals:
        the clubs flag is off here, so a rated one would show up in the
        tables other specs assert ("Nobody is rated here yet", doubles).
        """
        club, _ = Club.objects.get_or_create(
            slug="e2e-calendar-club", defaults={"name": "E2E Calendar Club"}
        )
        user, _ = User.objects.get_or_create(
            username=E2E_CALENDAR_USERNAME,
            defaults={"email": "e2e-calendar@example.test"},
        )
        user.set_password(E2E_PASSWORD)
        user.save()
        user.profile.email_verified = True
        user.profile.save()
        ClubMembership.objects.get_or_create(
            club=club, user=user, defaults={"role": ClubRole.MEMBER}
        )

        def player(name):
            who, _ = Player.objects.get_or_create(name=name)
            who.club = club
            who.save()
            return who

        me = player("E2E Calendar Player")
        me.user = user
        me.save()
        bart, ana, max_ = (player(name) for name in E2E_CALENDAR_NAMES)
        hall, _ = Location.objects.get_or_create(
            name="Riverside Community Sports Hall", defaults={"club": club}
        )

        ScheduledMatch.all_objects.filter(club=club).delete()
        today = timezone.localdate()
        busy = (today.replace(day=1) + timedelta(days=32)).replace(day=15)
        for day, hour, side1, side2 in (
            (today + timedelta(days=1), 20, [me, bart], [ana, max_]),
            (today + timedelta(days=2), 19, [ana], [me]),
            (busy, 18, [me], [bart]),
            (busy, 19, [me], [ana]),
            (busy, 20, [me, ana], [bart, max_]),
            (busy, 21, [me], [max_]),
            # A year on: doubles for the specs that record a result (KAN-184).
            *((busy.replace(year=busy.year + 1), hour, [me, bart], [ana, max_]) for hour in range(10, 16)),
        ):
            scheduled = ScheduledMatch.all_objects.create(
                club=club, location=hall, scheduled_date=day, scheduled_time=time(hour, 30)
            )
            services.set_scheduled_match_sides(scheduled, side1, side2)

        for winners, losers in (([me], [bart]), ([ana], [me]), ([me, bart], [ana, max_])):
            match = Match.all_objects.create(
                club=club, best_of=3, location=hall, is_double=len(winners) > 1
            )
            services.set_match_sides(match, winners, losers)
            Game.objects.bulk_create(
                Game(match=match, game_number=n, team1_score=11, team2_score=8, winner_side=Side.ONE)
                for n in (1, 2)
            )
            MatchConfirmation.objects.bulk_create(
                MatchConfirmation(match=match, player=who) for who in winners + losers
            )
            match.invalidate_confirmation_state()
            match.recompute()

    def _seed_readers(self, second):
        """The offline-reading users (KAN-133) and one confirmed match.

        The snapshot flag is on per user, the way it rolls out in production,
        and only for these: `e2e` keeps it off, so no other spec's pages are
        ever stored or served from a snapshot. They live in a club of their
        own, so their match moves no rating or table another spec reads.
        Reader A is also in `second` (the club switch changes the identity);
        "E2E Reading Club" sorts first, so it is A's default active club.
        """
        club, _ = Club.objects.get_or_create(
            slug="e2e-reading-club", defaults={"name": "E2E Reading Club"}
        )

        def reader(username, name, flag):
            user, _ = User.objects.get_or_create(
                username=username, defaults={"email": f"{username}@example.test"}
            )
            user.set_password(E2E_PASSWORD)
            user.save()
            user.profile.email_verified = True
            user.profile.save()
            me, _ = Player.objects.get_or_create(name=name)
            me.user = user
            me.club = club
            me.save()
            ClubMembership.objects.get_or_create(
                club=club, user=user, defaults={"role": ClubRole.MEMBER}
            )
            FeatureFlagOverride.objects.update_or_create(
                name="offline_snapshots", user=user,
                defaults={"enabled": flag, "note": "e2e"},
            )
            return user, me

        reader_user, me = reader(E2E_READER, "E2E Reader", True)
        ClubMembership.objects.get_or_create(
            club=second, user=reader_user, defaults={"role": ClubRole.MEMBER}
        )
        _, reader_b = reader(E2E_READER_B, "E2E Reader B", True)
        _, opponent = reader(E2E_READER_OFF, "E2E Reader Off", False)

        # Reader B is scoring a match right now, so B's Today carries the
        # amber "Live now" block and the header's live dot: on a saved copy
        # both must be muted (KAN-146, offline-read-only.pwa.spec.js). Against
        # a player with no account, not Reader Off: the identity spec asserts
        # B's Today never names Reader Off (A's opponent). A is untouched.
        rival, _ = Player.objects.get_or_create(name="E2E Reader Rival")
        rival.club = club
        rival.save()
        live = Match.all_objects.create(
            club=club, best_of=3, is_live=True, scorekeeper=reader_b,
            live_state=ls.initial_state(3),
        )
        services.set_match_sides(live, [reader_b], [rival])

        match = Match.all_objects.create(club=club, best_of=3)
        services.set_match_sides(match, [me], [opponent])
        for n in (1, 2):
            Game.objects.create(match=match, game_number=n, team1_score=11, team2_score=4)
        for p in (me, opponent):
            MatchConfirmation.objects.get_or_create(match=match, player=p)
        return match

    def _seed_history(self):
        """24 matches for the All matches specs (KAN-179), three pages of ten.

        Page 1 ends inside February 2026 and page 2 inside December 2025, so
        both months repeat their heading on the next page; page 3 also has a
        December of another year. One more match is live, and so is not listed.
        """
        club, _ = Club.objects.get_or_create(
            slug="e2e-history-club", defaults={"name": "E2E History Club"}
        )

        def member(name, username=None):
            player, _ = Player.objects.get_or_create(name=name)
            if username:
                user, _ = User.objects.get_or_create(
                    username=username, defaults={"email": f"{username}@example.test"}
                )
                user.set_password(E2E_PASSWORD)
                user.save()
                user.profile.email_verified = True
                user.profile.save()
                ClubMembership.objects.get_or_create(
                    club=club, user=user, defaults={"role": ClubRole.MEMBER}
                )
                player.user = user
            player.club = club
            player.save()
            return player

        me = member("E2E History", E2E_HISTORY_USERNAME)
        ada = member("Ada Rossi", "e2e-history-ada")
        bruno, chiara = member("Bruno Keller"), member("Chiara Lombardi")
        long, gone = member(E2E_LONG_NAME), member("Gone Player")
        # Private: the clubs flag is off here, so the Cups specs would list it.
        cup, _ = Championship.all_objects.get_or_create(
            club=club, name="Winter Cup",
            defaults={"start_date": date(2026, 1, 1), "is_public": False},
        )

        def play(day, side1, side2, *, score=(3, 1), confirm=True, **fields):
            match = Match.all_objects.create(
                club=club, best_of=5, is_double=len(side1) > 1,
                date_played=datetime(*day, 19, 30, tzinfo=dt_timezone.utc), **fields,
            )
            services.set_match_sides(match, side1, side2)
            # The loser's games first: the match ends with the winner's last.
            winners = sorted([1] * score[0] + [2] * score[1], key=lambda s: score[s - 1])
            # In bulk, past the rating signals: the clubs flag is off here, so a
            # rated match would show up in the tables other specs assert.
            Game.objects.bulk_create(
                Game(
                    match=match, game_number=n, winner_side=side,
                    team1_score=11 if side == 1 else 7, team2_score=7 if side == 1 else 11,
                )
                for n, side in enumerate(winners, start=1)
            )
            if max(score) == 3:
                MatchConfirmation.objects.bulk_create(
                    MatchConfirmation(match=match, player=p)
                    for p in ((*side1, *side2) if confirm else (me,))
                )
            match.invalidate_confirmation_state()
            match.recompute()
            return match

        play((2026, 3, 21), [me], [bruno], score=(1, 0))
        play((2026, 3, 20), [me], [ada], confirm=False)
        play((2026, 3, 18), [me, ada], [bruno, chiara], score=(2, 3))
        play((2026, 3, 14), [bruno], [me], score=(0, 3), championship=cup, match_type="tournament")
        play((2026, 3, 11), [ada], [me], match_type="practice")
        play((2026, 3, 7), [me], [gone], score=(3, 0))
        play((2026, 3, 2), [long], [me], score=(3, 2))
        play((2026, 2, 27), [me, long], [ada, chiara], score=(3, 2), match_type="practice")
        play((2026, 2, 21), [me], [chiara], score=(3, 0), match_type="tournament")
        play((2026, 2, 14), [ada], [me], score=(1, 3))
        for day in (
            (2026, 2, 7), (2026, 2, 3), (2026, 1, 28), (2026, 1, 24), (2026, 1, 17),
            (2026, 1, 9), (2025, 12, 29), (2025, 12, 22), (2025, 12, 18), (2025, 12, 13),
            (2025, 12, 6), (2025, 12, 1), (2025, 11, 20), (2024, 12, 20),
        ):
            play(day, [me], [ada], score=(3, 1) if day[2] % 2 else (2, 3))
        gone.delete()

        live = Match.all_objects.create(
            club=club, best_of=5, is_live=True, scorekeeper=me,
            live_state=ls.initial_state(5),
        )
        services.set_match_sides(live, [me], [ada])

    def _seed_finish(self):
        """A doubles win from a moment ago that the losers have not agreed to.

        Through the real pipeline. All four have verified accounts, so nothing
        is confirmed for them and nobody here ever gets a rating.
        """
        club, _ = Club.objects.get_or_create(
            slug="e2e-finish-club", defaults={"name": "E2E Finish Club"}
        )
        usernames = (
            E2E_FINISH_USERNAME, "e2e-finish-partner",
            "e2e-finish-rival", "e2e-finish-rival-two", E2E_UMPIRE_USERNAME,
        )
        players = []
        for username, name in zip(usernames, E2E_FINISH_NAMES):
            user, _ = User.objects.get_or_create(
                username=username, defaults={"email": f"{username}@example.test"}
            )
            user.set_password(E2E_PASSWORD)
            user.is_staff = username == E2E_UMPIRE_USERNAME
            user.save()
            user.profile.email_verified = True
            user.profile.save()
            player, _ = Player.objects.get_or_create(name=name)
            player.user = user
            player.club = club
            player.save()
            ClubMembership.objects.get_or_create(
                club=club, user=user, defaults={"role": ClubRole.MEMBER}
            )
            players.append(player)

        match = Match.all_objects.create(club=club, best_of=3, is_double=True)
        services.set_match_sides(match, players[:2], players[2:4])
        for n in (1, 2):
            Game.objects.create(match=match, game_number=n, team1_score=11, team2_score=8)
        for player in players[:2]:
            MatchConfirmation.objects.get_or_create(match=match, player=player)

    def _seed_account(self):
        """A user with passkeys, devices, invites and club members to manage.

        Everything is rebuilt, so a spec may delete or change any of it. The
        devices' endpoints are on no push service: nothing is ever sent there.
        """
        club, _ = Club.objects.get_or_create(
            slug="e2e-account-club", defaults={"name": "E2E Account Club"}
        )
        Club.objects.filter(pk=club.pk).update(name="E2E Account Club", description="")
        user, _ = User.objects.get_or_create(
            username=E2E_ACCOUNT_USERNAME, defaults={"email": "e2e-account@example.test"}
        )
        user.set_password(E2E_PASSWORD)
        user.save()
        user.profile.email_verified = True
        user.profile.save()
        me, _ = Player.objects.get_or_create(name="E2E Account Player")
        me.user = user
        me.club = club
        me.save()
        for username, role in (
            (E2E_ACCOUNT_USERNAME, ClubRole.OWNER),
            ("e2e-account-admin", ClubRole.ADMIN),
            ("bartholomew.featherstonehaugh-winterbottom@example.test", ClubRole.MEMBER),
        ):
            member, _ = User.objects.get_or_create(username=username)
            ClubMembership.objects.update_or_create(
                club=club, user=member, defaults={"role": role}
            )
        ClubInvite.objects.filter(club=club).delete()
        ClubInvite.issue(club, user, max_uses=5, note="For the Thursday evening regulars and their friends")
        ClubInvite.issue(club, user, note="Old one").revoke()

        WebAuthnCredential.objects.filter(user=user).delete()
        for name in E2E_ACCOUNT_PASSKEYS:
            WebAuthnCredential.objects.create(
                user=user, name=name, credential_id=name.encode(), public_key=b"e2e"
            )
        PushSubscription.objects.filter(user=user).delete()
        for number, agent in enumerate((
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/18.2 Mobile/15E148 Safari/604.1", "",
        )):
            PushSubscription.objects.create(
                user=user, endpoint=f"https://push.invalid/e2e-{number}", p256dh="e2e",
                auth="e2e", user_agent=agent, failure_count=number,
            )

    def _seed_cups(self):
        """One running and one finished championship, and two open for entries.

        Running: twelve entrants, two rounds played. The schedule, the results,
        the confirmations and the finish go through the app's own code. The two
        open ones are for the specs that register and leave; a re-seed resets
        them.
        """
        club, _ = Club.objects.get_or_create(
            slug="e2e-cup-club", defaults={"name": "E2E Cup Club"}
        )
        user, _ = User.objects.get_or_create(
            username=E2E_CUPS_USERNAME, defaults={"email": "e2e-cups@example.test"}
        )
        user.set_password(E2E_PASSWORD)
        user.save()
        user.profile.email_verified = True
        user.profile.save()
        ClubMembership.objects.get_or_create(
            club=club, user=user, defaults={"role": ClubRole.MEMBER}
        )
        me, _ = Player.objects.get_or_create(name="E2E Cup Player")
        me.user = user
        me.club = club
        me.save()
        guests = []
        for name in E2E_CUP_ENTRANTS:
            guest, _ = Player.objects.get_or_create(name=name)
            guest.club = club
            guest.save()
            guests.append(guest)

        Championship.all_objects.filter(club=club).delete()
        today = timezone.now().date()

        def cup(name, starts_in, entrants=(), **fields):
            championship = Championship.all_objects.create(
                name=name, club=club, created_by=guests[0], max_participants=12,
                start_date=today + timedelta(days=starts_in),
                registration_deadline=today + timedelta(days=5), **fields,
            )
            for players in entrants:
                championship.register_entry(players)
            return championship

        def play(fixture, winner=Side.ONE):
            match = Match.all_objects.create(
                club=club, championship=fixture.championship, best_of=3,
                match_type="tournament",
                side1_entry=fixture.side1_entry, side2_entry=fixture.side2_entry,
            )
            services.set_match_sides(
                match, list(fixture.side1_players), list(fixture.side2_players)
            )
            ScheduledMatch.all_objects.filter(pk=fixture.pk).update(match=match)
            for n in (1, 2):
                points = (11, 7) if winner == Side.ONE else (7, 11)
                Game.objects.create(
                    match=match, game_number=n, team1_score=points[0], team2_score=points[1]
                )

        def start(championship):
            championship.generate_schedule()
            Championship.all_objects.filter(pk=championship.pk).update(
                status=Championship.Status.IN_PROGRESS
            )
            championship.refresh_from_db()
            return ScheduledMatch.all_objects.filter(championship=championship)

        running = cup("E2E Running Cup", -14, [[p] for p in (me, *guests)])
        for fixture in start(running).filter(round_number__lte=2):
            play(fixture)

        finished = cup("E2E Finished Cup", -60, [[me], [guests[0]], [guests[1]]])
        for fixture in start(finished):
            play(fixture, Side.TWO if me in fixture.side2_players else Side.ONE)

        cup("E2E Open Cup", 10, [[guests[0]], [guests[1]]])
        cup("E2E Open Doubles", 10, [[guests[0], guests[1]]],
            championship_type=Championship.ChampionshipType.DOUBLES)

        # The clubs flag is off here, so twelve rated entrants would show up in
        # the all-time table other specs assert.
        entrants_ids = [p.pk for p in (me, *guests)]
        RatingChange.objects.filter(player__in=entrants_ids).delete()
        PlayerRating.all_objects.filter(player__in=entrants_ids).delete()

    def _seed_completed_live_match(self, player):
        """A FINISHED live-scored match, so the momentum specs have a chart.

        Driven through `live_scoring` and the app's own
        `views._record_point_event`, deliberately: a hand-written fixture of
        PointEvent rows would let the seed and the write path disagree, and
        the specs would then be asserting against a log the app cannot
        actually produce.

        The scoreline is chosen to exercise all three shapes on one page: a
        comeback from 5-9 down, a shutout, and a deuce game.
        """
        from pingpong.views import _record_point_event

        opponent_user, _ = User.objects.get_or_create(
            username=E2E_MOMENTUM_OPPONENT,
            defaults={"email": "e2e-momentum@example.test"},
        )
        opponent_user.profile.email_verified = True
        opponent_user.profile.save()
        opponent, _ = Player.objects.get_or_create(name="E2E Momentum")
        opponent.user = opponent_user
        opponent.save()

        match = Match.all_objects.create(
            best_of=3,
            is_live=True,
            scorekeeper=player,
            live_state=ls.set_initial_server(ls.initial_state(3), "team1"),
        )
        services.set_match_sides(match, [player], [opponent])

        script = (
            (["team1", "team2"] * 5) + ["team2"] * 4 + ["team1"] * 6  # 11-9
            + ["team2"] * 11                                          # 0-11
            + (["team1", "team2"] * 10) + ["team1"] * 2               # 12-10
        )
        for side in script:
            state_before = match.live_state
            new_state, completed = ls.apply_point(state_before, side)
            _record_point_event(
                match,
                state_before=state_before,
                side=side,
                completed=completed,
                new_state=new_state,
            )
            if completed is None:
                match.live_state = new_state
                continue

            if ls.is_match_complete(new_state):
                # Same order as LivePointView: is_live off before the final
                # Game row, so the normal winner/Elo pipeline runs.
                Match.all_objects.filter(pk=match.pk).update(
                    is_live=False, live_state=None
                )
                match.is_live = False
                match.live_state = None
            else:
                match.live_state = new_state

            Game.objects.create(
                match=match,
                game_number=completed["game_number"],
                team1_score=completed["team1_score"],
                team2_score=completed["team2_score"],
            )

        match.refresh_from_db()

        # Both sides confirm, so the match reaches the confirmed set the
        # head-to-head page works from. Without this the S2.7 comparison would
        # correctly render nothing and its spec would pass for the wrong
        # reason.
        for participant in match.participants.select_related("player"):
            MatchConfirmation.objects.get_or_create(
                match=match, player=participant.player
            )
        match.refresh_from_db()

        point_rollups.rebuild_match_summaries(match)
        match.opponent_pk = opponent.pk
        return match
