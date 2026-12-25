"""Tests for the season resolver and end-to-end Jujutsu Kaisen S03E04 resolution."""
import json
from unittest.mock import MagicMock, patch
import pytest

import simkl_mps.season_resolver as season_resolver
from simkl_mps.season_resolver import (
    get_episodes,
    locate_episode,
    resolve_season_entry,
    title_matches_season,
    clear_resolver_cache,
    _resolver_cache
)
from simkl_mps.media_scrobbler import MediaScrobbler


@pytest.fixture(autouse=True)
def clean_cache(tmp_path, monkeypatch):
    # Redirect the persistent cache to a temp dir so tests never touch the real
    # app data directory, and start each test from a clean, unloaded state.
    monkeypatch.setattr(season_resolver, "_CACHE_DIR_OVERRIDE", str(tmp_path))
    monkeypatch.setattr(season_resolver, "_disk_loaded", False)
    _resolver_cache.clear()
    season_resolver._recent_misses.clear()
    yield
    _resolver_cache.clear()
    season_resolver._recent_misses.clear()


def _anime_part(tvdb_season, first_tvdb_episode, count):
    """An anime entry's episode list as Simkl returns it: own numbering plus TVDB's."""
    return [
        {"season": None, "episode": n, "type": "episode",
         "tvdb": {"season": tvdb_season, "episode": first_tvdb_episode + n - 1}}
        for n in range(1, count + 1)
    ]


def _special(n):
    return {"season": 0, "episode": n, "type": "special", "tvdb": None}


# Season 2 of Mushoku Tensei is two Simkl entries with the same main title.
MUSHOKU = [
    {"title": "Mushoku Tensei II: Isekai Ittara Honki Dasu", "title_en": "Mushoku Tensei: Jobless Reincarnation Season 2",
     "year": 2023, "type": "tv", "ids": {"simkl_id": 1863030}},
    {"title": "Mushoku Tensei II: Isekai Ittara Honki Dasu",
     "title_en": "Mushoku Tensei: Jobless Reincarnation Season 2 Part 2",
     "year": 2024, "type": "tv", "ids": {"simkl_id": 2204668}},
    {"title": "Mushoku Tensei: Isekai Ittara Honki Dasu", "title_en": "Mushoku Tensei: Jobless Reincarnation Part 2",
     "year": 2021, "type": "tv", "ids": {"simkl_id": 1524389}},
]
MUSHOKU_EPISODES = {
    1863030: _anime_part(2, 1, 12) + [_special(1), _special(2)],
    2204668: _anime_part(2, 13, 12) + [_special(1)],
    1524389: _anime_part(1, 12, 12),
}
MUSHOKU_TITLE = "Mushoku Tensei Jobless Reincarnation (2021)"


