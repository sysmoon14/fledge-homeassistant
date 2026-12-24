"""Scenes cards: several scenes on one card, one picked from its list.

A scenes card has an id of its own in the cards' order
(SCENES_DOMAIN.<key>, never a real entity) and its scenes in the entry's
options (CONF_SCENES). The Nest takes it for a select's card, which every
build with cards has: its options are the scenes' names, the chosen one the
scene last activated, and choosing one activates it.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

import voluptuous as vol

from homeassistant.core import State
from homeassistant.helpers import config_validation as cv

from .cards import MAX_OPTIONS, Call
from .const import SCENES_DOMAIN

NAME = "Scenes"
ICON = "mdi:palette"
# What parts a room's name from its scene's: "Bedroom - Evening".
BETWEEN = " -–—:·|/"


def scene_entity(value: Any) -> str:
    """An entity a scenes card can have."""
    entity = cv.entity_id(value)
    if entity.partition(".")[0] != "scene":
        raise vol.Invalid(f"{entity} isn't a scene")
    return entity


SCHEMA = vol.Schema({
    vol.Optional("scenes", default=[]): vol.All([scene_entity], vol.Length(max=MAX_OPTIONS)),
})


def is_scenes(entity_id: Any) -> bool:
    """Whether an id in the cards' order is a scenes card's."""
    return isinstance(entity_id, str) and entity_id.startswith(f"{SCENES_DOMAIN}.")


def settings(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """A scenes card's settings, each scene once."""
    try:
        chosen = SCHEMA(dict(raw or {}))
    except vol.Invalid:
        chosen = SCHEMA({})
    chosen["scenes"] = list(dict.fromkeys(chosen["scenes"]))
    return chosen


def kept(raw: Mapping[str, Any] | None, entities: list[str]) -> dict[str, dict[str, Any]]:
    """The scenes cards among `entities` (the cards' order), by id."""
    return {card_id: settings((raw or {}).get(card_id)) for card_id in entities if is_scenes(card_id)}


def entities(chosen: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Every scene on a scenes card."""
    return sorted({e for one in chosen.values() for e in one["scenes"]})


def _short(name: str, rooms: list[str]) -> str:
    """A scene's name without its room's before it, if that leaves one."""
    for room in rooms:
        if room and name.casefold().startswith(room.casefold()):
            rest = name[len(room):]
            if rest[:1] in BETWEEN and (rest := rest.strip(BETWEEN)):
                return rest
    return name


def labels(card: Mapping[str, Any], get: Callable[[str], State | None],
           rooms: Callable[[str], list[str]] = lambda _: []) -> dict[str, str]:
    """The card's scenes Home Assistant knows, each by what the Nest calls
    it: its name less its room's (`rooms`), whole where two would be the
    same, and numbered where they still are. The Nest answers with one."""
    whole = {e: str(state.attributes.get("friendly_name") or e)
             for e in card["scenes"] if (state := get(e)) is not None}
    short = {e: _short(name, rooms(e)) for e, name in whole.items()}
    out: dict[str, str] = {}
    for entity, name in short.items():
        if list(short.values()).count(name) > 1:
            name = whole[entity]
        given, n = name, 2
        while name in out:
            name, n = f"{given} {n}", n + 1
        out[name] = entity
    return out


def card(card_id: str, chosen: Mapping[str, Any], get: Callable[[str], State | None],
         rooms: Callable[[str], list[str]] = lambda _: [], given: str | None = None) -> dict[str, Any]:
    """A scenes card as the Nest takes it. A scene's state is when it was
    last activated: the latest is what shows, none if none ever was."""
    named = labels(chosen, get, rooms)
    ran = {name: state.state for name, entity in named.items()
           if (state := get(entity)) is not None and state.state not in ("unknown", "unavailable")}
    return {"kind": "options", "id": card_id, "name": (given or "").strip() or NAME, "icon": ICON,
            "options": list(named), "current": max(ran, key=ran.__getitem__) if ran else None}


def command(payload: Mapping[str, Any], chosen: Mapping[str, Mapping[str, Any]], get: Callable[[str], State | None],
            rooms: Callable[[str], list[str]] = lambda _: []) -> Call | None:
    """The scene chosen on a scenes card, to activate; None for anything
    but one of its own."""
    card_id, option = payload.get("id"), payload.get("option")
    if payload.get("action") != "select" or not isinstance(card_id, str) or not isinstance(option, str) or card_id not in chosen:
        return None
    entity = labels(chosen[card_id], get, rooms).get(option)
    return Call("scene", "turn_on", entity, {}) if entity else None
