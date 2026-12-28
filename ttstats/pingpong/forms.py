from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User

from . import live_scoring
from .championships import STATUS_WORDS
from .models import Club, ClubRole, Game, Location, Match, Player, ScheduledMatch, Championship

# The set of legal match lengths. match_form.html used to hard-code these as
# five hand-written <option> tags; they belong with the other match rules.
BEST_OF_CHOICES = [(n, f"Best of {n}") for n in (1, 3, 5, 7, 9)]


def _best_of_field(help_text="Number of games to play"):
    """Match length, validated against the options actually offered.

    Match.best_of is a plain IntegerField, so the five <option> tags the
    template used to hand-write were pure decoration -- the form accepted any
    integer, including even ones, which makes "first to best_of // 2 + 1"
    decide a match on a tie.
    """
    return forms.TypedChoiceField(
        choices=BEST_OF_CHOICES,
        coerce=int,
        initial=5,
        label="Best Of",
        help_text=help_text,
    )

# One class name instead of four hand-pasted Tailwind strings. The styling
# lives in `.field-input` in assets/app.css; Python should not be in the
# business of knowing what a border looks like.
FIELD_CSS = "field-input"


class ScopedChoicesMixin:
    """Re-bind Player/Location choice querysets when the form is instantiated.

    **A `queryset=Player.objects.all()` written in a class body is evaluated at
    import time**, when there is no request and therefore no user and no club
    in thread-local context. The manager runs unfiltered, the resulting
    QuerySet's filters are fixed, and every later render reuses them -- so the
    picker silently ignores row-level security forever.

    That was harmless while `PlayerManager` returned everyone to everyone. With
    club scoping it is a leak *with a write attached*: a picker offering
    another club's players lets a user build a cross-club match through the UI.

    Re-binding here is deliberately a `.all()` on the manager rather than a
    stored queryset, so `get_queryset()` runs per request.

    `Location`'s default manager is not club-scoped, hence the explicit
    `scope_to_active_club`; for `Player` it repeats what the manager did.
    """

    scoped_choice_fields = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .managers import scope_to_active_club

        for name in self.scoped_choice_fields:
            field = self.fields.get(name)
            if field is None:
                continue
            model = field.queryset.model
            field.queryset = scope_to_active_club(
                model._default_manager.all()
            ).order_by(*model._meta.ordering or ["pk"])


class StyledFormMixin:
    """Give every widget the shared control class, and mark fields in error.

    `error_css_class` is stamped by Django onto the wrapper that
    `_field.html` renders, so the control never has to know its own validity.
    Applying the class here rather than per-widget means a new field is
    styled by default instead of by remembering to paste a string.
    """

    # Django stamps this on the wrapper _field.html renders when the field
    # has errors; app.css turns it into a red border on the control.
    error_css_class = "field-error"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, (forms.CheckboxInput, forms.RadioSelect,
                                   forms.CheckboxSelectMultiple,
                                   forms.HiddenInput)):
                continue
            existing = widget.attrs.get("class", "")
            if FIELD_CSS not in existing.split():
                widget.attrs["class"] = f"{existing} {FIELD_CSS}".strip()

        # Was a hand-written <option value=""> in match_form.html.
        location = self.fields.get("location")
        if location is not None and hasattr(location, "empty_label"):
            location.empty_label = "No location specified"


def _player_field(required):
    """One of the four player slots.

    `empty_label` and the `player-select` hook used to be hand-written into
    match_form.html along with an <option> loop. Player.__str__ already
    returns nickname-or-name, so the loop was reproducing Django's own
    rendering -- badly: it compared `form.playerN.value` (a string, on a bound
    form) to `player.pk` (an int), so a failed validation silently cleared
    whichever player had been chosen.
    """
    return forms.ModelChoiceField(
        queryset=Player.objects.all(),
        required=required,
        empty_label="Choose a player...",
        widget=forms.Select(attrs={"class": "player-select"}),
    )


