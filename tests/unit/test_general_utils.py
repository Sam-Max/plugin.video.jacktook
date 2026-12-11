from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest

from lib.utils.general.utils import (
    TMDB_IMAGE_SIZES,
    Players,
    _set_rating,
    _set_rpdb_poster,
    add_next_button,
    build_media_metadata,
    cache_results,
    extract_publish_date,
    extract_release_group,
    format_season_episode,
    get_cached_results,
    get_image_size,
    get_random_color,
    get_rpdb_list_poster,
    get_rpdb_poster,
    info_hash_to_magnet,
    is_magnet_link,
    is_url,
    is_video,
    normalize_tv_data,
    set_listitem_artwork,
    supported_video_extensions,
    tmdb_url,
    unicode_flag_to_country_code,
)


def test_torrserver_keeps_legacy_player_setting_value():
    assert Players.TORRSERVER == "Jacktorr"


def test_is_url():
    assert is_url("http://example.com") is not None
    assert is_url("https://example.com/path?query=1") is not None
    assert is_url("ftp://example.com") is not None
    assert not is_url("not a url")
    assert not is_url("")


def test_is_magnet_link():
    magnet = "magnet:?xt=urn:btih:1234567890abcdef1234567890abcdef12345678"
    assert is_magnet_link(magnet) == magnet
    assert is_magnet_link("http://example.com") is None
    assert is_magnet_link("not a magnet") is None


def test_info_hash_to_magnet():
    info_hash = "1234567890abcdef1234567890abcdef12345678"
    magnet = info_hash_to_magnet(info_hash)
    assert info_hash in magnet
    assert magnet.startswith("magnet:?xt=urn:btih:")


def test_supported_video_extensions():
    exts = supported_video_extensions()
    assert isinstance(exts, (list, tuple))
    assert ".mp4" in exts
    assert ".mkv" in exts
    assert ".avi" in exts


def test_extract_publish_date():
    assert extract_publish_date("2023-10-27") == "2023-10-27"
    assert extract_publish_date("Released on 2022-01-01") == "2022-01-01"
    assert extract_publish_date("NoDate") == ""


def test_extract_release_group():
    assert extract_release_group("Movie.Title.2023.1080p-Groupname") == "Groupname"
    assert extract_release_group("[Groupname] Movie Title") == "Groupname"
    assert extract_release_group("Movie.Title.mkv") == ""
    assert extract_release_group(None) == ""


def test_unicode_flag_to_country_code():
    # US Flag 🇺🇸 -> us
    assert unicode_flag_to_country_code("🇺🇸") == "us"
    # GB Flag 🇬🇧 -> gb
    assert unicode_flag_to_country_code("🇬🇧") == "gb"
    # Invalid length
    assert unicode_flag_to_country_code("ABC") == "Invalid flag Unicode"


def test_is_video():
    assert is_video("movie.mp4") is True
    assert is_video("show.mkv") is True
    assert is_video("document.txt") is False
    assert is_video("archive.zip") is False


@pytest.mark.parametrize(
    "page, expected_next_page",
    [
        (1, 2),
        (2, 3),
    ],
)
def test_add_next_button_labels_and_links_to_next_page(page, expected_next_page):
    list_item = MagicMock()

    with patch(
        "lib.utils.general.utils.make_list_item", return_value=list_item
    ) as make_item, patch("lib.utils.general.utils.addDirectoryItem") as add_directory_item:
        add_next_button("list_movies", page=page, genre="drama")

    make_item.assert_called_once_with(label=f"Next ({expected_next_page})")
    next_url = add_directory_item.call_args.args[1]
    params = parse_qs(urlparse(next_url).query)
    assert params["action"] == ["list_movies"]
    assert params["page"] == [str(expected_next_page)]
    assert params["genre"] == ["drama"]


def test_get_random_color():
    color = get_random_color("Netflix")
    # Expected format: [B][COLOR FFRRGGBB]Netflix[/COLOR][/B]
    assert color.startswith("[B][COLOR FF")
    assert color.endswith("]Netflix[/COLOR][/B]")


@pytest.mark.parametrize(
    "season, episode, expected",
    [
        (1, 2, "S01E02"),
        ("1", "2", "S01E02"),
        ("01", "02", "S01E02"),
        ("special", "finale", "SspecialEfinale"),
        (None, "2", "E02"),
        ("3", None, "S03"),
        ("", "", ""),
    ],
)
def test_format_season_episode(season, episode, expected):
    assert format_season_episode(season, episode) == expected