def test_title_matches_season():
    # Exact season label matches
    assert title_matches_season("Jujutsu Kaisen Season 3", 3) is True
    assert title_matches_season("Jujutsu Kaisen 3rd Season", 3) is True
    assert title_matches_season("Jujutsu Kaisen S3", 3) is True
    assert title_matches_season("Jujutsu Kaisen S03", 3) is True
    assert title_matches_season("Jujutsu Kaisen Part 3", 3) is True
    assert title_matches_season("Jujutsu Kaisen III", 3) is True
    assert title_matches_season("Jujutsu Kaisen Third Season", 3) is True
    
    # Non-matching
    assert title_matches_season("Jujutsu Kaisen Season 2", 3) is False
    assert title_matches_season("Jujutsu Kaisen", 3) is False


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_resolve_season_entry_exact_match(mock_episodes, mock_search):
    mock_episodes.return_value = [{"episode": n} for n in range(1, 13)]
    
    # Mock search results representing Jujutsu Kaisen seasons
    mock_search.side_effect = [
        # Results for query 'Jujutsu Kaisen Season 3'
        [
            {
                "title": "Jujutsu Kaisen Season 3",
                "ids": {
                    "simkl": 333333
                }
            }
        ],
        # Results for query 'Jujutsu Kaisen 3rd Season'
        [],
        # Results for query 'Jujutsu Kaisen'
        [
            {
                "title": "Jujutsu Kaisen",
                "ids": {
                    "simkl": 111111
                }
            },
            {
                "title": "Jujutsu Kaisen 2nd Season",
                "ids": {
                    "simkl": 222222
                }
            }
        ]
    ]

    result = resolve_season_entry(
        title="Jujutsu Kaisen",
        season=3,
        episode=4,
        client_id="cid",
        access_token="token",
        media_type="anime"
    )

    assert result is not None
    assert result["simkl_id"] == 333333
    assert result["title"] == "Jujutsu Kaisen Season 3"
    assert result["type"] == "anime"


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_resolve_season_entry_no_match_found(mock_episodes, mock_search):
    # If no results at all are returned by the search
    mock_search.return_value = []

    result = resolve_season_entry(
        title="Unknown Show",
        season=2,
        episode=1,
        client_id="cid",
        access_token="token",
        media_type="anime"
    )

    assert result is None


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes", return_value=[{"season": 2, "episode": 5, "type": "episode"}])
def test_resolve_prefers_matching_year(mock_episodes, mock_search):
    # "Avatar: The Last Airbender" exists as 2005 and 2024; the year must pick 2024.
    mock_search.side_effect = [
        [
            {"title": "Avatar: The Last Airbender", "year": 2005, "ids": {"simkl": 4390}},
            {"title": "Avatar: The Last Airbender", "year": 2024, "ids": {"simkl": 1398568}},
        ],
        [],
        [],
    ]
    result = resolve_season_entry("Avatar The Last Airbender (2024)", 2, 5, "cid", "token", media_type="show")
    assert result is not None
    assert result["simkl_id"] == 1398568  # the 2024 version, not 4390 (2005)


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_resolve_season_entry_verification_filtering(mock_get_episodes, mock_search):
    # Test case where one candidate fails verification and the resolver moves to the next valid one.
    # We search for Season 3.
    mock_search.return_value = [
        {
            "title": "Jujutsu Kaisen Season 3",
            "ids": {"simkl": 333}
        },
        {
            "title": "Jujutsu Kaisen Season 3 Special",
            "ids": {"simkl": 444}
        }
    ]
    
    # ID 333 has episodes 1,2,3 (episode 4 does not exist)
    # ID 444 has episodes 1,2,3,4 (episode 4 exists!)
    mock_get_episodes.side_effect = [
        [{"episode": 1}, {"episode": 2}, {"episode": 3}], # for ID 333
        [{"episode": 1}, {"episode": 2}, {"episode": 3}, {"episode": 4}] # for ID 444
    ]

    result = resolve_season_entry(
        title="Jujutsu Kaisen",
        season=3,
        episode=4,
        client_id="cid",
        access_token="token",
        media_type="anime"
    )

    # It should skip ID 333 because verification for episode 4 failed, and resolve to ID 444
    assert result is not None
    assert result["simkl_id"] == 444
    assert result["title"] == "Jujutsu Kaisen Season 3 Special"


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
@patch("simkl_mps.media_scrobbler.is_internet_connected", return_value=True)
def test_jujutsu_kaisen_s03e04_integration_end_to_end(mock_inet, mock_get_episodes, mock_search, tmp_path):
    # This is our integration test: Resolve Jujutsu Kaisen S03E04 end-to-end and assert correct ID and episode.
    
    # 1. Mock the search query calls
    # S03E04 will trigger clean_show_title = "Jujutsu Kaisen"
    # It will try queries: "Jujutsu Kaisen Season 3", "Jujutsu Kaisen 3rd Season", "Jujutsu Kaisen"
    def search_mock_side_effect(query, client_id, access_token, media_type):
        if "Season 3" in query:
            return [
                {
                    "title": "Jujutsu Kaisen Season 3",
                    "ids": {"simkl": 3333}
                }
            ]
        elif "3rd Season" in query:
            return []
        elif query == "Jujutsu Kaisen":
            return [
                {
                    "title": "Jujutsu Kaisen",
                    "ids": {"simkl": 1111}
                }
            ]
        return []
        
    mock_search.side_effect = search_mock_side_effect
    
    # 2. Mock episode lists
    # ID 3333 has episode 4
    # ID 1111 also has episode 4, but we prioritize 3333 because of season match
    def episodes_mock_side_effect(simkl_id, client_id, access_token, media_type):
        if simkl_id == 3333:
            return [{"episode": 1}, {"episode": 2}, {"episode": 3}, {"episode": 4}]
        elif simkl_id == 1111:
            return [{"episode": 1}, {"episode": 2}, {"episode": 3}, {"episode": 4}]
        return []
        
    mock_get_episodes.side_effect = episodes_mock_side_effect

    # Initialize MediaScrobbler
    scrobbler = MediaScrobbler(app_data_dir=tmp_path, client_id="cid_123", access_token="token_123")
    scrobbler._process_simkl_search_result = MagicMock()

    # Trigger movie identification on Jujutsu Kaisen S03E04
    scrobbler._identify_movie("Jujutsu Kaisen S03E04")

    # Assert that search resolved to the correct Jujutsu Kaisen Season 3 ID (3333)
    # Wrap raw_result as expected in results: {"show": best_item}
    expected_result_show = {
        "show": {
            "title": "Jujutsu Kaisen Season 3",
            "ids": {"simkl": 3333},
            "type": "anime"
        }
    }

    scrobbler._process_simkl_search_result.assert_called_once_with(
        expected_result_show,
        "Jujutsu Kaisen S03E04",
        "jujutsu kaisen s03e04",
        "simkl_search_resolver_anime",
        season_hint=1, episode_hint=4,  # Simkl numbers each anime season entry from season 1
    )


