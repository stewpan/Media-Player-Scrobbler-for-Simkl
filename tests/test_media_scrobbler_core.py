"""Unit tests for the deterministic core logic in MediaScrobbler.

Covers percentage/completion math, scrobble-payload construction across media
types, pause detection, file-change detection and the display suffix — all
without network or a running player.
"""
import pytest

from simkl_mps.media_scrobbler import MediaScrobbler

WATCHED_AT = "2025-01-01T00:00:00Z"


@pytest.fixture
def scrobbler(tmp_path):
    return MediaScrobbler(app_data_dir=tmp_path, client_id="cid", access_token="token")


# --- _calculate_percentage ----------------------------------------------------

def test_percentage_position_based(scrobbler):
    scrobbler.current_position_seconds = 50
    scrobbler.total_duration_seconds = 100
    assert scrobbler._calculate_percentage(use_position=True) == 50.0


def test_percentage_accumulated(scrobbler):
    scrobbler.current_position_seconds = None
    scrobbler.total_duration_seconds = 120
    scrobbler.watch_time = 90
    assert scrobbler._calculate_percentage(use_accumulated=True) == 75.0


def test_percentage_capped_at_100(scrobbler):
    scrobbler.current_position_seconds = 130
    scrobbler.total_duration_seconds = 100
    assert scrobbler._calculate_percentage(use_position=True) == 100


def test_percentage_zero_duration_returns_none(scrobbler):
    scrobbler.current_position_seconds = 10
    scrobbler.total_duration_seconds = 0
    assert scrobbler._calculate_percentage(use_position=True) is None


# --- is_complete --------------------------------------------------------------

def test_is_complete_meets_threshold(scrobbler):
    scrobbler.currently_tracking = "Some Movie"
    scrobbler.completed = False
    scrobbler.completion_threshold = 80
    scrobbler.current_position_seconds = 80
    scrobbler.total_duration_seconds = 100
    assert scrobbler.is_complete() is True


def test_is_complete_below_threshold_override(scrobbler):
    scrobbler.currently_tracking = "Some Movie"
    scrobbler.completed = False
    scrobbler.completion_threshold = 80
    scrobbler.current_position_seconds = 80
    scrobbler.total_duration_seconds = 100
    assert scrobbler.is_complete(threshold_override=90) is False


def test_is_complete_not_tracking(scrobbler):
    scrobbler.currently_tracking = None
    assert scrobbler.is_complete() is False


# --- runtime plausibility guard -----------------------------------------------

def test_is_complete_blocked_when_played_far_shorter_than_runtime(scrobbler):
    # A 9-minute file claiming to be a 90-minute film must NOT complete, even at 100%.
    scrobbler.currently_tracking = "Some Movie"
    scrobbler.completed = False
    scrobbler.completion_threshold = 80
    scrobbler.current_position_seconds = 540  # 9 min, 100% of the (wrong) file length
    scrobbler.total_duration_seconds = 540    # player/file says 9 min
    scrobbler.runtime_seconds = 90 * 60       # Simkl says 90 min
    assert scrobbler.is_complete() is False


def test_is_complete_allows_minor_runtime_difference(scrobbler):
    # An 88-min file of a 90-min film is plausible — must still complete.
    scrobbler.currently_tracking = "Some Movie"
    scrobbler.completed = False
    scrobbler.completion_threshold = 80
    scrobbler.current_position_seconds = 88 * 60
    scrobbler.total_duration_seconds = 88 * 60
    scrobbler.runtime_seconds = 90 * 60
    assert scrobbler.is_complete() is True


def test_is_complete_allows_longer_than_official_runtime(scrobbler):
    # Extended cut / trailing credits: longer than Simkl's runtime is fine.
    scrobbler.currently_tracking = "Some Movie"
    scrobbler.completed = False
    scrobbler.completion_threshold = 80
    scrobbler.current_position_seconds = 110 * 60
    scrobbler.total_duration_seconds = 120 * 60
    scrobbler.runtime_seconds = 90 * 60
    assert scrobbler.is_complete() is True


def test_is_complete_no_runtime_known_does_not_block(scrobbler):
    # Without an official runtime we can't tell — guard must stay out of the way.
    scrobbler.currently_tracking = "Some Movie"
    scrobbler.completed = False
    scrobbler.completion_threshold = 80
    scrobbler.current_position_seconds = 80
    scrobbler.total_duration_seconds = 100
    scrobbler.runtime_seconds = None
    assert scrobbler.is_complete() is True


# --- _build_add_to_history_payload --------------------------------------------