class MatchForm(ScopedChoicesMixin, StyledFormMixin, forms.ModelForm):
    scoped_choice_fields = ("player1", "player2", "player3", "player4", "location")

    best_of = _best_of_field(help_text="")
    # The datetime-local control posts back in this shape too.
    date_played = forms.DateTimeField(
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'],
        widget=forms.DateTimeInput(
            attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'
        ),
        label='Date & Time',
    )
    player1 = _player_field(required=True)
    player2 = _player_field(required=True)
    # Doubles only; the template hides these for singles.
    player3 = _player_field(required=False)
    player4 = _player_field(required=False)
    class Meta:
        model = Match
        fields = ['is_double', 'date_played', 'location', 'match_type', 'best_of', 'notes']
        labels = {
            'date_played': 'Date & Time',
            'match_type': 'Match Type',
            'best_of': 'Best Of',
        }
        widgets = {
            'is_double': forms.Select(choices=[
                (False, 'Singles'),
                (True, 'Doubles'),
            ]),
            # format= matters: without it Django renders the datetime in a
            # shape <input type="datetime-local"> refuses, and the field comes
            # back blank after a failed validation.
            'date_played': forms.DateTimeInput(
                attrs={'type': 'datetime-local'},
                format='%Y-%m-%dT%H:%M',
            ),
            'location': forms.Select(),
            'match_type': forms.Select(),
            'best_of': forms.Select(choices=BEST_OF_CHOICES),
            'notes': forms.Textarea(attrs={
                'rows': 3,
                'placeholder': 'Any notes about this match...',
            })
        }

    def clean(self):
        """Additional validation"""
        cleaned_data = super().clean()
        player1 = cleaned_data.get('player1')
        player2 = cleaned_data.get('player2')
        player3 = cleaned_data.get('player3')
        player4 = cleaned_data.get('player4')

        # Ensure players are different
        players = [player1, player2, player3, player4]
        players = [player for player in players if player]
        if len(players) != len(set(players)):
            raise forms.ValidationError("All players must be different!")

        # Two players for singles
        if not cleaned_data.get('is_double') and len(players) > 2:
            raise forms.ValidationError("Only two players are required for a singles match!")
        # Four players for doubles
        if cleaned_data.get('is_double') and len(players) != 4:
            raise forms.ValidationError("Four players are required for a doubles match!")
            
        return cleaned_data


class MatchEditForm(ScopedChoicesMixin, StyledFormMixin, forms.ModelForm):
    """Form for editing completed matches - only location and notes"""

    scoped_choice_fields = ("location",)

    class Meta:
        model = Match
        fields = ['location', 'notes']
        widgets = {'notes': forms.Textarea(attrs={'rows': 3})}


class GameForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Game
        fields = ['game_number', 'team1_score', 'team2_score', 'duration_minutes']
        labels = {'duration_minutes': 'Minutes played'}
        widgets = {
            'team1_score': forms.NumberInput(
                attrs={'inputmode': 'numeric', 'min': 0, 'max': 99, 'autofocus': True}
            ),
            'team2_score': forms.NumberInput(
                attrs={'inputmode': 'numeric', 'min': 0, 'max': 99}
            ),
            'duration_minutes': forms.NumberInput(
                attrs={'inputmode': 'numeric', 'min': 1, 'max': 300}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # An empty box, not the model's 0: typing 11 beside it could make 110.
        for name in ('team1_score', 'team2_score'):
            self.fields[name].initial = None

    def clean(self):
        cleaned_data = super().clean()
        t1_score = cleaned_data.get('team1_score')
        t2_score = cleaned_data.get('team2_score')
        
        if t1_score is None or t2_score is None:
            return cleaned_data

        # One rule, stated once, in live_scoring. This used to be a partial
        # third copy that caught ties and 10-10 but happily accepted 5-3
        # (nobody reached 11) or 13-5 (play would have stopped at 11-5).
        if live_scoring.is_valid_final_score(t1_score, t2_score):
            return cleaned_data

        if t1_score == t2_score:
            raise forms.ValidationError("A game cannot end in a tie!")

        winner = max(t1_score, t2_score)
        loser = min(t1_score, t2_score)
        target = live_scoring.WIN_POINTS
        lead = live_scoring.MIN_LEAD

        if winner < target:
            raise forms.ValidationError(
                f"A game runs to {target} points -- neither side got there."
            )
        if winner - loser < lead:
            raise forms.ValidationError(
                f"At {target - 1}-all or beyond, you must win by {lead} points!"
            )
        raise forms.ValidationError(
            f"{t1_score}-{t2_score} cannot happen: past {target - 1}-all the "
            f"game ends as soon as one side leads by {lead}."
        )


class LoginForm(StyledFormMixin, AuthenticationForm):
    """Django's login form with the app's control styling."""


class PlayerRegistrationForm(StyledFormMixin, UserCreationForm):
    """User registration + player profile creation"""
    
    email = forms.EmailField(
        required=True, widget=forms.EmailInput(attrs={"autocomplete": "email"})
    )
    full_name = forms.CharField(
        max_length=100, label="Full name",
        widget=forms.TextInput(attrs={"autocomplete": "name"}),
    )
    nickname = forms.CharField(
        max_length=50, required=False,
        widget=forms.TextInput(attrs={"autocomplete": "nickname"}),
    )
    playing_style = forms.ChoiceField(
        choices=[
            ('normal', 'Normal'),
            ('hard_rubber', 'Hard Rubber'),
            ('unknown', 'Unknown'),
        ],
        initial='normal',
    )
    
    class Meta:
        model = User
        fields = ['username', 'email', 'password1', 'password2']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # "Enter the same password as before, for verification": the label says it.
        self.fields['password2'].help_text = ''
        # This Meta replaces UserCreationForm's, and with it the field class
        # that sets these. Without them iOS capitalises the first letter.
        self.fields['username'].widget.attrs.update(
            {'autocomplete': 'username', 'autocapitalize': 'none'}
        )

    def save(self, commit=True):
        user: User = super().save(commit=False)
        user.email = self.cleaned_data['email']
        
        if commit:
            user.save()
            Player.objects.create(
                user=user,
                name=self.cleaned_data['full_name'],
                nickname=self.cleaned_data.get('nickname', ''),
                playing_style=self.cleaned_data['playing_style']
            )
        
        return user


class ScheduledMatchForm(ScopedChoicesMixin, StyledFormMixin, forms.ModelForm):
    """Form for scheduling a future match"""

    scoped_choice_fields = ("player1", "player2", "location")

    player1 = _player_field(required=True)
    player2 = _player_field(required=True)

    class Meta:
        model = ScheduledMatch
        fields = ['scheduled_date', 'scheduled_time', 'location', 'notes']
        labels = {'scheduled_date': 'Date', 'scheduled_time': 'Time'}
        help_texts = {'scheduled_date': '', 'scheduled_time': ''}
        widgets = {
            'scheduled_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'scheduled_time': forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'),
            'location': forms.Select(),
            'notes': forms.Textarea(attrs={'rows': 3}),
        }

    def clean(self):
        """Validate the form"""
        cleaned_data = super().clean()
        player1 = cleaned_data.get('player1')
        player2 = cleaned_data.get('player2')
        scheduled_date = cleaned_data.get('scheduled_date')

        # Ensure players are different
        if player1 and player2 and player1 == player2:
            self.add_error("player2", "Player 1 and Player 2 must be different!")

        # Ensure date is in the future
        if scheduled_date:
            from django.utils import timezone
            today = timezone.now().date()
            if scheduled_date < today:
                self.add_error(
                    "scheduled_date", "Scheduled date must be today or in the future!"
                )

        return cleaned_data


class MatchConvertForm(ScopedChoicesMixin, StyledFormMixin, forms.ModelForm):
    """Form for converting scheduled matches to played matches"""

    scoped_choice_fields = ("player1", "player2", "player3", "player4", "location")

    best_of = _best_of_field(help_text="")
    player1 = _player_field(required=True)
    player2 = _player_field(required=True)
    player3 = _player_field(required=False)
    player4 = _player_field(required=False)

    class Meta:
        model = Match
        fields = ['is_double', 'date_played', 'location', 'match_type', 'best_of', 'notes']
        labels = {
            'date_played': 'Date & Time',
            'match_type': 'Match Type',
            'best_of': 'Best Of',
        }
        widgets = {
            'is_double': forms.Select(
                choices=[(False, 'Singles'), (True, 'Doubles')],
            ),
            # format= matters: without it Django renders the datetime in a
            # shape <input type="datetime-local"> refuses, and the field comes
            # back blank after a failed validation.
            'date_played': forms.DateTimeInput(
                attrs={'type': 'datetime-local'},
                format='%Y-%m-%dT%H:%M',
            ),
            'location': forms.Select(),
            'match_type': forms.Select(),
            'best_of': forms.Select(choices=BEST_OF_CHOICES),
            'notes': forms.Textarea(attrs={
                'rows': 3,
                'placeholder': 'Any notes about this match...',
            })
        }

    def __init__(self, *args, **kwargs):
        scheduled_match = kwargs.pop('scheduled_match', None)
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)

        if scheduled_match:
            # Pre-fill from scheduled match
            from datetime import datetime
            from django.utils import timezone

            # Get players from each side
            team1_players = list(scheduled_match.side1_players)
            team2_players = list(scheduled_match.side2_players)

            # Set is_double based on side sizes
            is_double = len(team1_players) == 2 and len(team2_players) == 2
            self.initial['is_double'] = is_double

            # Set players
            if team1_players:
                self.initial['player1'] = team1_players[0]
                if len(team1_players) > 1:
                    self.initial['player3'] = team1_players[1]

            if team2_players:
                self.initial['player2'] = team2_players[0]
                if len(team2_players) > 1:
                    self.initial['player4'] = team2_players[1]

            # Combine scheduled_date and scheduled_time into date_played
            scheduled_datetime = datetime.combine(
                scheduled_match.scheduled_date,
                scheduled_match.scheduled_time
            )
            # Make it timezone-aware
            scheduled_datetime = timezone.make_aware(scheduled_datetime)
            self.initial['date_played'] = scheduled_datetime

            # Pre-fill location and notes
            if scheduled_match.location:
                self.initial['location'] = scheduled_match.location
            if scheduled_match.notes:
                self.initial['notes'] = scheduled_match.notes

            # Lock player fields for non-staff users
            if user and not user.is_staff:
                for field_name in ['player1', 'player2', 'player3', 'player4', 'is_double']:
                    self.fields[field_name].disabled = True

    def clean(self):
        """Validate player uniqueness and singles/doubles requirements"""
        cleaned_data = super().clean()
        player1 = cleaned_data.get('player1')
        player2 = cleaned_data.get('player2')
        player3 = cleaned_data.get('player3')
        player4 = cleaned_data.get('player4')

        # Ensure players are different
        players = [player1, player2, player3, player4]
        players = [player for player in players if player]
        if len(players) != len(set(players)):
            raise forms.ValidationError("All players must be different!")

        # Two players for singles
        if not cleaned_data.get('is_double') and len(players) > 2:
            raise forms.ValidationError("Only two players are required for a singles match!")

        # Four players for doubles
        if cleaned_data.get('is_double') and len(players) != 4:
            raise forms.ValidationError("Four players are required for a doubles match!")

        return cleaned_data