# --- Persistent cache tests ---------------------------------------------------

def _entry(simkl_id=333333, title="Jujutsu Kaisen Season 3", media_type="anime"):
    return {
        "simkl_id": simkl_id,
        "title": title,
        "type": media_type,
        "raw_result": {"title": title, "ids": {"simkl": simkl_id}},
    }


def test_save_and_load_roundtrip(tmp_path):
    # Populate memory and persist to disk.
    _resolver_cache[("jujutsu kaisen", 3, 4, "anime")] = _entry()
    season_resolver._save_cache_to_disk()

    cache_file = season_resolver._cache_file_path()
    assert cache_file.exists()
    on_disk = json.loads(cache_file.read_text(encoding="utf-8"))
    assert on_disk["entries"][0]["key"] == ["jujutsu kaisen", 3, 4, "anime"]

    # Wipe memory (without touching disk) and reload.
    _resolver_cache.clear()
    season_resolver._load_cache_from_disk()
    assert _resolver_cache[("jujutsu kaisen", 3, 4, "anime")]["simkl_id"] == 333333


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_resolve_persists_to_disk(mock_episodes, mock_search):
    mock_episodes.return_value = [{"episode": n} for n in range(1, 13)]
    mock_search.side_effect = [
        [{"title": "Jujutsu Kaisen Season 3", "ids": {"simkl": 333333}}],
        [],
        [],
    ]

    resolve_season_entry("Jujutsu Kaisen", 3, 4, "cid", "token", media_type="anime")

    cache_file = season_resolver._cache_file_path()
    assert cache_file.exists()
    on_disk = json.loads(cache_file.read_text(encoding="utf-8"))
    keys = [tuple(e["key"]) for e in on_disk["entries"]]
    assert ("jujutsu kaisen", 3, 4, "anime") in keys


def test_clear_removes_disk_file():
    _resolver_cache[("jujutsu kaisen", 3, 4, "anime")] = _entry()
    season_resolver._save_cache_to_disk()
    cache_file = season_resolver._cache_file_path()
    assert cache_file.exists()

    clear_resolver_cache()
    assert not cache_file.exists()
    assert _resolver_cache == {}


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_cache_survives_new_session(mock_episodes, mock_search):
    # Simulate a previous session having written the cache file.
    _resolver_cache[("jujutsu kaisen", 3, 4, "anime")] = _entry()
    season_resolver._save_cache_to_disk()

    # Fresh session: nothing in memory, disk not yet loaded.
    _resolver_cache.clear()
    season_resolver._disk_loaded = False

    result = resolve_season_entry("Jujutsu Kaisen", 3, 4, "cid", "token", media_type="anime")

    # Served from the persisted cache: no network search/verify performed.
    assert result is not None
    assert result["simkl_id"] == 333333
    mock_search.assert_not_called()
    mock_episodes.assert_not_called()


# --- Episode lookup in Simkl's own numbering ------------------------------------

@pytest.mark.parametrize("media_type,path", [("anime", "/anime/episodes/42"), ("show", "/tv/episodes/42")])
@patch("simkl_mps.season_resolver.requests.get")
def test_get_episodes_uses_the_episode_list_endpoint(mock_get, media_type, path):
    # Regression: /anime/{id}/episodes returns the show's details, so no episode was ever found.
    mock_get.return_value = MagicMock(status_code=200, json=lambda: [{"episode": 1}])
    assert get_episodes(42, "cid", "token", media_type) == [{"episode": 1}]
    assert mock_get.call_args.args[0].endswith(path)