def test_payload_movie(scrobbler):
    scrobbler.simkl_id = 123
    scrobbler.media_type = "movie"
    payload = scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT)
    assert payload == {"movies": [{"ids": {"simkl": 123}, "watched_at": WATCHED_AT}]}


def test_payload_show_with_season_episode(scrobbler):
    scrobbler.simkl_id = 456
    scrobbler.media_type = "show"
    scrobbler.season = 2
    scrobbler.episode = 5
    scrobbler.movie_name = "Some Show"
    payload = scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT)
    assert payload == {
        "shows": [{
            "ids": {"simkl": 456},
            "seasons": [{"number": 2, "episodes": [{"number": 5, "watched_at": WATCHED_AT}]}],
        }]
    }


def test_payload_show_season_override_for_season_specific_entry(scrobbler):
    # A season-specific Simkl entry (title says "Season 3") catalogs episodes
    # under season 1, so the scrobble season is overridden to 1.
    scrobbler.simkl_id = 789
    scrobbler.media_type = "show"
    scrobbler.season = 3
    scrobbler.episode = 4
    scrobbler.movie_name = "Jujutsu Kaisen Season 3"
    payload = scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT)
    assert payload["shows"][0]["seasons"][0]["number"] == 1


def test_payload_show_missing_season_episode_returns_none(scrobbler):
    scrobbler.simkl_id = 456
    scrobbler.media_type = "show"
    scrobbler.season = None
    scrobbler.episode = None
    assert scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT) is None


def test_payload_anime_without_season(scrobbler):
    # No season -> episodes nested directly under the show (OVA-style).
    scrobbler.simkl_id = 321
    scrobbler.media_type = "anime"
    scrobbler.season = None
    scrobbler.episode = 3
    scrobbler.movie_name = "Some Anime"
    payload = scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT)
    assert payload == {
        "shows": [{
            "ids": {"simkl": 321},
            "episodes": [{"number": 3, "watched_at": WATCHED_AT}],
        }]
    }


def test_payload_anime_with_season_nests_under_season(scrobbler):
    scrobbler.simkl_id = 321
    scrobbler.media_type = "anime"
    scrobbler.season = 2
    scrobbler.episode = 3
    scrobbler.movie_name = "Some Anime"
    payload = scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT)
    assert payload["shows"][0]["seasons"][0]["number"] == 2
    assert payload["shows"][0]["seasons"][0]["episodes"] == [
        {"number": 3, "watched_at": WATCHED_AT}
    ]


def test_payload_no_simkl_id_returns_none(scrobbler):
    scrobbler.simkl_id = None
    scrobbler.media_type = "movie"
    assert scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT) is None


def test_payload_invalid_simkl_id_returns_none(scrobbler):
    scrobbler.simkl_id = "not-an-int"
    scrobbler.media_type = "movie"
    assert scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT) is None


def test_payload_defaults_watched_at_to_utc_z(scrobbler):
    scrobbler.simkl_id = 123
    scrobbler.media_type = "movie"
    payload = scrobbler._build_add_to_history_payload()
    watched_at = payload["movies"][0]["watched_at"]
    assert watched_at.endswith("Z")
    assert "+00:00" not in watched_at


# --- _detect_pause ------------------------------------------------------------

@pytest.mark.parametrize("title, expected", [
    ("Movie.mkv - Paused - VLC", True),
    ("Movie.mkv [Paused]", True),
    ("Movie.mkv - pause", True),
    ("Movie.mkv - VLC media player", False),
])
def test_detect_pause(scrobbler, title, expected):
    assert scrobbler._detect_pause({"title": title}) is expected


def test_detect_pause_no_title(scrobbler):
    assert scrobbler._detect_pause(None) is False
    assert scrobbler._detect_pause({}) is False


# --- _has_media_file_changed (staticmethod) -----------------------------------

def test_file_changed_true_on_different_basename():
    assert MediaScrobbler._has_media_file_changed("/a/S01E01.mkv", "/a/S01E02.mkv") is True


def test_file_changed_false_same_basename_case_insensitive():
    assert MediaScrobbler._has_media_file_changed("/a/Episode.MKV", "/b/episode.mkv") is False


def test_file_changed_false_on_missing_input():
    assert MediaScrobbler._has_media_file_changed(None, "/a/x.mkv") is False
    assert MediaScrobbler._has_media_file_changed("/a/x.mkv", None) is False


# --- _build_episode_display_suffix --------------------------------------------

def test_display_suffix_show(scrobbler):
    scrobbler.media_type = "show"
    scrobbler.display_season = 3
    scrobbler.display_episode = 5
    scrobbler.season = None
    scrobbler.episode = None
    assert scrobbler._build_episode_display_suffix() == " S03E05"