def test_normalize_tv_data_decodes_episode_name_and_preserves_number_coercion():
    tv_data = {
        "name": "The%20Scales%20%26%20the%20Sword",
        "season": "2",
        "episode": "3",
    }

    normalized = normalize_tv_data(tv_data)

    assert normalized["name"] == "The Scales & the Sword"
    assert normalized["season"] == 2
    assert normalized["episode"] == 3


def test_episode_result_cache_keys_include_season_and_preserve_movie_key():
    with patch("lib.utils.general.utils.set_cached") as set_cached:
        cache_results(["season 1"], "Show", "tv", "tv", 1, 1, cache_scope="scope")
        cache_results(["season 2"], "Show", "tv", "tv", 1, 2, cache_scope="scope")
        cache_results(["movie"], "Movie", "movies", "movie", 0, 0, cache_scope="scope")

    assert set_cached.call_args_list[0].kwargs["params"] == (1, 1, "index", "scope")
    assert set_cached.call_args_list[1].kwargs["params"] == (2, 1, "index", "scope")
    assert set_cached.call_args_list[2].kwargs["params"] == ("index", "scope")

    with patch("lib.utils.general.utils.get_cached") as get_cached:
        get_cached_results("Show", "anime", "tv", 1, 1, cache_scope="scope")
        get_cached_results("Show", "anime", "tv", 1, 2, cache_scope="scope")

    assert get_cached.call_args_list[0].kwargs["params"] == (1, 1, "index", "scope")
    assert get_cached.call_args_list[1].kwargs["params"] == (2, 1, "index", "scope")


def test_get_cached_results_normalizes_stale_dict_guid():
    from lib.domain.torrent import TorrentStream

    stale = TorrentStream(title="Dune", guid={"@isPermaLink": "false", "#text": "abc123"})
    with (
        patch("lib.utils.general.utils.is_cache_enabled", return_value=True),
        patch("lib.utils.general.utils.get_cached", return_value=[stale]),
    ):
        results = get_cached_results("Dune", "movies", "movie", 0, 0)

    assert results[0].guid == "abc123"


def test_get_cached_results_skips_cache_when_disabled():
    with (
        patch("lib.utils.general.utils.is_cache_enabled", return_value=False),
        patch("lib.utils.general.utils.get_cached") as get_cached,
    ):
        assert get_cached_results("Dune", "movies", "movie", 0, 0) is None

    get_cached.assert_not_called()


def test_clear_search_results_cache_targets_search_and_autoscrape_keys():
    from lib.db.cached import _like_regex
    from lib.utils.general.utils import cache_results, clear_search_results_cache

    with patch("lib.utils.general.utils.set_cached") as set_cached:
        cache_results([], "Dune", "movies", "movie", 0, 0, cache_scope="s")
        cache_results([], "Show", "tv", "tv", 1, 2, cache_scope="s")
    keys = [f"{c.args[1]}|{c.kwargs['params']}" for c in set_cached.call_args_list]

    with patch("lib.utils.general.utils.cache") as cache:
        clear_search_results_cache()
    patterns = [call.args[0] for call in cache.delete_like.call_args_list]

    assert patterns == ["%'index'%", "as_results:%"]
    assert all(any(_like_regex(pattern).match(k) for pattern in patterns) for k in keys)
    assert _like_regex(patterns[1]).match("as_results:123_1_2")
    assert not any(_like_regex(pattern).match("stremio_addons") for pattern in patterns)


def test_normalize_tv_data_keeps_decoded_episode_name_stable():
    normalized = normalize_tv_data({"name": "The Scales & the Sword", "season": 2, "episode": 3})

    assert normalized["name"] == "The Scales & the Sword"
    assert normalized["season"] == 2
    assert normalized["episode"] == 3