@patch("simkl_mps.season_resolver.requests.get")
def test_get_episodes_reports_failure_as_none(mock_get):
    mock_get.return_value = MagicMock(status_code=200, json=lambda: {"title": "Avatar", "year": 2005})
    assert get_episodes(42, "cid", "token") is None
    mock_get.return_value = MagicMock(status_code=500)
    assert get_episodes(42, "cid", "token") is None


def test_locate_episode_maps_tvdb_numbers_to_the_part():
    part_1, part_2 = MUSHOKU_EPISODES[1863030], MUSHOKU_EPISODES[2204668]
    assert locate_episode(part_1, 2, 12) == ((1, 12), True)
    assert locate_episode(part_1, 2, 22, season_in_title=True) == (None, False)
    assert locate_episode(part_2, 2, 22) == ((1, 10), True)
    # Episode 1 of part 2 is S02E13, so it must not pass for S02E01
    assert locate_episode(part_2, 2, 1, season_in_title=True) == (None, False)


def test_locate_episode_without_tvdb_numbers_needs_the_season_in_the_title():
    episodes = [{"episode": 1, "type": "episode", "tvdb": None}]
    assert locate_episode(episodes, 3, 1, season_in_title=True) == ((1, 1), False)
    assert locate_episode(episodes, 3, 1, season_in_title=False) == (None, False)


def test_locate_episode_is_season_strict_for_shows():
    episodes = [{"season": 1, "episode": 6, "type": "episode"}]
    assert locate_episode(episodes, 1, 6, "show") == ((1, 6), True)
    assert locate_episode(episodes, 2, 6, "show") == (None, False)


@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize("episode,simkl_id,simkl_episode", [
    (1, 1863030, 1), (12, 1863030, 12), (13, 2204668, 1), (22, 2204668, 10), (23, 2204668, 11), (24, 2204668, 12),
])
@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_split_season_resolves_to_the_right_part(mock_episodes, mock_search, episode, simkl_id, simkl_episode, order):
    mock_search.side_effect = lambda *a, **k: [dict(i, ids=dict(i["ids"])) for i in MUSHOKU[::order]]
    mock_episodes.side_effect = lambda sid, *a: MUSHOKU_EPISODES[sid]
    # Another episode of the season was resolved before (this used to pin the whole season)
    resolve_season_entry(MUSHOKU_TITLE, 2, 5, "cid", "token")

    result = resolve_season_entry(MUSHOKU_TITLE, 2, episode, "cid", "token")
    assert (result["simkl_id"], result["season"], result["episode"]) == (simkl_id, 1, simkl_episode)


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_episode_in_no_entry_is_not_guessed(mock_episodes, mock_search):
    mock_search.return_value = MUSHOKU
    mock_episodes.side_effect = lambda sid, *a: MUSHOKU_EPISODES[sid]
    assert resolve_season_entry(MUSHOKU_TITLE, 2, 25, "cid", "token") is None
    assert _resolver_cache == {}

    # Playback retries every few seconds; that must not repeat the searches
    mock_search.reset_mock()
    assert resolve_season_entry(MUSHOKU_TITLE, 2, 25, "cid", "token") is None
    mock_search.assert_not_called()


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_failed_episode_request_is_retried_not_guessed(mock_episodes, mock_search):
    mock_search.return_value = MUSHOKU
    mock_episodes.return_value = None
    assert resolve_season_entry(MUSHOKU_TITLE, 2, 22, "cid", "token") is None

    mock_episodes.side_effect = lambda sid, *a: MUSHOKU_EPISODES[sid]
    assert resolve_season_entry(MUSHOKU_TITLE, 2, 22, "cid", "token")["simkl_id"] == 2204668


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_results_for_another_show_are_ignored(mock_episodes, mock_search):
    # Simkl's anime search for "The Bear" returns these; S05E02 was scrobbled to the first.
    mock_search.return_value = [
        {"title": "Kuma Kuma Kuma Bear", "all_titles": ["Kuma Kuma Kuma Bear", "The Bears Bear a Bare Kuma"],
         "year": 2020, "type": "tv", "ids": {"simkl_id": 1233903}},
        {"title": "Shirokuma Cafe", "title_en": "Polar Bear Cafe", "year": 2012, "type": "tv", "ids": {"simkl_id": 38544}},
    ]
    mock_episodes.return_value = _anime_part(1, 1, 12)
    assert resolve_season_entry("The Bear", 1, 2, "cid", "token") is None
    mock_episodes.assert_not_called()


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_remake_does_not_match_the_older_anime(mock_episodes, mock_search):
    mock_search.return_value = [{"title": "One Piece", "year": 1999, "type": "tv", "ids": {"simkl_id": 38636}}]
    mock_episodes.return_value = _anime_part(1, 1, 61)
    assert resolve_season_entry("One Piece (2023)", 1, 3, "cid", "token") is None
    assert resolve_season_entry("One Piece (1999)", 1, 3, "cid", "token")["simkl_id"] == 38636