def test_display_suffix_movie_is_empty(scrobbler):
    scrobbler.media_type = "movie"
    assert scrobbler._build_episode_display_suffix() == ""


# --- file-search result validation --------------------------------------------

def test_titles_roughly_match_rejects_unrelated():
    # Regression: Simkl /search/file returned "ZB1's ROCK Festival" for an Avatar file.
    assert MediaScrobbler._titles_roughly_match("Avatar The Last Airbender", "ZB1's ROCK Festival") is False


@pytest.mark.parametrize("expected, candidate", [
    ("Avatar The Last Airbender", "Avatar: The Last Airbender"),  # punctuation variant
    ("The Office US", "The Office"),                              # extra word
    ("Game of Thrones", "Game of Thrones"),                      # exact
])
def test_titles_roughly_match_accepts_variants(expected, candidate):
    assert MediaScrobbler._titles_roughly_match(expected, candidate) is True


def test_titles_roughly_match_unknown_does_not_reject():
    # Missing data must not cause a false rejection.
    assert MediaScrobbler._titles_roughly_match("", "ZB1's ROCK Festival") is True
    assert MediaScrobbler._titles_roughly_match("Avatar", "") is True


def test_title_from_filename(scrobbler):
    fn = "/tv/Avatar - The Last Airbender (2024) - S02E06 - The Parable [WEBDL-1080p]-FLUX.mkv"
    assert "Last Airbender" in scrobbler._title_from_filename(fn, None)


# --- match-confidence guard ---------------------------------------------------

def test_match_confidence_rejects_unrelated(scrobbler):
    assert scrobbler._match_is_confident(
        "Avatar The Last Airbender S02E05.mkv", "movie", "ZB1's ROCK Festival") is False


@pytest.mark.parametrize("inp, mtype, result", [
    ("Avatar The Last Airbender (2024).mkv", "movie", "Avatar: The Last Airbender"),
    ("Breaking Bad S01E01.mkv", "show", "Breaking Bad"),
])
def test_match_confidence_accepts_related(scrobbler, inp, mtype, result):
    assert scrobbler._match_is_confident(inp, mtype, result) is True


def test_match_confidence_skips_anime_alt_titles(scrobbler):
    # English filename, Japanese Simkl title -> anime is exempt, must not be rejected.
    assert scrobbler._match_is_confident(
        "Attack on Titan S01E01.mkv", "anime", "Shingeki no Kyojin") is True


# --- placeholder file-search fallback -------------------------------------------

def _placeholder_result():
    # What Simkl /search/file returns for brand-new episodes its file
    # recognition doesn't know yet (observed in the wild: Title='.', Year=0).
    return {"show": {"title": ".", "year": 0, "ids": {"simkl": 0}}}


def test_placeholder_file_search_falls_back_to_title_search(scrobbler, monkeypatch):
    import simkl_mps.media_scrobbler as ms
    monkeypatch.setattr(ms, "search_file", lambda *a, **k: _placeholder_result())
    monkeypatch.setattr(ms, "is_internet_connected", lambda: True)

    calls = []
    scrobbler._identify_movie = lambda title: calls.append(title)
    scrobbler.currently_tracking = "Mushoku Tensei Jobless Reincarnation (2021) S03E01"

    scrobbler._identify_media_from_filepath("/media/anime/Mushoku Tensei - S03E01 - 050 - TBA.mkv")

    assert calls == ["Mushoku Tensei Jobless Reincarnation (2021) S03E01"]
    assert scrobbler.simkl_id is None  # placeholder must never be accepted/cached


def test_placeholder_file_search_without_tracking_stores_guessit_fallback(scrobbler, monkeypatch):
    import simkl_mps.media_scrobbler as ms
    monkeypatch.setattr(ms, "search_file", lambda *a, **k: _placeholder_result())
    monkeypatch.setattr(ms, "is_internet_connected", lambda: True)

    stored = []
    scrobbler._store_guessit_fallback_data = lambda *a, **k: stored.append(a)
    scrobbler.currently_tracking = None

    scrobbler._identify_media_from_filepath("/media/anime/Mushoku Tensei - S03E01 - 050 - TBA.mkv")

    assert len(stored) == 1
    assert scrobbler.simkl_id is None


# --- resolver result processing (type + S/E propagation) ------------------------

def _resolver_result(item_type):
    # Shape produced by _identify_movie for a season-resolver match: the raw
    # search item (whose 'type' the resolver overrides) wrapped under 'show',
    # with NO 'episode' object (only /search/file returns one).
    return {"show": {
        "title": "Mushoku Tensei III: Isekai Ittara Honki Dasu",
        "year": 2026,
        "type": item_type,
        "ids": {"simkl": 2832226},
    }}