class TestGetImageSize:
    @pytest.mark.parametrize(
        "setting_value, expected_sizes",
        [
            ("0", TMDB_IMAGE_SIZES["low"]),
            ("1", TMDB_IMAGE_SIZES["medium"]),
            ("2", TMDB_IMAGE_SIZES["high"]),
            ("3", TMDB_IMAGE_SIZES["original"]),
        ],
    )
    def test_maps_setting_to_tier(self, setting_value, expected_sizes):
        with patch("lib.utils.general.utils.get_setting_fresh", return_value=setting_value):
            for image_type in ("poster", "thumb", "profile", "fanart", "still"):
                assert get_image_size(image_type) == expected_sizes[image_type]

    def test_invalid_setting_defaults_to_high(self):
        with patch("lib.utils.general.utils.get_setting_fresh", return_value="99"):
            assert get_image_size("poster") == TMDB_IMAGE_SIZES["high"]["poster"]
            assert get_image_size("fanart") == TMDB_IMAGE_SIZES["high"]["fanart"]

    def test_unknown_image_type_returns_empty_string(self):
        with patch("lib.utils.general.utils.get_setting_fresh", return_value="2"):
            assert get_image_size("unknown_type") == ""

    def test_reads_fresh_tier_for_each_call(self):
        with patch(
            "lib.utils.general.utils.get_setting_fresh", side_effect=["0", "3"]
        ) as get_setting_fresh:
            assert get_image_size("poster") == TMDB_IMAGE_SIZES["low"]["poster"]
            assert get_image_size("poster") == TMDB_IMAGE_SIZES["original"]["poster"]

        assert get_setting_fresh.call_count == 2


class TestSetListitemArtwork:
    def _make_mock_item(self):
        item = MagicMock()
        item.setArt = MagicMock()
        return item

    def _extract_url(self, call_args, key):
        art_dict = call_args[0][0]
        return art_dict.get(key, "")

    @pytest.mark.parametrize(
        "setting_value, poster_size, fanart_size",
        [
            ("0", "w185", "w300"),
            ("1", "w342", "w780"),
            ("2", "w780", "w1280"),
            ("3", "original", "original"),
        ],
    )
    def test_uses_resolution_tier(self, setting_value, poster_size, fanart_size):
        item = self._make_mock_item()
        data = {
            "poster_path": "/poster.jpg",
            "backdrop_path": "/backdrop.jpg",
        }
        with patch(
            "lib.utils.general.utils.get_setting_fresh", return_value=setting_value
        ) as get_setting_fresh:
            set_listitem_artwork(item, data, {})

        get_setting_fresh.assert_called_once_with("image_resolution_tier", "2")
        assert item.setArt.called
        art_call = item.setArt.call_args
        assert poster_size in self._extract_url(art_call, "poster")
        assert fanart_size in self._extract_url(art_call, "fanart")
        assert poster_size in self._extract_url(art_call, "thumb")

    def test_falls_back_when_no_paths(self):
        item = self._make_mock_item()
        data = {}
        with patch("lib.utils.general.utils.get_setting_fresh", return_value="2"):
            set_listitem_artwork(item, data, {})

        assert item.setArt.called
        art_call = item.setArt.call_args
        assert self._extract_url(art_call, "poster") == ""
        assert self._extract_url(art_call, "fanart") == ""

    def test_episode_still_fills_poster_slot_before_fanart_fallback(self):
        item = self._make_mock_item()
        data = {"still_path": "/still.jpg"}
        fanart_data = {"poster": "https://assets.fanart.tv/showposter.jpg"}
        with patch("lib.utils.general.utils.get_setting_fresh", return_value="2"):
            set_listitem_artwork(item, data, fanart_data)

        art_call = item.setArt.call_args
        poster = self._extract_url(art_call, "poster")
        thumb = self._extract_url(art_call, "thumb")
        fanart = self._extract_url(art_call, "fanart")
        icon = self._extract_url(art_call, "icon")
        assert "/still.jpg" in poster
        assert "/still.jpg" in thumb
        assert "/still.jpg" in fanart
        assert icon == thumb

    def test_episode_still_preferred_over_fanart_show_poster_fallback(self):
        item = self._make_mock_item()
        data = {"still_path": "/still.jpg"}
        fanart_data = {"poster": "https://assets.fanart.tv/showposter.jpg"}
        with patch("lib.utils.general.utils.get_setting_fresh", return_value="2"):
            set_listitem_artwork(item, data, fanart_data)

        poster = self._extract_url(item.setArt.call_args, "poster")
        assert poster == "https://image.tmdb.org/t/p/original/still.jpg"
        assert poster != "https://assets.fanart.tv/showposter.jpg"

    @pytest.mark.parametrize(
        "setting_value, still_size",
        [
            ("0", "w185"),
            ("1", "w300"),
            ("2", "original"),
            ("3", "original"),
        ],
    )
    def test_episode_still_uses_documented_still_sizes(self, setting_value, still_size):
        item = self._make_mock_item()
        data = {"still_path": "/still.jpg"}
        with patch("lib.utils.general.utils.get_setting_fresh", return_value=setting_value):
            set_listitem_artwork(item, data, {})

        art_call = item.setArt.call_args
        for key in ("thumb", "fanart"):
            url = self._extract_url(art_call, key)
            assert f"/{still_size}/" in url
            for off_spec_size in ("w342", "w780", "w1280"):
                assert f"/{off_spec_size}/" not in url

    def test_poster_path_wins_over_still_path_for_poster_slot(self):
        item = self._make_mock_item()
        data = {"poster_path": "/poster.jpg", "still_path": "/still.jpg"}
        with patch("lib.utils.general.utils.get_setting_fresh", return_value="2"):
            set_listitem_artwork(item, data, {})

        art_call = item.setArt.call_args
        poster = self._extract_url(art_call, "poster")
        assert "/poster.jpg" in poster
        assert "/w780/" in poster
        assert "/still.jpg" not in poster
        assert self._extract_url(art_call, "icon") == poster

    def test_poster_path_wins_over_still_and_fanart_fallback_for_poster_slot(self):
        item = self._make_mock_item()
        data = {"poster_path": "/poster.jpg", "still_path": "/still.jpg"}
        fanart_data = {"poster": "https://assets.fanart.tv/showposter.jpg"}
        with patch("lib.utils.general.utils.get_setting_fresh", return_value="2"):
            set_listitem_artwork(item, data, fanart_data)

        poster = self._extract_url(item.setArt.call_args, "poster")
        assert "/poster.jpg" in poster
        assert "/still.jpg" not in poster
        assert "assets.fanart.tv" not in poster


