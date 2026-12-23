"""
Adaptador YouTube — YouTube Data API v3.

Estrategia de dos llamadas para minimizar el consumo de cuota:
  1. `search.list` (type=channel)  -> 100 unidades, resuelve IDs de canal
     que matchean la query.
  2. `channels.list` (hasta 50 IDs por llamada) -> 1 unidad, trae
     snippet + statistics de esos IDs en batch.

Esto es deliberado: pedir `channels.list` en lote es ~100x más barato en
cuota que iterar `search.list` por canal (ver "Límites de Ingesta" en el
diseño). Con 10.000 unidades/día se pueden resolver hasta 100 búsquedas
y cientos de miles de lecturas de canal.
"""
import asyncio
import logging
from collections import Counter

import httpx

from app.core.config import get_settings
from app.core.exceptions import PlatformAPIError, QuotaExceededError
from app.models.domain import Platform
from app.services.collectors.base import BaseCollector, RawChannelData

settings = get_settings()
logger = logging.getLogger("channel_analytics.youtube")

# IDs de categoría de YouTube (`videoCategoryId`) usados por `discover()` /
# `discover_by_category()` para armar una foto de "todos los temas" sin que
# el usuario tenga que elegir una categoría puntual. Se dejan afuera las
# categorías de género de películas (30-44: Action/Adventure, Classics,
# Horror, etc.) porque YouTube no publica un "mostPopular" real para ellas
# en la inmensa mayoría de las regiones (devuelven vacío o 404) — el resto
# cubre los géneros de canal más disímiles a propósito, para maximizar la
# diversidad de nichos en una sola pasada.
DISCOVER_CATEGORY_LABELS: dict[str, str] = {
    "1": "Cine y animación",
    "2": "Autos y vehículos",
    "10": "Música",
    "15": "Mascotas y animales",
    "17": "Deportes",
    "19": "Viajes y eventos",
    "20": "Gaming",
    "22": "Blogs (People & Blogs)",
    "23": "Comedia",
    "24": "Entretenimiento",
    "25": "Noticias y política",
    "26": "Estilo de vida (Howto & Style)",
    "27": "Educación",
    "28": "Ciencia y tecnología",
    "29": "ONGs y activismo",
}
DISCOVER_CATEGORY_IDS: list[str] = list(DISCOVER_CATEGORY_LABELS)