def test_resolver_result_uses_se_hints_and_anime_type(scrobbler):
    scrobbler.currently_tracking = "Mushoku Tensei Jobless Reincarnation (2021) S03E01"
    scrobbler._process_simkl_search_result(
        _resolver_result("anime"),
        "Mushoku Tensei Jobless Reincarnation (2021) S03E01",
        "cache-key", "simkl_search_resolver_anime",
        season_hint=3, episode_hint=1,
    )
    assert scrobbler.simkl_id == 2832226
    assert scrobbler.media_type == "anime"
    assert (scrobbler.season, scrobbler.episode) == (3, 1)
    # The whole point: a valid payload must now be constructible.
    payload = scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT)
    assert payload is not None
    # Season-specific entry ("III" = season 3) catalogs episodes under season 1.
    assert payload["shows"][0]["seasons"][0]["number"] == 1
    assert payload["shows"][0]["seasons"][0]["episodes"][0]["number"] == 1


def test_search_item_endpoint_type_tv_normalized_to_show(scrobbler):
    scrobbler.currently_tracking = "Some Show S01E02"
    result = {"show": {"title": "Some Show", "year": 2020, "type": "tv",
                       "ids": {"simkl": 111}}}
    scrobbler._process_simkl_search_result(
        result, "Some Show S01E02", "cache-key", "simkl_search_resolver_show",
        season_hint=1, episode_hint=2,
    )
    assert scrobbler.media_type == "show"
    assert (scrobbler.season, scrobbler.episode) == (1, 2)
    assert scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT) is not None


def test_file_search_episode_object_beats_hints(scrobbler):
    # /search/file provides an authoritative episode object; hints must not override it.
    scrobbler.currently_tracking = "Some Show S01E02"
    result = {"show": {"title": "Some Show", "year": 2020, "type": "show",
                       "ids": {"simkl": 111}},
              "episode": {"season": 4, "episode": 9}}
    scrobbler._process_simkl_search_result(
        result, "Some Show S01E02", "cache-key", "simkl_search_file",
        season_hint=1, episode_hint=2,
    )
    assert (scrobbler.season, scrobbler.episode) == (4, 9)


def test_cached_tv_type_normalized_and_se_backfilled(scrobbler):
    # A stale cache entry written by 2.8.6 (type='tv', no S/E) must be repaired on load.
    scrobbler.currently_tracking = "Mushoku Tensei Jobless Reincarnation (2021) S03E01"
    scrobbler._season_guess_from_filename = 3
    scrobbler._episode_guess_from_filename = 1
    scrobbler._apply_cached_info_to_state({
        "simkl_id": 2832226,
        "movie_name": "Mushoku Tensei III: Isekai Ittara Honki Dasu",
        "type": "tv",
    })
    assert scrobbler.media_type == "show"
    assert (scrobbler.season, scrobbler.episode) == (3, 1)
    assert scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT) is not None


# --- episodes must not be identified as something else (2.8.8) -------------------

RE_ZERO = "Re - ZERO, Starting Life in Another World (2016) - S04E13 - 079 - TBA [CR WEBDL-1080p]-Erai-raws.mkv"
MUSHOKU = "Mushoku Tensei - Jobless Reincarnation (2021) - S02E{:02d} - Title [CR WEBDL-1080p].mkv"
RE_MOVIE = {"type": "movie", "movie": {"title": "...Re", "year": 2016, "ids": {"simkl": 706736}}}


@pytest.fixture
def online(monkeypatch):
    """Simkl reachable, but only through what a test provides."""
    import simkl_mps.media_scrobbler as ms
    monkeypatch.setattr(ms, "is_internet_connected", lambda: True)
    monkeypatch.setattr(ms, "get_show_details", lambda *a, **k: None)
    monkeypatch.setattr(ms, "resolve_season_entry", lambda *a, **k: None)
    monkeypatch.setattr(ms, "search_file", lambda *a, **k: None)

    def no_movie_search(*a, **k):
        raise AssertionError("an episode must not be searched as a movie")
    monkeypatch.setattr(ms, "search_movie", no_movie_search)
    return monkeypatch


def _resolved(simkl_id, episode, title="Resolved Anime"):
    return {"simkl_id": simkl_id, "title": title, "type": "anime", "season": 1, "episode": episode,
            "raw_result": {"title": title, "year": 2024, "ids": {"simkl": simkl_id}}}


