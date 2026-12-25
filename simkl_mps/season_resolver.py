"""
Season resolver for Simkl MPS: filters and ranks show/anime search results by season number,
verifies episodes map correctly, and caches the resolved mappings.
"""
import html
import json
import logging
import os
import re
import time
import requests
from pathlib import Path
from typing import Dict, Any, Optional, List, Set, Tuple

logger = logging.getLogger(__name__)

SIMKL_API_BASE_URL = "https://api.simkl.com"

# In-memory cache for resolved episodes to Simkl ID and details.
# Key: (title.lower().strip(), season, episode, media_type) -> resolved_dict
# The episode is part of the key because Simkl splits some seasons into parts with
# their own IDs, so two episodes of one season can belong to different entries.
_resolver_cache: Dict[tuple, Dict[str, Any]] = {}

# Episodes that could not be resolved, with the time of the attempt. Playback retries
# identification every few seconds; this keeps those retries from hammering the API.
_recent_misses: Dict[tuple, float] = {}
_MISS_TTL_SECONDS = 300

# Persistence: verified mappings are also written to disk so they survive application
# restarts (resolution is expensive: multiple search queries plus episode lookups).
_CACHE_FILE_NAME = "season_resolver_cache.json"
# Version 1 was keyed per season and held unverified guesses, so it is not read back.
_CACHE_VERSION = 2
# Tests set this to a tmp dir to avoid touching the real app data directory.
_CACHE_DIR_OVERRIDE: Optional[str] = None
# Whether the on-disk cache has been loaded into memory this session.
_disk_loaded = False


def _cache_file_path() -> Optional[Path]:
    """Resolve the on-disk cache path, or None if no app data dir is available."""
    base = _CACHE_DIR_OVERRIDE
    if base is None:
        try:
            from simkl_mps.config_manager import get_app_data_dir
            base = get_app_data_dir()
        except Exception as e:  # pragma: no cover - defensive; persistence is best-effort
            logger.debug(f"SeasonResolver: app data dir unavailable, persistence disabled: {e}")
            return None
    return Path(base) / _CACHE_FILE_NAME


def _load_cache_from_disk() -> None:
    """Populate the in-memory cache from the JSON file, if present and valid."""
    path = _cache_file_path()
    if path is None or not path.exists():
        return
    try:
        content = path.read_text(encoding="utf-8").strip()
        if not content:
            return
        data = json.loads(content)
        if not isinstance(data, dict) or data.get("version") != _CACHE_VERSION:
            logger.info(f"SeasonResolver: Ignoring cache in an older format: {path}")
            return
        entries = data.get("entries", [])
        loaded = 0
        for entry in entries:
            key = entry.get("key")
            value = entry.get("value")
            if isinstance(key, list) and len(key) == 4 and isinstance(value, dict):
                _resolver_cache[tuple(key)] = value
                loaded += 1
        logger.info(f"SeasonResolver: Loaded {loaded} cached entries from {path}")
    except (json.JSONDecodeError, OSError, ValueError) as e:
        logger.warning(f"SeasonResolver: Failed to load persistent cache from {path}: {e}")