def test_tmdb_url_uses_https_image_host():
    assert tmdb_url("/poster.jpg", "w780") == "https://image.tmdb.org/t/p/w780/poster.jpg"
    assert tmdb_url("", "w780") == ""
    assert tmdb_url(None, "w780") == ""


class TestGetRpdbPoster:
    def test_cache_hit_returns_cached_value(self):
        cached_url = "https://cdn.ratingposterdb.com/poster.jpg"
        with patch("lib.utils.general.utils.cache") as mock_cache:
            mock_cache.get.return_value = cached_url
            result = get_rpdb_poster("tt1234567", "test_key")
            assert result == cached_url
            mock_cache.get.assert_called_once_with("rpdb_poster|tt1234567")
            mock_cache.set.assert_not_called()

    def test_cache_miss_success_with_poster_field(self):
        rpdb_url = "https://cdn.ratingposterdb.com/poster.jpg"
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"poster": rpdb_url}

        with patch("lib.utils.general.utils.cache") as mock_cache:
            mock_cache.get.return_value = None
            with patch("requests.get", return_value=response) as mock_get:
                result = get_rpdb_poster("tt1234567", "test_key")
                assert result == rpdb_url
                mock_get.assert_called_once_with(
                    "https://api.ratingposterdb.com/test_key/imdb/tt1234567?lang=en",
                    timeout=10,
                )
                mock_cache.set.assert_called_once()
                call_args = mock_cache.set.call_args
                assert call_args[0][0] == "rpdb_poster|tt1234567"
                assert call_args[0][1] == rpdb_url

    def test_cache_miss_success_with_poster_large_field(self):
        rpdb_url = "https://cdn.ratingposterdb.com/poster_large.jpg"
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"poster_large": rpdb_url}

        with patch("lib.utils.general.utils.cache") as mock_cache:
            mock_cache.get.return_value = None
            with patch("requests.get", return_value=response):
                result = get_rpdb_poster("tt1234567", "test_key")
                assert result == rpdb_url

    def test_cache_miss_api_error_returns_none(self):
        import requests as req_mod

        with patch("lib.utils.general.utils.cache") as mock_cache:
            mock_cache.get.return_value = None
            with patch(
                "requests.get",
                side_effect=req_mod.exceptions.RequestException("timeout"),
            ):
                result = get_rpdb_poster("tt1234567", "test_key")
                assert result is None
                mock_cache.set.assert_not_called()

    def test_cache_miss_non_200_status_returns_none(self):
        response = MagicMock()
        response.status_code = 403

        with patch("lib.utils.general.utils.cache") as mock_cache:
            mock_cache.get.return_value = None
            with patch("requests.get", return_value=response):
                result = get_rpdb_poster("tt1234567", "test_key")
                assert result is None
                mock_cache.set.assert_not_called()

    def test_cache_miss_empty_response_returns_none(self):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {}

        with patch("lib.utils.general.utils.cache") as mock_cache:
            mock_cache.get.return_value = None
            with patch("requests.get", return_value=response):
                result = get_rpdb_poster("tt1234567", "test_key")
                assert result is None