@pytest.mark.parametrize("path, sent", [
    ("/Users/me/Movies/" + RE_ZERO, RE_ZERO),
    ("C:\\TV\\Show.Name.S01.E02.mkv", "Show.Name.S01.E02.mkv"),
    ("/tv/24/24 - S01E02.mkv", "24 - S01E02.mkv"),
    # Without a show name in the filename, the folders are needed
    ("/tv/Breaking Bad/Season 01/S01E02.mkv", "/tv/Breaking Bad/Season 01/S01E02.mkv"),
    ("/tv/Breaking Bad/Season 01/[Group] S01E02.mkv", "/tv/Breaking Bad/Season 01/[Group] S01E02.mkv"),
    ("/movies/Inception (2010).mkv", "/movies/Inception (2010).mkv"),
])
def test_file_search_sends_filename_without_folders(path, sent, monkeypatch):
    # Regression: with folders in front, Simkl identified this Re:ZERO episode as "...Re".
    import simkl_mps.simkl_api as api
    posted = {}

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {}
    monkeypatch.setattr(api, "is_internet_connected", lambda: True)
    monkeypatch.setattr(api.requests, "post", lambda url, headers, json: posted.update(json) or Response())
    api.search_file(path, "cid")
    assert posted == {"file": sent}


@pytest.mark.parametrize("expected, candidate, match", [
    ("Re ZERO, Starting Life in Another World", "...Re", False),
    ("The Bear", "The Wire", False),          # only a stopword in common
    ("Up", "Up", True),
    ("FROM", "From", True),
    ("Avatar", "Avatar: The Last Airbender", True),
])
def test_titles_roughly_match_short_titles(expected, candidate, match):
    assert MediaScrobbler._titles_roughly_match(expected, candidate) is match


def test_movie_is_never_confident_for_an_episode(scrobbler):
    assert scrobbler._match_is_confident("Justice League - S01E02.mkv", "movie", "Justice League") is False
    # TVDB files movies as specials, so season 0 can be one
    assert scrobbler._match_is_confident("Justice League - S00E02.mkv", "movie", "Justice League") is True


def test_movie_result_for_episode_falls_back_to_resolver(scrobbler, online):
    import simkl_mps.media_scrobbler as ms
    online.setattr(ms, "search_file", lambda *a, **k: RE_MOVIE)
    online.setattr(ms, "resolve_season_entry", lambda *a, **k: _resolved(2743422, 13))

    scrobbler._start_new_media_item(
        "Re ZERO, Starting Life in Another World (2016) S04E13", "/m/" + RE_ZERO, "episode",
        {"title": "Re", "season": 4, "episode": 13, "type": "episode"})

    assert (scrobbler.simkl_id, scrobbler.media_type) == (2743422, "anime")
    assert (scrobbler.season, scrobbler.episode) == (1, 13)             # what is scrobbled
    assert (scrobbler.display_season, scrobbler.display_episode) == (4, 13)  # what is shown


def test_bare_episode_filename_is_checked_against_its_folders(scrobbler):
    result = {"type": "episode", "show": {"title": "Breaking Bad", "year": 2008, "ids": {"simkl": 11121}},
              "episode": {"season": 1, "episode": 2}}
    assert scrobbler._file_result_problem(result, "/tv/Breaking Bad/Season 01/S01E02 - Cat's in the Bag.mkv") is None
    assert scrobbler._file_result_problem(result, "/tv/The Wire/Season 01/S01E02.mkv")


def test_title_only_file_result_is_not_combined_with_filename_numbers(scrobbler, online):
    # Regression: Simkl recognized just a title for "One Piece (1999)" and returned the 2023 series.
    # The filename's season/episode were then added to it.
    import simkl_mps.media_scrobbler as ms
    online.setattr(ms, "search_file", lambda *a, **k: {
        "type": "show", "show": {"title": "ONE PIECE", "year": 2023, "ids": {"simkl": 1482762}}})
    online.setattr(ms, "resolve_season_entry", lambda *a, **k: _resolved(38636, 1050, "One Piece"))
    scrobbler._start_new_media_item(
        "One Piece (1999) S21E159", "/m/One Piece (1999) - S21E159 - 1050 - Title.mkv", "episode",
        {"title": "One Piece", "season": 21, "episode": 159, "type": "episode"})
    assert (scrobbler.simkl_id, scrobbler.season, scrobbler.episode) == (38636, 1, 1050)