class ChampionshipCreateForm(ScopedChoicesMixin, StyledFormMixin, forms.ModelForm):
    """Form for creating a new championship"""

    # private_participants is bound per request in __init__ below.
    scoped_choice_fields = ("location",)

    # For private championships, allow selecting participants upfront
    private_participants = forms.ModelMultipleChoiceField(
        queryset=Player.objects.none(),  # Will be set in __init__
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "h-5 w-5 flex-none"}),
        help_text="At least two. Pick yourself too if you are playing.",
    )

    class Meta:
        model = Championship
        fields = [
            'name',
            'description',
            'championship_type',
            'is_public',
            'max_participants',
            'start_date',
            'registration_deadline',
            'location',
        ]
        widgets = {
            'name': forms.TextInput(attrs={
                'placeholder': 'e.g., Summer Cup 2026'
            }),
            'description': forms.Textarea(attrs={
                'rows': 4,
                'placeholder': 'Rules, prizes, etc.'
            }),
            'championship_type': forms.Select(),
            'is_public': forms.CheckboxInput(attrs={
                'class': 'mt-0.5 h-5 w-5 flex-none'
            }),
            'max_participants': forms.NumberInput(attrs={
                'min': 2,
                'max': 100,
                'inputmode': 'numeric'
            }),
            'start_date': forms.DateInput(attrs={
                'type': 'date'
            }),
            'registration_deadline': forms.DateInput(attrs={
                'type': 'date'
            }),
            'location': forms.Select()
        }
        # The model's help texts repeat the labels.
        help_texts = {
            'name': '',
            'description': '',
            'championship_type': '',
            'max_participants': 'Players, or teams in doubles',
            'start_date': '',
            'registration_deadline': 'Required, and before the start date',
            'location': '',
        }

    def __init__(self, *args, **kwargs):
        championship_type = kwargs.pop('championship_type', Championship.ChampionshipType.SINGLES)
        super().__init__(*args, **kwargs)

        if self.is_bound and 'championship_type' in self.data:
            championship_type = self.data.get('championship_type', Championship.ChampionshipType.SINGLES)

        from django.db.models import Count

        # Entries are created per player. Doubles entries need a partner, so
        # they are formed by registering rather than pre-selected here.
        if championship_type == Championship.ChampionshipType.SINGLES:
            self.fields['private_participants'].queryset = (
                Player.objects.all().order_by('name')
            )
        else:
            self.fields['private_participants'].queryset = Player.objects.none()
            self.fields['private_participants'].help_text = (
                "In doubles, players enter themselves with a partner, "
                "so the cup has to be open to the club."
            )

        # Make registration_deadline required only for public championships
        if self.instance and not self.instance.is_public:
            self.fields['registration_deadline'].required = False

    def clean(self):
        """Each rule names the field its message belongs beside (KAN-184)."""
        cleaned_data = super().clean()
        is_public = cleaned_data.get('is_public')
        registration_deadline = cleaned_data.get('registration_deadline')
        start_date = cleaned_data.get('start_date')
        private_participants = cleaned_data.get('private_participants')
        max_participants = cleaned_data.get('max_participants')

        # Validate registration deadline for public championships
        if is_public and not registration_deadline:
            raise forms.ValidationError(
                {"registration_deadline": "Registration deadline is required for an open cup"}
            )

        # Validate dates
        if registration_deadline and start_date:
            if registration_deadline >= start_date:
                raise forms.ValidationError(
                    {"registration_deadline": "Registration deadline must be before the start date"}
                )

        # Validate start date is in the future
        if start_date:
            from django.utils import timezone
            if start_date < timezone.now().date():
                raise forms.ValidationError(
                    {"start_date": "The start date must be in the future"}
                )

        # Validate private championship has participants
        if not is_public:
            if not private_participants or private_participants.count() < 2:
                raise forms.ValidationError(
                    {"private_participants": "A private cup must have at least 2 players"}
                )
            if private_participants.count() > max_participants:
                raise forms.ValidationError(
                    {"max_participants": f"Number of players ({private_participants.count()}) exceeds maximum ({max_participants})"}
                )

        return cleaned_data