def _save_cache_to_disk() -> None:
    """Write the in-memory cache to the JSON file atomically (best-effort)."""
    path = _cache_file_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        entries = [{"key": list(k), "value": v} for k, v in _resolver_cache.items()]
        tmp_path = path.with_name(path.name + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump({"version": _CACHE_VERSION, "entries": entries}, f, indent=2)
        os.replace(tmp_path, path)  # atomic on the same filesystem
    except OSError as e:
        logger.warning(f"SeasonResolver: Failed to persist cache to {path}: {e}")


def _ensure_loaded() -> None:
    """Load the on-disk cache into memory once per session."""
    global _disk_loaded
    if not _disk_loaded:
        _disk_loaded = True  # set first so a load failure isn't retried every call
        _load_cache_from_disk()


def clear_resolver_cache():
    """Clear the season resolver cache, in memory and on disk."""
    global _disk_loaded
    _resolver_cache.clear()
    _recent_misses.clear()
    path = _cache_file_path()
    if path is not None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning(f"SeasonResolver: Failed to delete persistent cache {path}: {e}")
    # Treat the (now absent) file as already loaded so the next resolve doesn't
    # reload stale data; an empty file simply yields an empty cache anyway.
    _disk_loaded = True
    logger.info("SeasonResolver: Cache cleared.")

_TITLE_STOPWORDS = {"the", "a", "an", "of", "and"}


def title_tokens(title: str) -> Set[str]:
    """Split a title into comparable word tokens.

    Punctuation, a "(YYYY)" suffix and common stopwords are dropped, unless nothing else
    is left (e.g. "The A" or a title that is only stopwords).
    """
    text = re.sub(r"\((?:19|20)\d{2}\)", " ", (title or "").lower())
    text = re.sub(r"['\u2019`]", "", text)
    tokens = set(re.sub(r"[^a-z0-9]+", " ", text).split())
    return (tokens - _TITLE_STOPWORDS) or tokens


_SEASON_SUFFIX_RE = re.compile(
    r"\b(?:season\s*\d+|\d+(?:st|nd|rd|th)\s+season|s\d{1,2}|(?:part|cour)\s*(?:\d+|[ivx]+)|\d+|[ivx]{2,})\b",
    re.IGNORECASE,
)


def _candidate_titles(item: Dict[str, Any]) -> List[str]:
    """Every title Simkl lists for a search result: main, English, romaji and aliases."""
    titles = [item.get("title"), item.get("title_en"), item.get("title_romaji")]
    titles.extend(item.get("all_titles") or [])
    return [html.unescape(t) for t in titles if isinstance(t, str) and t.strip()]


def _without_season(title: str, season: int) -> str:
    """Strip season markers from a title.

    A bare number is only a season marker when it is the wanted season: "Isekai Quartet 2" is
    season 2 of "Isekai Quartet", but "Persona 5" is not season 1 of "Persona".
    """
    def replace(match):
        text = match.group(0)
        return text if text.isdigit() and int(text) != season else " "

    return _SEASON_SUFFIX_RE.sub(replace, title)


def _is_same_show(search_title: str, item: Dict[str, Any], season: int) -> bool:
    """Whether a search result is the searched show, judged on its best-matching title.

    Simkl's search is fuzzy ("The Bear" returns the anime "Kuma Kuma Kuma Bear"), so more
    than half of the words must be shared, counted against the longer of the two titles.
    Season markers are ignored, and a title is also tried without its subtitle
    ("Jujutsu Kaisen: The Culling Game" -> "Jujutsu Kaisen").
    """
    wanted_variants = [title_tokens(search_title), title_tokens(_without_season(search_title, season))]
    if not any(wanted_variants):
        return True  # e.g. a Japanese title; nothing to compare
    for title in _candidate_titles(item):
        for variant in (title, _without_season(title, season), re.split(r":| - ", title, maxsplit=1)[0]):
            tokens = title_tokens(variant)
            for wanted in wanted_variants:
                if tokens and wanted and len(tokens & wanted) / max(len(tokens), len(wanted)) > 0.5:
                    return True
    return False


def title_matches_season(title: str, season: int) -> bool:
    """Helper to check if a Simkl show title contains explicit indicators of the target season."""
    if not title or not season:
        return False
    title_lower = title.lower()
    try:
        season = int(season)
    except (ValueError, TypeError):
        return False

    roman = {1: "i", 2: "ii", 3: "iii", 4: "iv", 5: "v", 6: "vi", 7: "vii", 8: "viii", 9: "ix", 10: "x"}
    roman_num = roman.get(season, "INVALID")
    
    patterns = [
        rf"\bseason\s*0*{season}\b",
        rf"\bs0*{season}\b",
        rf"\b{season}(?:st|nd|rd|th)?\s*season\b",
        rf"\bpart\s*0*{season}\b",
        rf"\bcour\s*0*{season}\b",
    ]
    if roman_num != "INVALID":
        patterns.append(rf"\bpart\s*{roman_num}\b")
        patterns.append(rf"\b{roman_num}\b")
        
    # Also support word representation of numbers
    words = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth", 7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth"}
    if season in words:
        patterns.append(rf"\b{words[season]}\s*season\b")
        
    for pattern in patterns:
        if re.search(pattern, title_lower):
            return True
            
    return False