@pytest.mark.parametrize("filename, show, rejected", [
    ("Sherlock (2010) - S02E01 - X.mkv", {"title": "SHErlock", "year": 2023, "ids": {"simkl": 2466805}}, True),
    ("Sherlock.2010.S02E01.1080p.mkv", {"title": "SHErlock", "year": 2023, "ids": {"simkl": 2466805}}, True),
    ("Avatar - The Last Airbender (2024) - S01E06.mkv",
     {"title": "Avatar: The Last Airbender", "year": 2005, "ids": {"simkl": 4390}}, True),
    ("Fruits Basket (2001) - S01E03.mkv", {"title": "Fruits Basket", "year": 2019, "ids": {"simkl": 1, "mal": "2"}}, True),
    # Sources can differ by a year, later anime seasons have their own year, and no year says nothing
    ("Persona (2018) - S01E03.mkv", {"title": "Persona", "year": 2019, "ids": {"simkl": 1}}, False),
    ("Overlord (2015) - S04E07.mkv", {"title": "Overlord IV", "year": 2022, "ids": {"simkl": 1, "mal": "2"}}, False),
    ("Sherlock - S02E01.mkv", {"title": "Sherlock", "year": 2010, "ids": {"simkl": 20953}}, False),
])
def test_file_result_from_another_year_is_another_version(scrobbler, filename, show, rejected):
    # Regression: Simkl's file search ignores the year, so "Avatar (2005)" was scrobbled as the 2024 series.
    result = {"type": "episode", "show": show, "episode": {"season": 1, "episode": 1}}
    assert bool(scrobbler._file_result_problem(result, "/tv/" + filename)) is rejected


def test_cached_match_with_another_version_is_dropped(scrobbler):
    entry = {"simkl_id": 1398568, "movie_name": "Avatar: The Last Airbender", "type": "show", "season": 2, "episode": 6}
    key = "avatar - the last airbender (2005) - s02e06.mkv"
    assert not scrobbler._cached_info_fits(key, {**entry, "year": 2024})
    assert scrobbler._cached_info_fits(key, {**entry, "year": 2005})


def test_unresolvable_episode_is_not_identified(scrobbler, online):
    import simkl_mps.media_scrobbler as ms
    online.setattr(ms, "search_file", lambda *a, **k: RE_MOVIE)
    scrobbler._start_new_media_item(
        "Re ZERO, Starting Life in Another World (2016) S04E13", "/m/" + RE_ZERO, "episode",
        {"title": "Re", "season": 4, "episode": 13, "type": "episode"})
    assert scrobbler.simkl_id is None


def test_split_season_scrobbles_episode_of_the_part(scrobbler, online):
    import simkl_mps.media_scrobbler as ms
    online.setattr(ms, "resolve_season_entry",
                   lambda *a, **k: _resolved(2204668, 10, "Mushoku Tensei II: Isekai Ittara Honki Dasu"))
    scrobbler._start_new_media_item(
        "Mushoku Tensei Jobless Reincarnation (2021) S02E22", "/m/" + MUSHOKU.format(22), "episode",
        {"title": "Mushoku Tensei", "season": 2, "episode": 22, "type": "episode"})
    show = scrobbler._build_add_to_history_payload(watched_at=WATCHED_AT)["shows"][0]
    assert show["ids"] == {"simkl": 2204668}
    assert show["seasons"] == [{"number": 1, "episodes": [{"number": 10, "watched_at": WATCHED_AT}]}]


def test_season_zero_is_not_searched_as_season_one(scrobbler, online):
    import simkl_mps.media_scrobbler as ms
    seasons = []
    online.setattr(ms, "resolve_season_entry", lambda title, season, *a, **k: seasons.append(season))
    online.setattr(ms, "search_movie", lambda *a, **k: None)
    scrobbler._identify_movie("Some Show S00E01")
    assert seasons == [0, 0]


@pytest.mark.parametrize("title, parts", [
    ("Some Show S01E02", (True, "Some Show", 1, 2)),
    ("Some Show (2020) s01.e02 Extra", (True, "Some Show (2020)", 1, 2)),
    ("Some Show S01E01E02", (True, "Some Show", 1, 1)),
    ("Some Show 1x02", (True, "Some Show", 1, 2)),
    ("Some Show S03", (True, "Some Show", 3, None)),
    ("One Piece E1000", (False, "One Piece E1000", None, None)),  # a lone E code has at most three digits
    ("Inception", (False, "Inception", None, None)),
])
def test_split_episode_title(title, parts):
    assert MediaScrobbler._split_episode_title(title) == parts


# --- media cache ----------------------------------------------------------------

