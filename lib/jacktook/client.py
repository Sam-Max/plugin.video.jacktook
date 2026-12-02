from typing import Any, Callable, List, Optional, Tuple, Union

from ..clients.base import BaseClient, TorrentStream
from ..utils.kodi.utils import get_setting
from .providers import search as search_providers


class Radar(BaseClient):
    def __init__(self, notification: Callable) -> None:
        super().__init__("", notification)

    def search(
        self,
        tmdb_id: str,
        query: str,
        mode: str,
        media_type: str,
        season: Optional[int],
        episode: Optional[int],
        silent: bool = False,
        **kwargs: Any,
    ) -> List[TorrentStream]:
        # The search dispatcher supplies an IMDb ID in BaseClient's tmdb_id slot.
        imdb_id = tmdb_id
        args: Tuple[Union[str, int], ...]
        try:
            if mode == "tv" or media_type == "tv":
                if season is None:
                    return []
                if get_setting("include_season_packs"):
                    method, args = "search_season", (imdb_id, query, int(season))
                elif episode is not None:
                    method, args = "search_episode", (imdb_id, query, int(season), int(episode))
                else:
                    return []
            elif mode == "movies" or media_type == "movies":
                method, args = "search_movie", (imdb_id, query)
            else:
                method, args = "search", (query,)
            results, answered = search_providers(method, *args, silent=silent)
        except (ValueError, TypeError) as error:
            self.handle_exception(f"Radar search failed ({type(error).__name__})")
            return []
        if answered and not results:
            self.handle_exception("Radar error: No results found")
        return self.parse_response(results)

    def parse_response(self, res: List[TorrentStream]) -> List[TorrentStream]:
        # Radar rows are already converted when they are received (providers._search_radar).
        return list(res)
