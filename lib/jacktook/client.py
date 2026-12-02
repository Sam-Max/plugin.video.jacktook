from typing import Any, Callable, List, Optional, Tuple, Union

from ..clients.base import BaseClient, TorrentStream
from ..utils.general.utils import Indexer
from ..utils.kodi.utils import convert_size_to_bytes, get_setting
from .provider_base import ProviderResult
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
            radar_results, external_results, answered = search_providers(method, *args, silent=silent)
        except (ValueError, TypeError) as error:
            self.handle_exception(f"Radar search failed ({type(error).__name__})")
            return []
        if answered and not radar_results and not external_results:
            self.handle_exception("Radar error: No results found")
        return radar_results + self.parse_response(external_results)

    def parse_response(self, res: List[ProviderResult]) -> List[TorrentStream]:
        results = []
        for r in res:
            try:
                raw_seeders = getattr(r, "seeders", None)
                raw_peers = getattr(r, "peers", None)
                raw_size = getattr(r, "size", "")

                seeders = int(raw_seeders) if raw_seeders is not None else 0
                peers = int(raw_peers) if raw_peers is not None else 0
                size = convert_size_to_bytes(str(raw_size)) if raw_size is not None else 0

                results.append(
                    TorrentStream(
                        title=getattr(r, "title", ""),
                        type="Torrent",
                        indexer=Indexer.RADAR,
                        guid=getattr(r, "guid", ""),
                        infoHash="",
                        size=size,
                        seeders=seeders,
                        peers=peers,
                        languages=[],
                        fullLanguages="",
                        provider=getattr(r, "indexer", ""),
                        publishDate="",
                    )
                )
            except (ValueError, TypeError) as e:
                self.handle_exception(
                    f"Radar parse error for result {getattr(r, 'title', '?')}: {e}"
                )
                continue
        return results