def test_playing_another_episode_does_not_overwrite_the_first(scrobbler):
    # Regression: S02E22 was scrobbled as E19 after S02E19 had been opened briefly.
    for episode in (22, 19):
        scrobbler.cache_media_info(MUSHOKU.format(episode), 1863030, "Mushoku Tensei II", "anime",
                                   season=1, episode=episode, season_display=2, episode_display=episode)
    assert scrobbler.media_cache.get(MUSHOKU.format(22))["episode"] == 22
    assert scrobbler.media_cache.get(MUSHOKU.format(19))["episode"] == 19


def test_show_level_update_keeps_episode_numbers(scrobbler):
    key = MUSHOKU.format(22)
    scrobbler.cache_media_info(key, 2204668, "Mushoku Tensei II", "anime", season=1, episode=10,
                               season_display=2, episode_display=22)
    # Simkl's show details carry season=2 for this entry, without an episode
    scrobbler.cache_media_info(key, 2204668, "Mushoku Tensei II", "anime", season=2, overview="Text")
    cached = scrobbler.media_cache.get(key)
    assert (cached["season"], cached["episode"], cached["overview"]) == (1, 10, "Text")


@pytest.mark.parametrize("key, info, fits", [
    (RE_ZERO, {"type": "movie"}, False),
    ("Inception (2010).mkv", {"type": "movie"}, True),
    ("Show - S00E01.mkv", {"type": "movie"}, True),
    ("Rick and Morty - S09E05.mkv", {"type": "show", "season": 9, "episode": 7}, False),
    ("Rick and Morty - S09E05.mkv", {"type": "show", "season": 9, "episode": 5}, True),
    ("Rick and Morty - S09E05E06.mkv", {"type": "show", "season": 9, "episode": 5, "episode_display": [5, 6]}, True),
    # Simkl's own numbers differ from the filename; the displayed ones must match it
    (MUSHOKU.format(22), {"type": "anime", "season": 1, "episode": 10, "season_display": 2, "episode_display": 22}, True),
    (MUSHOKU.format(22), {"type": "anime", "season": 2, "episode": 22, "season_display": 2, "episode_display": 22}, False),
    ("the bear (2022) s05e02", {"type": "tv"}, False),
])
def test_cached_info_must_fit_the_episode(key, info, fits):
    assert MediaScrobbler._cached_info_fits(key, {"simkl_id": 1, **info}) is fits


def test_wrong_cached_movie_is_dropped_and_reidentified(scrobbler, online):
    import simkl_mps.media_scrobbler as ms
    scrobbler.media_cache.set(RE_ZERO, {"simkl_id": 706736, "movie_name": "...Re", "type": "movie"})
    online.setattr(ms, "resolve_season_entry", lambda *a, **k: _resolved(2743422, 13))
    scrobbler._start_new_media_item(
        "Re ZERO, Starting Life in Another World (2016) S04E13", "/m/" + RE_ZERO, "episode",
        {"title": "Re", "season": 4, "episode": 13, "type": "episode"})
    assert scrobbler.simkl_id == 2743422
    assert scrobbler.media_cache.get(RE_ZERO) is None


def test_same_title_seasons_are_not_mixed_up_in_cache(scrobbler):
    # Every season of Jujutsu Kaisen may be titled the same, and each is numbered from S01E01.
    scrobbler.media_cache.set("jujutsu kaisen - s02e05.mkv", {
        "simkl_id": 1847578, "movie_name": "Jujutsu Kaisen", "type": "anime",
        "season": 1, "episode": 5, "season_display": 2, "episode_display": 5})
    assert scrobbler._find_cached_episode("Jujutsu Kaisen", 1, 5) is None
    assert scrobbler._find_cached_episode("Jujutsu Kaisen", 2, 5)["simkl_id"] == 1847578


# --- backlog --------------------------------------------------------------------

@pytest.mark.parametrize("file_result", [RE_MOVIE, _placeholder_result(), None])
def test_backlog_does_not_sync_an_episode_as_a_movie(scrobbler, online, file_result):
    import simkl_mps.media_scrobbler as ms
    searched = []
    online.setattr(ms, "search_file", lambda *a, **k: file_result)
    online.setattr(ms, "resolve_season_entry",
                   lambda title, season, episode, *a, **k: searched.append((title, season, episode)) or _resolved(2743422, 13))
    path = "/m/" + RE_ZERO
    ok, item, _ = scrobbler._resolve_backlog_item_identity(
        path, {"title": "Re", "type": "episode", "original_filepath": path})
    assert ok
    assert (item["simkl_id"], item["type"], item["season"], item["episode"]) == (2743422, "anime", 1, 13)
    assert searched == [("Re ZERO, Starting Life in Another World (2016)", 4, 13)]


# --- scrobbles must not get lost ----------------------------------------------