class ChampionshipEditForm(ScopedChoicesMixin, StyledFormMixin, forms.ModelForm):
    """Form for editing championship details (limited fields)"""

    scoped_choice_fields = ("location",)

    class Meta:
        model = Championship
        fields = ['name', 'description', 'location', 'status']
        widgets = {
            'name': forms.TextInput(),
            'description': forms.Textarea(attrs={
                'rows': 4
            }),
            'location': forms.Select(),
            'status': forms.Select()
        }
        help_texts = {'name': '', 'description': '', 'location': ''}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The words the cup's page uses, not the admin's.
        self.fields["status"].choices = list(STATUS_WORDS.items())


class PlayerForm(StyledFormMixin, forms.ModelForm):
    """Add a player, or edit one."""

    class Meta:
        model = Player
        fields = ["name", "nickname", "playing_style", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 4})}
        help_texts = {
            "nickname": "Shown instead of the name",
            "notes": "Strengths, weaknesses, etc. Shown on the player's page.",
        }


class ChampionshipFilterForm(StyledFormMixin, forms.Form):
    """Which cups the list shows (KAN-180).

    `?status=` takes the groups below or one raw status, which older links use;
    a raw status is offered only while it is the one in use. An unknown value
    means "all", in the list as in the form.
    """

    STATUS_GROUPS = [
        ("all", "All"),
        ("upcoming", "Upcoming"),
        ("in_progress", "Running"),
        ("past", "Past"),
    ]
    PARTICIPATION = [
        ("all", "All cups"),
        ("my_championships", "My cups"),
        ("public", "Public only"),
    ]

    status = forms.ChoiceField(label="Status", choices=STATUS_GROUPS, required=False)
    participation = forms.ChoiceField(label="Show", choices=PARTICIPATION, required=False)

    def __init__(self, params=None):
        params = params or {}
        status = params.get("status", "all")
        groups = dict(self.STATUS_GROUPS)
        extra = [
            choice for choice in Championship.Status.choices
            if choice[0] == status and status not in groups
        ]
        if not extra and status not in groups:
            status = "all"
        participation = params.get("participation", "all")
        if participation not in dict(self.PARTICIPATION):
            participation = "all"
        super().__init__({"status": status, "participation": participation})
        self.fields["status"].choices = self.STATUS_GROUPS + extra


