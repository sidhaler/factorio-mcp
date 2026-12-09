"""Typed facade over the mcp-advisor mod commands."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict

from factorio_mcp.chat import sanitize
from factorio_mcp.protocol import ModClient

Precision = Literal[
    "five_seconds",
    "one_minute",
    "ten_minutes",
    "one_hour",
    "ten_hours",
    "fifty_hours",
    "two_hundred_fifty_hours",
    "one_thousand_hours",
]
Kind = Literal["item", "fluid"]
TechFilter = Literal["all", "available", "researched"]

MAX_TOP = 200
MAX_NAMES = 50
MAX_NAME_LEN = 200
MAX_PAGE_SIZE = 100


def _empty_to_list(value: Any) -> Any:
    # Lua serialises an empty table as {} or []; accept both.
    return [] if isinstance(value, dict) and not value else value


def _empty_to_dict(value: Any) -> Any:
    return {} if isinstance(value, list) and not value else value


LuaList = BeforeValidator(_empty_to_list)
LuaDict = BeforeValidator(_empty_to_dict)


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class ServerStatus(_Model):
    protocol: int
    mod_version: str
    game_version: str
    tick: int
    ticks_played: int
    players_online: Annotated[list[str], LuaList]
    surfaces: Annotated[list[str], LuaList]


class ProductionEntry(_Model):
    name: str
    produced_per_min: float
    consumed_per_min: float


class ProductionRates(_Model):
    surface: str
    kind: Kind
    precision: Precision
    entries: Annotated[list[ProductionEntry], LuaList]


class ProductionTotals(_Model):
    surface: str
    kind: Kind
    produced: Annotated[dict[str, float], LuaDict]
    consumed: Annotated[dict[str, float], LuaDict]


class CurrentResearch(_Model):
    name: str
    progress: float


class ResearchStatus(_Model):
    current: CurrentResearch | None = None
    queue: Annotated[list[str], LuaList]
    researched: Annotated[list[str], LuaList]
    available: Annotated[list[str], LuaList]


class TechIngredient(_Model):
    name: str
    amount: float


class TechUnit(_Model):
    ingredients: Annotated[list[TechIngredient], LuaList]
    count: float
    seconds: float


class TechInfo(_Model):
    name: str
    researched: bool
    enabled: bool
    level: int
    max_level: int
    prerequisites: Annotated[list[str], LuaList]
    unit: TechUnit | None = None
    trigger: dict[str, Any] | None = None
    unlocks_recipes: Annotated[list[str], LuaList]


class TechPage(_Model):
    page: int
    page_size: int
    total: int
    items: Annotated[list[TechInfo], LuaList]


class EntityCounts(_Model):
    """Player-force entity counts: surface name -> entity name -> count."""

    counts: Annotated[dict[str, Annotated[dict[str, int], LuaDict]], LuaDict]


class RecountResult(_Model):
    surface: str
    before_total: int
    after_total: int
    drift: int


def _check_surface(surface: str) -> None:
    if not 1 <= len(surface) <= MAX_NAME_LEN:
        raise ValueError(f"surface: must be 1..{MAX_NAME_LEN} characters")


def _check_names(names: list[str]) -> None:
    if len(names) > MAX_NAMES:
        raise ValueError(f"names: too many items (max {MAX_NAMES})")
    if any(not 1 <= len(n) <= MAX_NAME_LEN for n in names):
        raise ValueError(f"names: each name must be 1..{MAX_NAME_LEN} characters")


class Game:
    def __init__(self, mod: ModClient) -> None:
        self._mod = mod

    async def ping(self) -> ServerStatus:
        return ServerStatus.model_validate(await self._mod.call("mcp_ping"))

    async def production(
        self,
        surface: str = "nauvis",
        kind: Kind = "item",
        precision: Precision = "ten_minutes",
        top: int = 25,
        names: list[str] | None = None,
    ) -> ProductionRates:
        if not 1 <= top <= MAX_TOP:
            raise ValueError(f"top must be between 1 and {MAX_TOP}")
        params: dict[str, Any] = {
            "surface": surface,
            "kind": kind,
            "precision": precision,
            "mode": "rate",
            "top": top,
        }
        if names is not None:
            if len(names) > MAX_NAMES:
                raise ValueError(f"names: too many items (max {MAX_NAMES})")
            if any(not 1 <= len(n) <= MAX_NAME_LEN for n in names):
                raise ValueError(f"names: each name must be 1..{MAX_NAME_LEN} characters")
            params["names"] = names
        return ProductionRates.model_validate(await self._mod.call("mcp_production", params))

    async def production_totals(self, surface: str, kind: Kind) -> ProductionTotals:
        params = {"surface": surface, "kind": kind, "mode": "totals"}
        return ProductionTotals.model_validate(await self._mod.call("mcp_production", params))

    async def research(self) -> ResearchStatus:
        return ResearchStatus.model_validate(await self._mod.call("mcp_research"))

    async def technologies(
        self,
        names: list[str] | None = None,
        page: int = 1,
        page_size: int = 50,
        filter: TechFilter = "available",
    ) -> TechPage:
        params: dict[str, Any]
        if names is not None:
            _check_names(names)
            params = {"names": names}
        else:
            if page < 1:
                raise ValueError("page must be >= 1")
            if not 1 <= page_size <= MAX_PAGE_SIZE:
                raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
            params = {"page": page, "page_size": page_size, "filter": filter}
        return TechPage.model_validate(await self._mod.call("mcp_tech", params))

    async def entities(self, surface: str | None = None) -> EntityCounts:
        params: dict[str, Any] = {}
        if surface is not None:
            _check_surface(surface)
            params["surface"] = surface
        return EntityCounts.model_validate(await self._mod.call("mcp_entities", params))

    async def recount(self, surface: str) -> RecountResult:
        _check_surface(surface)
        result = await self._mod.call("mcp_recount", {"surface": surface})
        return RecountResult.model_validate(result)

    async def chat(self, text: str) -> None:
        # Rate limiting is owned by the server layer.
        await self._mod.call("mcp_chat", {"text": sanitize(text)})