def query_simkl_search(query: str, client_id: str, access_token: str, media_type: str = "anime") -> List[Dict[str, Any]]:
    """Helper to query Simkl's TV/Anime search API."""
    endpoint = "/search/anime" if media_type == "anime" else "/search/tv"
    headers = {
        'Content-Type': 'application/json',
        'simkl-api-key': client_id,
        'Authorization': f'Bearer {access_token}',
        'User-Agent': "Media-Player-Scrobbler-for-Simkl"
    }
    
    try:
        params = {'q': query, 'extended': 'full'}
        logger.debug(f"SeasonResolver: Querying {endpoint} with '{query}'")
        response = requests.get(f'{SIMKL_API_BASE_URL}{endpoint}', headers=headers, params=params)
        if response.status_code == 200:
            return response.json() or []
        else:
            logger.warning(f"Simkl API search failed for '{query}' on {endpoint}. Status: {response.status_code}")
    except Exception as e:
        logger.error(f"Error querying Simkl search for '{query}': {e}")
    return []

def get_episodes(simkl_id: int, client_id: str, access_token: str, media_type: str = "anime") -> Optional[List[Dict[str, Any]]]:
    """Fetch the episode list of an anime/show, or None when the request failed.

    Note the path: ``/anime/episodes/{id}`` is the episode list, while
    ``/anime/{id}/episodes`` silently returns the show's details instead.
    """
    endpoint = f"/anime/episodes/{simkl_id}" if media_type == "anime" else f"/tv/episodes/{simkl_id}"
    headers = {
        'Content-Type': 'application/json',
        'simkl-api-key': client_id,
        'Authorization': f'Bearer {access_token}',
        'User-Agent': "Media-Player-Scrobbler-for-Simkl"
    }

    try:
        logger.debug(f"SeasonResolver: Fetching episodes from {endpoint}")
        response = requests.get(f'{SIMKL_API_BASE_URL}{endpoint}', headers=headers)
        if response.status_code == 200:
            episodes = response.json()
            if isinstance(episodes, list):
                return [ep for ep in episodes if isinstance(ep, dict)]
            logger.warning(f"Simkl API returned no episode list for ID {simkl_id} on {endpoint}.")
        else:
            logger.warning(f"Simkl API episodes fetch failed for ID {simkl_id} on {endpoint}. Status: {response.status_code}")
    except Exception as e:
        logger.error(f"Error fetching episodes for Simkl ID {simkl_id}: {e}")
    return None


def locate_episode(
    episodes: List[Dict[str, Any]],
    season: int,
    episode: int,
    media_type: str = "anime",
    season_in_title: bool = False,
    trust_title: bool = True,
) -> Tuple[Optional[Tuple[int, int]], bool]:
    """Find a file's SxxEyy in one entry's episode list.

    Returns ``((season, episode), exact)`` in Simkl's own numbering, or ``(None, False)``.

    TV shows keep all seasons in one entry, so the numbers match directly. Anime entries
    cover one season, or one part of it, and count from 1. Each of their episodes carries
    the TVDB season/episode that filenames use, e.g. S02E22 -> part 2, episode 10.

    A non-exact match (``exact`` False) means the number exists in the entry for this season
    but Simkl has no usable TVDB numbering for it. An exact match elsewhere should win.
    With ``trust_title`` False, the season in the title is only a guess, and TVDB numbers that
    put the entry in another season overrule it.
    """
    if media_type != "anime":
        for ep in episodes:
            if ep.get("season") == season and ep.get("episode") == episode:
                return (season, episode), True
        return None, False

    regular = [ep for ep in episodes if ep.get("type", "episode") == "episode"]
    tvdb_seasons = set()
    for ep in episodes:
        tvdb = ep.get("tvdb")
        if not isinstance(tvdb, dict):
            continue
        if ep in regular:
            tvdb_seasons.add(tvdb.get("season"))
        if tvdb.get("season") == season and tvdb.get("episode") == episode and ep.get("episode") is not None:
            return (ep.get("season") if ep.get("season") is not None else 1, ep["episode"]), True

    if season_in_title and (trust_title or not tvdb_seasons or season in tvdb_seasons):
        for ep in regular:
            if ep.get("episode") != episode:
                continue
            # When the entry maps other episodes to this TVDB season, a mapped episode that
            # didn't match above belongs to a different part. Otherwise the file simply uses
            # another numbering than TVDB, and the entry's own number is the best evidence.
            if not isinstance(ep.get("tvdb"), dict) or season not in tvdb_seasons:
                return (1, episode), False
    return None, False