def _watch(scrobbler, episode, simkl_id=2204668):
    scrobbler.stop_tracking()
    scrobbler.currently_tracking = f"Mushoku Tensei S02E{episode + 12}"
    scrobbler.simkl_id, scrobbler.media_type = simkl_id, "anime"
    scrobbler.movie_name, scrobbler.season, scrobbler.episode = "Mushoku Tensei II", 1, episode
    scrobbler._attempt_add_to_history()


@pytest.mark.parametrize("connected", [True, False])
def test_failed_scrobbles_of_one_season_are_all_queued(scrobbler, monkeypatch, connected):
    # Regression: the queue was keyed on the Simkl ID, which all episodes of a season share.
    import simkl_mps.media_scrobbler as ms
    monkeypatch.setattr(ms, "is_internet_connected", lambda: connected)
    monkeypatch.setattr(ms, "add_to_history", lambda *a, **k: None)
    monkeypatch.setattr(ms, "is_rewatch", lambda *a, **k: False)
    for episode in (10, 11, 11):
        _watch(scrobbler, episode)
    queued = scrobbler.backlog_cleaner.get_pending().values()
    assert sorted((item["simkl_id"], item["season"], item["episode"]) for item in queued) == [
        (2204668, 1, 10), (2204668, 1, 11)]

    sent = []
    monkeypatch.setattr(ms, "is_internet_connected", lambda: True)
    monkeypatch.setattr(ms, "add_to_history", lambda payload, *a: sent.append(payload) or {"added": {}})
    monkeypatch.setattr(ms, "get_show_details", lambda *a, **k: {"title": "Mushoku Tensei II", "type": "anime"})
    scrobbler.process_backlog()
    assert sorted(p["shows"][0]["seasons"][0]["episodes"][0]["number"] for p in sent) == [10, 11]
    assert not scrobbler.backlog_cleaner.get_pending()


@pytest.mark.parametrize("attempts, days, kept", [(5, 2, True), (50, 29, True), (3, 40, True), (5, 31, False)])
def test_queue_gives_up_only_after_a_month(scrobbler, attempts, days, kept):
    # Regression: five failed attempts, about half an hour of outage, deleted the scrobble.
    from datetime import datetime, timedelta
    scrobbler.backlog_cleaner.add("1_s1e1", "Show", {"simkl_id": 1, "type": "show", "season": 1, "episode": 1})
    scrobbler.backlog_cleaner.update_item("1_s1e1", {
        "attempt_count": attempts, "timestamp": (datetime.now() - timedelta(days=days)).isoformat()})
    scrobbler.remove_failed_backlog_items()
    assert bool(scrobbler.backlog_cleaner.get_pending()) is kept


@pytest.mark.parametrize("media_type, played, runtime, sent", [
    ("movie", 9, 90, False),
    ("movie", 88, 90, True),
    ("anime", 2, 24, False),   # sample of an episode
    ("show", 6, 15, True),     # anthology: episodes are much shorter than the listed average
])
def test_short_file_is_not_scrobbled(scrobbler, monkeypatch, media_type, played, runtime, sent):
    # Regression: the guard was only in is_complete(), which playback never called.
    import simkl_mps.media_scrobbler as ms
    payloads = []
    monkeypatch.setattr(ms, "is_internet_connected", lambda: True)
    monkeypatch.setattr(ms, "is_rewatch", lambda *a, **k: False)
    monkeypatch.setattr(ms, "add_to_history", lambda payload, *a: payloads.append(payload) or {"added": {}})
    monkeypatch.setattr(scrobbler, "_store_in_watch_history", lambda *a, **k: None)
    scrobbler.currently_tracking = scrobbler.movie_name = "Some Title"
    scrobbler.simkl_id, scrobbler.media_type, scrobbler.season, scrobbler.episode = 1, media_type, 1, 1
    scrobbler.total_duration_seconds, scrobbler.runtime_seconds = played * 60, runtime * 60
    scrobbler.current_position_seconds = played * 60
    scrobbler.stop_tracking()
    assert bool(payloads) is sent


def test_movie_runtime_is_looked_up_for_the_guard(scrobbler, online):
    import simkl_mps.media_scrobbler as ms
    online.setattr(ms, "search_movie", lambda *a, **k: {
        "movie": {"title": "Inception", "year": 2010, "ids": {"simkl": 472214}}})
    online.setattr(ms, "get_movie_details", lambda *a, **k: {"title": "Inception", "runtime": 148})
    scrobbler._start_new_media_item("Inception (2010)", "/m/Inception (2010).mkv", "movie", {"title": "Inception"})
    assert (scrobbler.simkl_id, scrobbler.runtime_seconds) == (472214, 148 * 60)