class YouTubeCollector(BaseCollector):
    platform = Platform.YOUTUBE

    def __init__(self) -> None:
        super().__init__()
        self.api_key = settings.YOUTUBE_API_KEY
        self.base_url = settings.YOUTUBE_API_BASE_URL

    async def is_configured(self) -> bool:
        return bool(self.api_key)

    async def search(self, query: str, limit: int) -> list[RawChannelData]:
        if not await self.is_configured():
            if settings.USE_MOCK_DATA_IF_NO_CREDENTIALS:
                return self._mock_results(query, limit)
            raise PlatformAPIError("youtube", "YOUTUBE_API_KEY no configurada")

        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
            channel_ids = await self._search_channel_ids(client, query, limit)
            if not channel_ids:
                return []
            return await self._fetch_channels_batch(client, channel_ids)

    async def get_channel(self, identifier: str) -> RawChannelData | None:
        results = await self.get_channels_batch([identifier])
        return results[0] if results else None

    async def get_channels_batch(self, identifiers: list[str]) -> list[RawChannelData]:
        """
        Usado por el worker diario para snapshotear canales trackeados.
        `identifiers` puede mezclar IDs nativos (empiezan con 'UC') y
        @handles. Los IDs se piden en un único `channels.list` en lote
        (hasta 50, 1 unidad de cuota); `forHandle` solo acepta un valor por
        llamada, así que los handles se resuelven uno por uno.
        """
        if not await self.is_configured():
            if settings.USE_MOCK_DATA_IF_NO_CREDENTIALS:
                return [self._mock_single(ident) for ident in identifiers]
            raise PlatformAPIError("youtube", "YOUTUBE_API_KEY no configurada")

        raw_ids = [i for i in identifiers if not i.startswith("@")]
        handles = [i for i in identifiers if i.startswith("@")]

        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
            results: list[RawChannelData] = []
            if raw_ids:
                results.extend(await self._fetch_channels_batch(client, raw_ids))
            handle_items: list[RawChannelData] = []
            for handle in handles:
                params = {"part": "snippet,statistics", "forHandle": handle.lstrip("@"), "key": self.api_key}
                resp = await client.get(f"{self.base_url}/channels", params=params)
                self._raise_for_status(resp)
                items = resp.json().get("items", [])
                if items:
                    handle_items.append(items[0])
            # Los resueltos por ID ya traen el engagement (ver _fetch_channels_batch).
            await self._attach_recent_engagement(client, handle_items)
            results.extend(handle_items)
            return results

    async def discover(self, limit: int, region_codes: list[str] | None = None) -> list[RawChannelData]:
        """
        Arma una foto de "todos los temas" para GET /api/v1/channels/discover,
        sin pedirle al usuario que elija una categoría: recorre los videos
        "mostPopular" (trending) de YouTube combinando cada categoría de
        `DISCOVER_CATEGORY_IDS` con cada región de `region_codes` (default:
        `settings.DISCOVER_REGION_CODES`), pagina varias veces por
        combinación (`DISCOVER_PAGES_PER_REGION_CATEGORY`) para juntar más
        candidatos de los que entran en una sola página de 50, junta los
        canales dueños de esos videos (deduplicados entre TODAS las
        categorías/regiones) y trae sus estadísticas en lote.

        Mucho más barato en cuota que buscar tema por tema con `search.list`
        (100 unidades/llamada): `videos.list` cuesta 1 unidad/llamada. El
        caller (orchestrator) es quien ordena de mayor a menor por la
        métrica elegida y recorta a `limit`; acá se junta la mayor variedad
        posible de candidatos (no hay un tope artificial propio).
        """
        if not await self.is_configured():
            if settings.USE_MOCK_DATA_IF_NO_CREDENTIALS:
                # Sin credenciales no hay "trending" real: cae al fallback
                # genérico de BaseCollector (múltiples búsquedas mock por tema).
                return await super().discover(limit)
            raise PlatformAPIError("youtube", "YOUTUBE_API_KEY no configurada")

        regions = region_codes or settings.DISCOVER_REGION_CODES
        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
            by_category = await self._discover_trending_channel_ids_by_category(client, regions)
            all_ids: list[str] = []
            seen: set[str] = set()
            for ids in by_category.values():
                for channel_id in ids:
                    if channel_id not in seen:
                        seen.add(channel_id)
                        all_ids.append(channel_id)
            if not all_ids:
                return []
            # Sin muestrear engagement acá: son cientos/miles de candidatos y
            # solo una parte llega al resultado final -- el orquestador lo
            # muestrea después solo para esos (ver `enrich_engagement`).
            return await self._fetch_channels_batch(client, all_ids, with_engagement=False)

    async def discover_by_category(
        self, limit_per_category: int, region_codes: list[str] | None = None
    ) -> dict[str, list[RawChannelData]]:
        """
        Variante de `discover()` que NO mezcla las categorías entre sí:
        devuelve un ranking independiente por cada una (ver
        GET /api/v1/channels/discover/by-category), para poder "abarcar
        todos los temas" viendo cada nicho por separado en vez de una
        sola lista global donde los géneros más grandes (música, gaming)
        tapan a los más chicos.
        """
        if not await self.is_configured():
            if settings.USE_MOCK_DATA_IF_NO_CREDENTIALS:
                return await super().discover_by_category(limit_per_category)
            raise PlatformAPIError("youtube", "YOUTUBE_API_KEY no configurada")

        regions = region_codes or settings.DISCOVER_REGION_CODES
        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
            by_category_ids = await self._discover_trending_channel_ids_by_category(client, regions)
            results: dict[str, list[RawChannelData]] = {}
            for category_id, channel_ids in by_category_ids.items():
                results[category_id] = await self._fetch_channels_batch(client, channel_ids, with_engagement=False)
            return results

    async def trending_regions_by_channel(self, region_codes: list[str] | None = None) -> dict[str, Counter]:
        """
        Para cada canal que aparece en las tendencias (`chart=mostPopular`, todas las categorías
        de `DISCOVER_CATEGORY_IDS` × `region_codes`), cuántos de sus videos aparecieron en cada
        país: `{channel_id: Counter({"AR": 3, "MX": 1})}`. Es la base de la estimación de país de
        los canales que no lo declaran. Mismo costo que `discover_by_category` sin el
        `channels.list`: 1 unidad por página. Sin credenciales devuelve `{}` (no hay mock: una
        estimación inventada no sirve).
        """
        if not await self.is_configured():
            return {}
        regions = region_codes or settings.DISCOVER_REGION_CODES
        counts: dict[str, Counter] = {}
        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
            await self._discover_trending_channel_ids_by_category(client, regions, region_counts=counts)
        return counts

    async def _discover_trending_channel_ids_by_category(
        self, client: httpx.AsyncClient, region_codes: list[str], region_counts: dict[str, Counter] | None = None,
    ) -> dict[str, list[str]]:
        """
        Para cada categoría en `DISCOVER_CATEGORY_IDS`, combina el trending
        de todas las `region_codes` (paginando `DISCOVER_PAGES_PER_REGION_
        CATEGORY` veces cada una) en una única lista de channelIds
        deduplicados. Las combinaciones región+categoría se resuelven en
        paralelo, acotadas por un semáforo (`HTTP_MAX_CONCURRENT_REQUESTS`)
        para no disparar cientos de requests simultáneos.
        """
        semaphore = asyncio.Semaphore(settings.HTTP_MAX_CONCURRENT_REQUESTS)
        by_category: dict[str, list[str]] = {cat: [] for cat in DISCOVER_CATEGORY_IDS}
        seen_by_category: dict[str, set[str]] = {cat: set() for cat in DISCOVER_CATEGORY_IDS}
        quota_exceeded = False

        async def fetch_page(category_id: str, region_code: str, page_token: str | None):
            nonlocal quota_exceeded
            if quota_exceeded:
                return None
            params = {
                "part": "snippet",
                "chart": "mostPopular",
                "regionCode": region_code,
                "videoCategoryId": category_id,
                "maxResults": 50,
                "key": self.api_key,
            }
            if page_token:
                params["pageToken"] = page_token
            async with semaphore:
                resp = await client.get(f"{self.base_url}/videos", params=params)
            if resp.status_code == 403 and "quota" in resp.text.lower():
                # Sin cuota para seguir: se corta acá, se devuelve lo ya juntado.
                quota_exceeded = True
                return None
            if resp.status_code >= 400:
                # Una combinación región+categoría puede no tener "mostPopular"
                # ahí (o el parámetro no ser válido) — se sigue con el resto.
                return None
            return resp.json()

        async def fetch_category_region(category_id: str, region_code: str) -> None:
            page_token: str | None = None
            for _ in range(settings.DISCOVER_PAGES_PER_REGION_CATEGORY):
                data = await fetch_page(category_id, region_code, page_token)
                if not data:
                    break
                for item in data.get("items", []):
                    channel_id = item.get("snippet", {}).get("channelId")
                    if channel_id and region_counts is not None:
                        region_counts.setdefault(channel_id, Counter())[region_code] += 1
                    if channel_id and channel_id not in seen_by_category[category_id]:
                        seen_by_category[category_id].add(channel_id)
                        by_category[category_id].append(channel_id)
                page_token = data.get("nextPageToken")
                if not page_token:
                    break

        await asyncio.gather(*(
            fetch_category_region(category_id, region_code)
            for category_id in DISCOVER_CATEGORY_IDS
            for region_code in region_codes
        ))
        return by_category

    # ------------------------------------------------------------------
    # Llamadas reales a la API
    # ------------------------------------------------------------------

    async def _search_channel_ids(self, client: httpx.AsyncClient, query: str, limit: int) -> list[str]:
        if limit <= 0:
            return []

        channel_ids: list[str] = []
        seen_ids: set[str] = set()
        seen_page_tokens: set[str] = set()
        page_token: str | None = None

        while len(channel_ids) < limit:
            params = {
                "part": "snippet",
                "type": "channel",
                "q": query,
                "maxResults": 50,
                "key": self.api_key,
            }
            if page_token:
                params["pageToken"] = page_token
            resp = await client.get(f"{self.base_url}/search", params=params)
            self._raise_for_status(resp)
            data = resp.json()

            for item in data.get("items", []):
                snippet = item.get("snippet") or {}
                id_value = item.get("id", {})
                id_channel = id_value.get("channelId") if isinstance(id_value, dict) else None
                channel_id = snippet.get("channelId") or id_channel
                if not channel_id or channel_id in seen_ids:
                    continue
                seen_ids.add(channel_id)
                channel_ids.append(channel_id)
                if len(channel_ids) >= limit:
                    break

            next_page_token = data.get("nextPageToken")
            if len(channel_ids) >= limit or not next_page_token:
                break
            if next_page_token in seen_page_tokens:
                break
            seen_page_tokens.add(next_page_token)
            page_token = next_page_token

        return channel_ids[:limit]

    async def _fetch_channels_batch(
        self, client: httpx.AsyncClient, channel_ids: list[str], with_engagement: bool = True,
    ) -> list[RawChannelData]:
        results: list[RawChannelData] = []
        # channels.list acepta hasta 50 IDs separados por coma en una sola llamada.
        for i in range(0, len(channel_ids), 50):
            batch = channel_ids[i:i + 50]
            params = {
                "part": "snippet,statistics",
                "id": ",".join(batch),
                "key": self.api_key,
            }
            resp = await client.get(f"{self.base_url}/channels", params=params)
            self._raise_for_status(resp)
            data = resp.json()
            results.extend(data.get("items", []))
        if with_engagement:
            await self._attach_recent_engagement(client, results)
        return results

    async def recent_engagement_by_channel(self, channel_ids: list[str]) -> dict[str, dict]:
        """
        Versión pública (abre su propio cliente HTTP) de `_recent_engagement`:
        la usa el orquestador para muestrear el engagement SOLO de los canales
        que quedan en el resultado final de un descubrimiento, en vez de los
        miles de candidatos del trending (ver `orchestrator.enrich_engagement`).
        """
        if not channel_ids or not await self.is_configured():
            return {}
        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
            return await self._recent_engagement(client, channel_ids)

    async def _attach_recent_engagement(self, client: httpx.AsyncClient, channels: list[RawChannelData]) -> None:
        """Agrega `_recent_engagement` a cada canal crudo (ver `_recent_engagement`)."""
        by_id = await self._recent_engagement(client, [c.get("id", "") for c in channels])
        for channel in channels:
            engagement = by_id.get(channel.get("id", ""))
            if engagement is not None:
                channel["_recent_engagement"] = engagement

    async def _recent_engagement(self, client: httpx.AsyncClient, channel_ids: list[str]) -> dict[str, dict]:
        """
        Devuelve {channel_id: {videos, views, likes, comments}} sumando las
        estadísticas de los últimos `YOUTUBE_ENGAGEMENT_RECENT_VIDEOS` videos
        subidos de cada canal. Es la única forma de medir interacción con la
        API pública: `channels.list` ya no devuelve `commentCount` y nunca
        devolvió likes a nivel canal.

        Camino barato en cuota: la playlist de subidas de un canal es su id con
        prefijo "UU" en vez de "UC" (no hace falta pedir `contentDetails`), se
        lee con `playlistItems.list` (1 unidad por canal) y las estadísticas de
        todos los videos juntos van por `videos.list` en lotes de 50 (1 unidad
        por lote).

        Tolerante a fallos: si se agota la cuota o falla la API a mitad de
        camino, los canales quedan SIN `_recent_engagement` (NER "no
        disponible") pero el resto de sus métricas se guarda igual -- el
        snapshot diario no se pierde por esto.
        """
        n = settings.YOUTUBE_ENGAGEMENT_RECENT_VIDEOS
        channel_ids = [c for c in dict.fromkeys(channel_ids) if c.startswith("UC")]
        if n <= 0 or not channel_ids:
            return {}

        semaphore = asyncio.Semaphore(settings.HTTP_MAX_CONCURRENT_REQUESTS)

        async def recent_video_ids(channel_id: str) -> list[str]:
            if not channel_id.startswith("UC"):
                return []
            params = {
                "part": "contentDetails",
                "playlistId": "UU" + channel_id[2:],
                "maxResults": n,
                "key": self.api_key,
            }
            async with semaphore:
                resp = await client.get(f"{self.base_url}/playlistItems", params=params)
            if resp.status_code == 404:
                return []  # canal sin videos públicos
            self._raise_for_status(resp)
            return [
                item["contentDetails"]["videoId"]
                for item in resp.json().get("items", [])
                if item.get("contentDetails", {}).get("videoId")
            ]

        try:
            ids_per_channel = await asyncio.gather(*(recent_video_ids(c) for c in channel_ids))

            all_ids = [video_id for ids in ids_per_channel for video_id in ids]
            video_stats: dict[str, dict] = {}
            for i in range(0, len(all_ids), 50):
                params = {"part": "statistics", "id": ",".join(all_ids[i:i + 50]), "key": self.api_key}
                resp = await client.get(f"{self.base_url}/videos", params=params)
                self._raise_for_status(resp)
                for item in resp.json().get("items", []):
                    video_stats[item["id"]] = item.get("statistics", {})
        except (PlatformAPIError, QuotaExceededError, httpx.HTTPError) as exc:
            logger.warning("No se pudo muestrear el engagement de videos recientes: %s", exc)
            return {}

        result: dict[str, dict] = {}
        for channel_id, ids in zip(channel_ids, ids_per_channel, strict=True):
            sampled = [video_stats[v] for v in ids if v in video_stats]
            if not sampled:
                continue
            result[channel_id] = {
                "videos": len(sampled),
                "views": sum(int(s.get("viewCount", 0) or 0) for s in sampled),
                "likes": sum(int(s.get("likeCount", 0) or 0) for s in sampled),
                "comments": sum(int(s.get("commentCount", 0) or 0) for s in sampled),
                "view_counts": [int(s.get("viewCount", 0) or 0) for s in sampled],
            }
        return result

    def _raise_for_status(self, resp: httpx.Response) -> None:
        if resp.status_code == 403:
            body = resp.text.lower()
            if "quota" in body:
                raise QuotaExceededError("youtube")
            raise PlatformAPIError("youtube", f"Acceso denegado (403): {resp.text[:200]}")
        if resp.status_code >= 400:
            raise PlatformAPIError("youtube", f"HTTP {resp.status_code}: {resp.text[:200]}")

    # ------------------------------------------------------------------
    # Modo mock (sin credenciales)
    # ------------------------------------------------------------------

    def _mock_key(self, identifier: str) -> str:
        """
        Normaliza el identificador antes de generar/sembrar el mock, para que
        el mismo canal dé siempre los mismos datos simulados sin importar si
        se lo consulta por @handle (alta manual) o por su ID nativo mock ya
        resuelto (worker diario, que siempre re-consulta por `native_id`).
        Sin esto, un canal trackeado por @handle mostraría un salto brusco
        e irreal entre el primer snapshot y el del primer job diario.
        """
        key = identifier.lstrip("@")
        if key.startswith("UC_mock_"):
            key = key[len("UC_mock_"):]
        return key.lower()

    def _mock_single(self, identifier: str) -> RawChannelData:
        """Mock determinístico para un único canal (usado por el worker diario)."""
        label = self._mock_key(identifier)
        rng = self._seeded_rng(label)
        subs = int(rng.lognormvariate(10, 2.0))
        views = int(subs * rng.uniform(15, 120))
        videos = rng.randint(20, 1500)
        subs, recent = self._mock_audience(label, subs)
        return {
            "id": identifier if not identifier.startswith("@") else f"UC_mock_{label}",
            "snippet": {"title": f"{label.title()} (tracked)", "customUrl": f"@{label}", **self._mock_country(label)},
            "statistics": {
                "subscriberCount": str(subs),
                "viewCount": str(views),
                "videoCount": str(videos),
                "commentCount": str(int(views * rng.uniform(0.0005, 0.004))),
            },
            "_recent_engagement": recent,
            "_mock": True,
        }

    # Países simulados, con Argentina más frecuente y algunos canales sin país declarado (como en
    # YouTube real, donde el campo es opcional).
    _MOCK_COUNTRIES = ("AR", "AR", "AR", "MX", "ES", "US", "CO", None)

    @classmethod
    def _mock_country(cls, key: str) -> dict:
        """`snippet.country` simulado. Sale de un hash del nombre y no del RNG del canal, para no
        alterar el resto de los datos simulados."""
        country = cls._MOCK_COUNTRIES[sum(map(ord, key)) % len(cls._MOCK_COUNTRIES)]
        return {"country": country} if country else {}

    def _mock_audience(self, key: str, subs: int) -> tuple[int, dict]:
        """Actividad simulada de los últimos videos. Más o menos 1 de cada 7 canales simula
        una audiencia inflada, para poder ver funcionar la detección sin credenciales. Usa su
        propia semilla: no altera el resto de los datos simulados."""
        rng = self._seeded_rng(f"{key}:audience")
        inflated = rng.random() < 0.15
        real_audience = subs
        if inflated:
            subs *= 25
        view_counts = [max(int(real_audience * rng.uniform(0.03, 0.25)), 20) for _ in range(10)]
        views = sum(view_counts)
        likes_share, comments_share = (0.0005, 0.0002) if inflated else (rng.uniform(0.02, 0.04), rng.uniform(0.0005, 0.003))
        return subs, {
            "videos": len(view_counts),
            "views": views,
            "likes": int(views * likes_share),
            "comments": int(views * comments_share),
            "view_counts": view_counts,
        }

    def _mock_results(self, query: str, limit: int) -> list[RawChannelData]:
        rng = self._seeded_rng(query)
        mocked: list[RawChannelData] = []
        for i in range(limit):
            subs = int(rng.lognormvariate(9, 2.2))  # distribución sesgada, realista
            views = int(subs * rng.uniform(15, 120))
            videos = rng.randint(20, 1500)
            subs, recent = self._mock_audience(f"{query}:{i}", subs)
            mocked.append({
                "id": f"UC_mock_{query.replace(' ', '_')}_{i}",
                "snippet": {
                    "title": f"{query.title()} Channel {i+1}",
                    "customUrl": f"@{query.replace(' ', '')}{i+1}",
                    "description": f"Canal mock generado para la búsqueda '{query}'.",
                    **self._mock_country(f"{query}:{i}"),
                },
                "statistics": {
                    "subscriberCount": str(subs),
                    "viewCount": str(views),
                    "videoCount": str(videos),
                    "commentCount": str(int(views * rng.uniform(0.0005, 0.004))),
                },
                "_recent_engagement": recent,
                "_mock": True,
            })
        return mocked