def test_cache_from_older_versions_is_ignored():
    # Version 1 was keyed per season and is where the wrong part was remembered.
    season_resolver._cache_file_path().write_text(json.dumps({
        "version": 1, "entries": [{"key": ["mushoku tensei", 2, "anime"], "value": _entry(1863030)}],
    }), encoding="utf-8")
    season_resolver._load_cache_from_disk()
    assert _resolver_cache == {}


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_season_with_its_own_subtitle_is_linked_by_tmdb_id(mock_episodes, mock_search):
    mock_search.return_value = [
        {"title": "Haikyuu!!", "title_en": "Haikyu!!", "year": 2014, "type": "tv", "ids": {"simkl_id": 47270, "tmdb": "60863"}},
        {"title": "Haikyuu!! To the Top", "title_en": "Haikyu!! To the Top", "year": 2020, "type": "tv",
         "ids": {"simkl_id": 1229235, "tmdb": "60863"}},
        {"title": "Dark Gathering", "year": 2023, "type": "tv", "ids": {"simkl_id": 1, "tmdb": "999"}},
    ]
    episodes = {47270: _anime_part(1, 1, 25), 1229235: _anime_part(4, 14, 12), 1: _anime_part(4, 1, 25)}
    mock_episodes.side_effect = lambda sid, *a: episodes[sid]
    result = resolve_season_entry("Haikyu!! (2014)", 4, 16, "cid", "token")
    assert (result["simkl_id"], result["episode"]) == (1229235, 3)
    # "Dark" must not match "Dark Gathering", which has no ID in common with it
    assert resolve_season_entry("Dark", 4, 3, "cid", "token") is None


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_numbered_title_is_not_season_one_of_the_unnumbered_show(mock_episodes, mock_search):
    # Regression: the live-action "The King's Avatar" (2019) resolved to the anime's second
    # season, and "Persona" (2018) to "Persona 5 the Animation".
    anime = {
        "The King's Avatar": [{"title": "Quanzhi Gaoshou 2", "title_en": "The King&#039;s Avatar 2", "year": 2020,
                               "type": "tv", "ids": {"simkl_id": 1124307, "tmdb": "71194"}}],
        "Persona": [{"title": "Persona 5 the Animation", "year": 2018, "type": "tv",
                     "all_titles": ["Persona 5 the Animation", "Persona 5 tv"], "ids": {"simkl_id": 706383}}],
    }
    mock_search.side_effect = lambda q, cid, token, media_type="anime": anime[q]
    mock_episodes.side_effect = lambda sid, *a: {1124307: _anime_part(2, 1, 12), 706383: _anime_part(1, 1, 26)}[sid]
    assert resolve_season_entry("The King's Avatar (2019)", 1, 6, "cid", "token") is None
    assert resolve_season_entry("Persona (2018)", 1, 3, "cid", "token") is None


@patch("simkl_mps.season_resolver.query_simkl_search")
@patch("simkl_mps.season_resolver.get_episodes")
def test_file_named_after_a_later_season_counts_from_one(mock_episodes, mock_search):
    mock_search.return_value = [
        {"title": "Bleach: Sennen Kessen Hen", "title_en": "Bleach: Thousand-Year Blood War", "year": 2022,
         "type": "tv", "ids": {"simkl_id": 1323783}}]
    mock_episodes.return_value = _anime_part(17, 1, 13)
    result = resolve_season_entry("Bleach - Thousand-Year Blood War (2022)", 1, 5, "cid", "token")
    assert (result["simkl_id"], result["season"], result["episode"]) == (1323783, 1, 5)