def resolve_season_entry(
    title: str,
    season: int,
    episode: int,
    client_id: str,
    access_token: str,
    media_type: str = "anime",
    year: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """
    Resolve a file's title + SxxEyy to the Simkl entry that contains that episode.

    The result holds ``simkl_id``, ``title``, ``type``, ``raw_result`` and the ``season`` /
    ``episode`` in Simkl's own numbering, which is what must be scrobbled.

    Search results for a different show are dropped, the rest are ranked, and the episode
    list decides which entry it is. When the title exists in multiple versions (e.g. Avatar:
    The Last Airbender 2005 vs 2024), the release year picks the right one. Returns None when
    no entry is known to contain the episode: a missing scrobble is better than a wrong one.
    """
    if not title or season is None or episode is None:
        return None

    _ensure_loaded()
    title_clean = title.strip()
    # The cache key keeps the original title (which usually embeds the year), so different
    # year versions of the same title resolve to different cache entries.
    cache_key = (title_clean.lower(), season, episode, media_type)
    label = f"'{title_clean}' S{season}E{episode} ({media_type})"
    if cache_key in _resolver_cache:
        cached_result = _resolver_cache[cache_key]
        logger.info(f"SeasonResolver: Cache hit for {label} -> ID {cached_result['simkl_id']}")
        return cached_result
    missed_at = _recent_misses.get(cache_key)
    if missed_at is not None and time.monotonic() - missed_at < _MISS_TTL_SECONDS:
        logger.debug(f"SeasonResolver: {label} was not found recently, not searching again yet.")
        return None

    # Determine the target year (passed in, or parsed from a "(YYYY)" in the title) and
    # build a clean search title without the year so Simkl's fuzzy search isn't hurt by it.
    target_year = year
    year_match = re.search(r'\((\d{4})\)', title_clean)
    if year_match:
        if target_year is None:
            try:
                target_year = int(year_match.group(1))
            except ValueError:
                pass
    search_title = re.sub(r'\s*\(\d{4}\)\s*', ' ', title_clean).strip()

    logger.info(f"SeasonResolver: Resolving Season {season} for '{search_title}' "
                f"(year={target_year}, {media_type})")

    # Build search queries
    queries = []
    if season > 1:
        # Standard english representation
        queries.append(f"{search_title} Season {season}")
        # Standard ordinal representation
        ordinal = f"{season}nd" if season == 2 else f"{season}rd" if season == 3 else f"{season}th"
        queries.append(f"{search_title} {ordinal} Season")
    queries.append(search_title)
    
    search_results = []
    for q in queries:
        results = query_simkl_search(q, client_id, access_token, media_type)
        if results:
            search_results.extend(results)
            
    if not search_results:
        logger.warning(f"SeasonResolver: No search results found for any query of '{title_clean}' ({media_type})")
        _recent_misses[cache_key] = time.monotonic()
        return None

    # Deduplicate results by Simkl ID
    seen_ids = set()
    unique_results = []
    for item in search_results:
        simkl_id = item.get('ids', {}).get('simkl') or item.get('ids', {}).get('simkl_id')
        if simkl_id and simkl_id not in seen_ids:
            seen_ids.add(simkl_id)
            # Ensure simkl key exists on ids dict
            item.setdefault('ids', {})['simkl'] = simkl_id
            if media_type == "anime" and season > 0 and item.get('type') in ('movie', 'music video'):
                continue
            unique_results.append(item)

    # Drop results for other shows. An anime season can have a subtitle that hides the match
    # ("Haikyu!!" -> "Haikyu!! To the Top"), but all seasons of a show share its TMDB ID.
    same_show = [item for item in unique_results if _is_same_show(search_title, item, season)]
    if media_type == "anime":
        tmdb_ids = {item['ids'].get('tmdb') for item in same_show} - {None}
        same_show = [item for item in unique_results if item in same_show or item['ids'].get('tmdb') in tmdb_ids]
    unique_results = same_show

    # The year in a filename is the year the show started.
    if target_year and media_type == "anime":
        # Seasons are separate entries with their own years, but none can predate the show.
        # Keeps "One Piece (2023)" away from the 1999 anime.
        unique_results = [item for item in unique_results
                          if not isinstance(item.get('year'), int) or item['year'] >= target_year - 1]
    elif target_year:
        # One entry holds all seasons, so if a version from that year exists, any other
        # version that happens to have the episode is a different show.
        same_year = [item for item in unique_results if str(item.get('year')) == str(target_year)]
        unique_results = same_year or unique_results

    # Filter and rank results
    ranked_results = []
    for item in unique_results:
        item_title = item.get('title') or ''
        # The season is often only in the English title ("... Season 2 Part 2")
        season_title = f"{item_title} | {item.get('title_en') or ''}"
        score = 0

        # Check if title matches our targeted season explicitly
        season_in_title = title_matches_season(season_title, season)
        # Files can also be named after the season itself: "Bleach: Thousand-Year Blood War S01"
        trust_title = season_in_title or title_tokens(search_title) in [
            title_tokens(html.unescape(t)) for t in (item_title, item.get('title_en') or '') if t]
        if season_in_title:
            score += 100
        else:
            if season > 1:
                # If searching for S > 1, downrank if it matches another season explicitly
                has_other_season = False
                for other_s in range(1, 15):
                    if other_s != season and title_matches_season(season_title, other_s):
                        has_other_season = True
                        break
                if has_other_season:
                    score -= 80
                else:
                    # Generic show title (usually represents Season 1), downrank slightly if searching for S > 1
                    score -= 20
            else:
                # If searching for S1, downrank if it matches S > 1 explicitly
                has_other_season = False
                for other_s in range(2, 15):
                    if title_matches_season(season_title, other_s):
                        has_other_season = True
                        break
                if has_other_season:
                    score -= 80
                else:
                    season_in_title = True  # an unnumbered title is the first season

        # Match base title similarity (strip trailing season suffixes), punctuation-insensitive
        clean_item_title = re.sub(r'\b(season|part|cour|nd|rd|th|\d+)\b.*', '', item_title, flags=re.IGNORECASE).strip()
        if title_tokens(clean_item_title) == title_tokens(search_title):
            score += 10

        # Year disambiguation: strongly prefer the candidate whose year matches the target
        # (e.g. Avatar: The Last Airbender 2024 over the 2005 version). A filename carries the
        # year of the first season, so it says nothing about later anime seasons.
        item_year = item.get('year')
        if target_year and item_year and (media_type != "anime" or season <= 1):
            try:
                score += 60 if int(item_year) == int(target_year) else -60
            except (TypeError, ValueError):
                pass

        ranked_results.append((score, item, season_in_title, trust_title))
        
    # Sort by score descending
    ranked_results.sort(key=lambda x: x[0], reverse=True)
    
    def build(item, simkl_season, simkl_episode):
        return {
            "simkl_id": item['ids']['simkl'],
            "title": item.get('title', ''),
            "type": media_type,
            "season": simkl_season,
            "episode": simkl_episode,
            "raw_result": item,
        }

    # Let the episode lists decide. An exact match wins immediately; a non-exact one is only
    # used once every candidate has had the chance to match exactly.
    resolved = None
    incomplete = False
    for score, item, season_in_title, trust_title in ranked_results:
        simkl_id = item['ids']['simkl']
        episodes = get_episodes(simkl_id, client_id, access_token, media_type)
        if episodes is None:
            incomplete = True
            continue
        found, exact = locate_episode(episodes, season, episode, media_type, season_in_title, trust_title)
        if exact:
            resolved, incomplete = build(item, *found), False
            break
        if found and resolved is None:
            resolved = build(item, *found)
        elif not found:
            logger.info(f"SeasonResolver: {label} is not in '{item.get('title')}' (ID: {simkl_id}).")

    if incomplete:
        # The right entry may be one we couldn't check. Playback retries within seconds.
        logger.warning(f"SeasonResolver: Could not check every Simkl entry for {label}, will retry.")
        return None

    if resolved:
        logger.info(f"SeasonResolver: Resolved {label} -> '{resolved['title']}' (ID: {resolved['simkl_id']}) "
                    f"S{resolved['season']}E{resolved['episode']}")
        _resolver_cache[cache_key] = resolved
        _save_cache_to_disk()
        return resolved

    logger.warning(f"SeasonResolver: No Simkl entry contains {label}.")
    _recent_misses[cache_key] = time.monotonic()
    return None