class TestBuildMediaMetadataRpdb:
    @staticmethod
    def _make_tmdb_details(poster_path="/tmdb_poster.jpg"):
        details = MagicMock()
        details.poster_path = poster_path
        details.overview = "Overview"
        details.title = "Title"
        details.name = ""
        details.original_title = "Original Title"
        details.original_name = ""
        details.release_date = "2023-01-01"
        details.runtime = 120
        details.vote_average = 7.5
        details.vote_count = 100
        details.popularity = 50
        details.backdrop_path = "/backdrop.jpg"
        return details

    def test_rpdb_enabled_overrides_poster(self):
        ids = {"tmdb_id": "123", "imdb_id": "tt1234567"}
        rpdb_url = "https://cdn.ratingposterdb.com/poster.jpg"

        with patch(
            "lib.utils.general.utils.get_setting_fresh",
            side_effect=lambda key, default=None: {
                "rpdb_enabled": True,
                "rpdb_api_key": "test_key",
            }.get(key, default),
        ):
            with patch("lib.utils.general.utils.get_rpdb_poster", return_value=rpdb_url):
                with patch(
                    "lib.clients.tmdb.utils.utils.get_tmdb_media_details",
                    return_value=self._make_tmdb_details(),
                ):
                    with patch(
                        "lib.utils.general.utils.get_fanart_details",
                        return_value={},
                    ):
                        metadata = build_media_metadata(ids, "movies")
                        assert metadata["poster"] == rpdb_url

    def test_rpdb_enabled_fallback_to_tmdb_when_rpdb_none(self):
        ids = {"tmdb_id": "123", "imdb_id": "tt1234567"}

        with patch(
            "lib.utils.general.utils.get_setting_fresh",
            side_effect=lambda key, default=None: {
                "rpdb_enabled": True,
                "rpdb_api_key": "test_key",
            }.get(key, default),
        ):
            with patch("lib.utils.general.utils.get_rpdb_poster", return_value=None):
                with patch(
                    "lib.clients.tmdb.utils.utils.get_tmdb_media_details",
                    return_value=self._make_tmdb_details(),
                ):
                    with patch(
                        "lib.utils.general.utils.get_fanart_details",
                        return_value={},
                    ):
                        metadata = build_media_metadata(ids, "movies")
                        assert "w780" in metadata["poster"]

    def test_rpdb_disabled_uses_tmdb_poster(self):
        ids = {"tmdb_id": "123", "imdb_id": "tt1234567"}

        with patch(
            "lib.utils.general.utils.get_setting_fresh",
            side_effect=lambda key, default=None: {
                "rpdb_enabled": False,
                "rpdb_api_key": "",
            }.get(key, default),
        ):
            with patch("lib.utils.general.utils.get_rpdb_poster") as mock_get_rpdb:
                with patch(
                    "lib.clients.tmdb.utils.utils.get_tmdb_media_details",
                    return_value=self._make_tmdb_details(),
                ):
                    with patch(
                        "lib.utils.general.utils.get_fanart_details",
                        return_value={},
                    ):
                        metadata = build_media_metadata(ids, "movies")
                        mock_get_rpdb.assert_not_called()
                        assert "w780" in metadata["poster"]

    def test_rpdb_enabled_no_imdb_id_uses_tmdb_poster(self):
        ids = {"tmdb_id": "123"}

        with patch(
            "lib.utils.general.utils.get_setting_fresh",
            side_effect=lambda key, default=None: {
                "rpdb_enabled": True,
                "rpdb_api_key": "test_key",
            }.get(key, default),
        ):
            with patch("lib.utils.general.utils.get_rpdb_poster") as mock_get_rpdb:
                with patch(
                    "lib.clients.tmdb.utils.utils.get_tmdb_media_details",
                    return_value=self._make_tmdb_details(),
                ):
                    with patch(
                        "lib.utils.general.utils.get_fanart_details",
                        return_value={},
                    ):
                        metadata = build_media_metadata(ids, "movies")
                        mock_get_rpdb.assert_not_called()
                        assert "w780" in metadata["poster"]