class ChampionshipPartnerForm(ScopedChoicesMixin, StyledFormMixin, forms.Form):
    """Who you enter a doubles championship with. Renders the choice only;
    ChampionshipRegisterView and `register_entry` decide.

    ``unavailable``: ids of the players who cannot be picked (you, and whoever
    has entered already).
    """

    scoped_choice_fields = ("partner",)

    partner = forms.ModelChoiceField(
        Player.objects.none(), label="Your partner", empty_label="Choose a partner"
    )

    def __init__(self, *args, unavailable=(), **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["partner"]
        field.queryset = field.queryset.exclude(pk__in=unavailable)


class ScheduledMatchEditForm(ScopedChoicesMixin, StyledFormMixin, forms.ModelForm):
    """Form for editing scheduled match date/time (championship organizer use)."""

    scoped_choice_fields = ("location",)

    class Meta:
        model = ScheduledMatch
        fields = ['scheduled_date', 'scheduled_time', 'location']
        labels = {'scheduled_date': 'Date', 'scheduled_time': 'Time'}
        help_texts = {'scheduled_date': '', 'scheduled_time': ''}
        widgets = {
            'scheduled_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'scheduled_time': forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'),
            'location': forms.Select()
        }


class ClubSettingsForm(ScopedChoicesMixin, StyledFormMixin, forms.ModelForm):
    """Edit the club's own identity.

    Deliberately does NOT expose `slug`. It is baked into invite links and
    cache namespaces, so letting an admin change it turns every outstanding
    invite into a 404 for no visible benefit.
    """

    class Meta:
        model = Club
        fields = ["name", "description"]
        labels = {"name": "Club name"}
        help_texts = {
            "description": "Shown to members. Optional.",
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }


class ClubRoleForm(StyledFormMixin, forms.Form):
    """One member's role, drawn once per row of the club settings.

    For rendering: `ClubMemberRoleView` reads and checks the posted value.
    """

    role = forms.ChoiceField(choices=ClubRole.choices)


class ClubInviteForm(StyledFormMixin, forms.Form):
    """Options for a new invite link.

    Defaults are the cautious ones: two weeks, single use. A link forwarded to
    the wrong person is the expected failure mode, not an exotic one, so the
    default should be the one that limits the blast radius.
    """

    valid_for_days = forms.TypedChoiceField(
        choices=[(1, "1 day"), (7, "1 week"), (14, "2 weeks"), (30, "30 days")],
        coerce=int,
        initial=14,
        label="Valid for",
    )
    max_uses = forms.IntegerField(
        min_value=1,
        max_value=100,
        required=False,
        initial=1,
        label="Maximum uses",
        help_text="Leave blank for unlimited uses until it expires.",
    )
    note = forms.CharField(
        max_length=120,
        required=False,
        label="Note",
        help_text="Who is this for? For your records only.",
    )


# The leaderboard's "Show" sizes. The legacy (flag-off) template still
# hand-writes these; the seasons table renders this field instead.
TOP_X_CHOICES = [("10", "Top 10"), ("20", "Top 20"), ("50", "Top 50"), ("100", "Top 100")]
DEFAULT_TOP_X = "10"


class LeaderboardScopeForm(StyledFormMixin, forms.Form):
    """Season, format and size for the seasons leaderboard (KAN-48).

    Bound to the cleaned values, never to raw GET data, so the widgets render
    exactly the scope the view resolved -- a garbage or foreign `season` id
    falls back to the default and the select shows the default. Seasons come
    from the view (the active club's, explicitly), not from a class-body
    queryset evaluated at import time.
    """

    season = forms.ChoiceField(label="Season")
    format = forms.ChoiceField(label="Format", choices=[])
    top_x = forms.ChoiceField(label="Show", choices=TOP_X_CHOICES)

    def __init__(self, *args, seasons=(), current=None, all_time_value="all", **kwargs):
        from .models import RatingFormat

        super().__init__(*args, **kwargs)
        self.fields["season"].choices = [
            (str(s.pk), f"{s.name} (current)" if s == current else s.name)
            for s in seasons
        ] + [(all_time_value, "All-time")]
        self.fields["format"].choices = RatingFormat.choices


class HeadToHeadForm(ScopedChoicesMixin, StyledFormMixin, forms.Form):
    """Which two players the head-to-head page compares (KAN-176).

    Renders the GET form only; the view reads the ids itself, because a link
    with an unknown player is a 404, not a form error. Neither is required:
    the page answers a missing or repeated player in words.
    """

    scoped_choice_fields = ("player1", "player2")

    player1 = forms.ModelChoiceField(
        Player.objects.none(), label="First player", required=False,
        empty_label="Choose a player",
    )
    player2 = forms.ModelChoiceField(
        Player.objects.none(), label="Second player", required=False,
        empty_label="Choose a player",
    )


class LiveLobbyForm(forms.Form):
    """What the match form's "Score live with a shared link" button posts
    (KAN-151): the match length and where, and nothing about the opponent.

    The whole match form is submitted (the button uses ``formaction``), so
    the other fields are simply ignored. ``is_double`` is read only to refuse
    doubles, which shared scoring does not do yet.
    """

    best_of = _best_of_field()
    location = forms.ModelChoiceField(queryset=Location.objects.none(), required=False)
    is_double = forms.NullBooleanField(required=False)
    # KAN-157: "Let anyone in the club join", rendered checked. An unchecked
    # box posts nothing, so a missing field means off: fail closed.
    open_to_club = forms.BooleanField(required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Location's default manager is not club-scoped, so scope it here:
        # a lobby must not point at another club's table.
        from .managers import scope_to_active_club

        self.fields["location"].queryset = scope_to_active_club(Location.objects.all())
