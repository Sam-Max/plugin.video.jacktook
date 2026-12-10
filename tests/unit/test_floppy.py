import pytest

from lib.clients.floppy import (
    FloppyClient,
    build_scrobble_payload,
    normalize_base_url,
    normalize_media_entry,
    normalize_progress_entry,
)


def test_normalize_base_url_strips_api_suffix():
    assert normalize_base_url("http://127.0.0.1:8010/api/v1") == "http://127.0.0.1:8010"
    assert normalize_base_url("https://floppy.local/base/") == "https://floppy.local/base"


@pytest.mark.parametrize(
    "value",
    ("", "ftp://floppy.local", "http://user:secret@floppy.local", "http://floppy.local/?x=1"),
)
def test_normalize_base_url_rejects_invalid(value):
    with pytest.raises(ValueError):
        normalize_base_url(value)


def test_normalize_progress_movie():
    item = normalize_progress_entry(
        {
            "media_type": "movie",
            "media_id": "603",
            "ids": {"tmdb": "603"},
            "title": "The Matrix",
            "image": "https://image.tmdb.org/t/p/w500/matrix.jpg",
            "position_seconds": 816,
            "duration_seconds": 8160,
            "completed": False,
        }
    )

    assert item["mode"] == "movies"
    assert item["tmdb_id"] == "603"
    assert item["percent"] == 10.0
    assert item["season"] is None
    assert item["episode"] is None
    assert item["completed"] is False


def test_normalize_progress_episode_uses_show_id():
    item = normalize_progress_entry(
        {
            "media_type": "episode",
            "media_id": "1399",
            "season_number": 1,
            "episode_number": 2,
            "title": "Winter Is Coming",
            "series_title": "Game of Thrones",
            "position_seconds": 300,
            "duration_seconds": 3600,
        }
    )

    assert item["mode"] == "tv"
    assert item["tmdb_id"] == "1399"
    assert item["title"] == "Game of Thrones"
    assert item["episode_title"] == "Winter Is Coming"
    assert item["season"] == 1
    assert item["episode"] == 2
    assert item["percent"] == 8.3


def test_normalize_progress_skips_unknown_types():
    assert normalize_progress_entry({"media_type": "show", "media_id": "1"}) is None
    assert normalize_progress_entry({"media_type": "episode", "media_id": "1"}) is None


def test_normalize_media_movie():
    item = normalize_media_entry(
        {
            "status": 1,
            "item": {
                "media_id": "603",
                "ids": {"tmdb": "603", "imdb": "tt0133093"},
                "media_type": "movie",
                "title": "The Matrix",
                "original_title": "The Matrix",
                "synopsis": "A hacker learns the truth.",
                "card_image": "https://image.tmdb.org/t/p/w500/matrix.jpg",
                "release_datetime": "1999-03-31T00:00:00+02:00",
                "runtime_minutes": 136,
                "genres": ["Action", "Science Fiction"],
            },
        },
        "movie",
    )

    assert item["mode"] == "movies"
    assert item["tmdb_id"] == "603"
    assert item["title"] == "The Matrix"
    assert item["year"] == "1999"
    assert item["release_date"] == "1999-03-31"
    assert item["runtime"] == 136
    assert item["status"] == 1
    assert item["ids"]["imdb"] == "tt0133093"


def test_normalize_media_rejects_wrong_type():
    entry = {"item": {"media_id": "456", "media_type": "tv"}}
    assert normalize_media_entry(entry, "movie") is None


def test_scrobble_movie_payload():
    payload = build_scrobble_payload(
        "start",
        {
            "mode": "movies",
            "ids": {"tmdb_id": "603"},
            "title": "The Matrix",
            "progress": 10,
            "current_time": 816,
            "total_time": 8160,
        },
    )

    assert payload["action"] == "start"
    assert payload["media_type"] == "movie"
    assert payload["ids"] == {"tmdb": "603"}
    assert payload["position_seconds"] == 816
    assert payload["duration_seconds"] == 8160
    assert payload["progress_percent"] == 10.0
    assert payload["title"] == "The Matrix"
    assert payload["client_event_id"].startswith("jacktook:")


def test_scrobble_episode_payload():
    payload = build_scrobble_payload(
        "pause",
        {
            "mode": "tv",
            "ids": {"tmdb_id": "1399"},
            "tv_data": {"season": 1, "episode": 2},
            "query": "Game of Thrones",
            "progress": 50,
        },
    )

    assert payload["media_type"] == "episode"
    assert payload["season_number"] == 1
    assert payload["episode_number"] == 2
    assert payload["series_title"] == "Game of Thrones"


def test_scrobble_stop_marks_completed():
    completed = build_scrobble_payload(
        "stop", {"mode": "movies", "ids": {"tmdb_id": "603"}, "progress": 85}
    )
    unfinished = build_scrobble_payload(
        "stop", {"mode": "movies", "ids": {"tmdb_id": "603"}, "progress": 50}
    )

    assert completed["completed"] is True
    assert unfinished["completed"] is False


@pytest.mark.parametrize(
    "action,data",
    (
        ("resume", {"mode": "movies", "ids": {"tmdb_id": "603"}}),
        ("start", {"mode": "anime", "ids": {"tmdb_id": "603"}}),
        ("start", {"mode": "movies", "ids": {}}),
        ("start", {"mode": "tv", "ids": {"tmdb_id": "1399"}, "tv_data": {}}),
    ),
)
def test_scrobble_invalid_payloads_return_none(action, data):
    assert build_scrobble_payload(action, data) is None


class _FakeFloppyClient(FloppyClient):
    def __init__(self, responses):
        self.base_url = "http://floppy.local"
        self.token = "token"
        self.responses = list(responses)
        self.paths = []

    def get(self, path, params=None):
        self.paths.append((path, params))
        return self.responses.pop(0)


def test_get_pages_follows_pagination():
    client = _FakeFloppyClient(
        (
            {"results": [1, 2], "pagination": {"next": "more"}},
            {"results": [3], "pagination": {"next": None}},
        )
    )

    assert client.get_pages("media/movie") == [1, 2, 3]
    assert client.paths[1][1]["offset"] == 2


def test_test_connection_reports_failed_check():
    client = _FakeFloppyClient(({}, {}, None))
    assert client.test_connection() == (False, "lists:read")

    client = _FakeFloppyClient(({}, {}, {}, {}))
    assert client.test_connection() == (True, "")