class TestRpdbListPoster:
    @staticmethod
    def _settings(enabled=True, api_key=""):
        return lambda key, default=None: {
            "rpdb_enabled": enabled,
            "rpdb_api_key": api_key,
        }.get(key, default)

    def test_disabled_returns_empty(self):
        with patch("lib.utils.general.utils.get_setting", side_effect=self._settings(False)):
            assert get_rpdb_list_poster(1402, "tv") == ""

    def test_free_key_is_used_without_a_personal_key(self):
        with patch("lib.utils.general.utils.get_setting", side_effect=self._settings()):
            assert get_rpdb_list_poster(1402, "tv") == (
                "https://api.ratingposterdb.com/t0-free-rpdb/tmdb/poster-default/series-1402.jpg"
            )

    def test_personal_key_and_movie_kind(self):
        with patch(
            "lib.utils.general.utils.get_setting", side_effect=self._settings(api_key="t1-key")
        ):
            assert get_rpdb_list_poster(278, "movies") == (
                "https://api.ratingposterdb.com/t1-key/tmdb/poster-default/movie-278.jpg"
            )

    @pytest.mark.parametrize("tmdb_id, mode", [(None, "tv"), (1402, "season"), (1402, "episode")])
    def test_not_applicable_returns_empty(self, tmdb_id, mode):
        with patch("lib.utils.general.utils.get_setting", side_effect=self._settings()):
            assert get_rpdb_list_poster(tmdb_id, mode) == ""

    def test_list_item_poster_is_replaced(self):
        list_item = MagicMock()
        with patch("lib.utils.general.utils.get_setting", side_effect=self._settings()):
            _set_rpdb_poster(list_item, {"id": 278, "title": "Movie"}, "movies")
        poster = "https://api.ratingposterdb.com/t0-free-rpdb/tmdb/poster-default/movie-278.jpg"
        list_item.setArt.assert_called_once_with({"poster": poster})

    def test_collection_keeps_its_poster(self):
        list_item = MagicMock()
        with patch("lib.utils.general.utils.get_setting", side_effect=self._settings()):
            _set_rpdb_poster(list_item, {"id": 10, "name": "Collection"}, "movies")
        list_item.setArt.assert_not_called()


class TestSetRating:
    @staticmethod
    def _imdb(enabled):
        return patch(
            "lib.utils.general.utils.get_setting",
            side_effect=lambda key, default=None: {"imdb_ratings_enabled": enabled}.get(
                key, default
            ),
        )

    def test_disabled_shows_tmdb_score_in_label2(self):
        list_item, info_tag = MagicMock(), MagicMock()
        data = {"id": 278, "title": "M", "vote_average": 8.12}
        with self._imdb(False):
            _set_rating(list_item, info_tag, data, "movies")
        info_tag.setRating.assert_called_once_with(8.12, 0, "tmdb", True)
        list_item.setLabel2.assert_called_once_with("8.1")
        list_item.setProperty.assert_not_called()

    def test_enabled_keeps_tmdb_as_fallback_and_leaves_label2_to_imdb(self):
        list_item, info_tag = MagicMock(), MagicMock()
        data = {"id": 278, "title": "M", "vote_average": 8.1, "vote_count": 1500}
        with self._imdb(True):
            _set_rating(list_item, info_tag, data, "movies")
        info_tag.setRating.assert_called_once_with(8.1, 1500, "tmdb", True)
        list_item.setLabel2.assert_not_called()
        list_item.setProperty.assert_called_once_with("jacktook.imdb.tmdb_ref", "movie:278")

    @pytest.mark.parametrize("data", [{}, {"vote_average": 0}, {"rating": "PG-13"}])
    def test_missing_or_invalid_rating_is_skipped(self, data):
        list_item, info_tag = MagicMock(), MagicMock()
        with self._imdb(False):
            _set_rating(list_item, info_tag, data, "video")
        info_tag.setRating.assert_not_called()
        list_item.setLabel2.assert_not_called()

    def test_known_imdb_id_is_recorded(self):
        list_item = MagicMock()
        with self._imdb(True):
            _set_rating(list_item, MagicMock(), {"id": 1402, "imdb_id": "tt1520211"}, "tv")
        list_item.setProperty.assert_any_call("jacktook.imdb.id", "tt1520211")
        list_item.setProperty.assert_any_call("jacktook.imdb.tmdb_ref", "tv:1402")

    @pytest.mark.parametrize(
        "data, mode",
        [({"id": 10, "name": "Collection"}, "movies"), ({"id": 1402}, "season")],
    )
    def test_collections_and_seasons_get_no_imdb_identity(self, data, mode):
        list_item = MagicMock()
        with self._imdb(True):
            _set_rating(list_item, MagicMock(), data, mode)
        list_item.setProperty.assert_not_called()
