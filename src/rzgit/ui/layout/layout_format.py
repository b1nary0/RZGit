"""The saved form of a window layout (spec §6.1): ``to_dict`` writes a
``LayoutState`` as JSON-ready data, ``from_dict`` reads it back.

``from_dict`` raises ``LayoutError`` on a structural error (version, node type,
fields) and drops ``sizes`` and ``share`` that don't fit, so the splitter shares
space evenly. Any version but ``FORMAT_VERSION`` is a ``LayoutError``: there are
no migrations. The result isn't normalized (``layout_model.normalize``).

A split's ``by_hand`` (RZG-90) is written only when set, and read as set only when
it is ``true``. It needed no new version: this version and the ones before it
read only the keys they know, so an older app shows the layout and fits its splits.
"""

from __future__ import annotations

from typing import Any

from rzgit.ui.layout.layout_model import (
    Anchor,
    Area,
    Arrangement,
    LayoutError,
    LayoutNode,
    LayoutState,
    Orientation,
    PanelNode,
    SplitNode,
    TabsNode,
    valid_sizes,
)

FORMAT_VERSION = 3


def to_dict(state: LayoutState) -> dict[str, Any]:
    """JSON-ready form: ``{"version": 3, "arrangement": ..., "sizes": [s, m],
    "areas": {"controls": ..., "sidebar": ..., "main": ...}, "hidden": {...}}``."""
    data: dict[str, Any] = {
        "version": FORMAT_VERSION,
        "arrangement": str(state.arrangement),
        "areas": {str(a): _node_to_dict(t) if t is not None else None
                  for a, t in state.areas.items()},
        "hidden": {pid: _anchor_to_dict(a) for pid, a in sorted(state.hidden.items())},
    }

    if state.sizes is not None:
        data["sizes"] = list(state.sizes)

    return data


def _node_to_dict(node: LayoutNode) -> dict[str, Any]:
    match node:
        case PanelNode():
            return {"type": "panel", "panel_id": node.panel_id}
        case SplitNode():
            data: dict[str, Any] = {
                "type": "split",
                "orientation": str(node.orientation),
                "children": [_node_to_dict(c) for c in node.children],
            }

            if node.sizes is not None:
                data["sizes"] = list(node.sizes)

            if node.by_hand:
                data["by_hand"] = True

            return data
        case TabsNode():
            return {
                "type": "tabs",
                "current": node.current,
                "children": [_node_to_dict(c) for c in node.children],
            }

    raise TypeError(f"not a layout node: {node!r}")


def _anchor_to_dict(anchor: Anchor) -> dict[str, Any]:
    data: dict[str, Any] = {
        "neighbors": list(anchor.neighbors),
        "container": str(anchor.orientation) if anchor.orientation else _TABS,
        "before": anchor.before,
    }

    if anchor.share is not None:
        data["share"] = anchor.share

    if anchor.area is not None:
        data["area"] = str(anchor.area)

    return data


_TABS = "tabs"


def from_dict(data: Any) -> LayoutState:
    """Parse ``to_dict`` output. Raises ``LayoutError`` on structural errors and on
    any other version. ``sizes`` and ``share`` that don't fit are dropped, not
    rejected. The result is not normalized: callers run ``LayoutState.normalized``
    with the known ids.
    """
    if not isinstance(data, dict):
        raise LayoutError("layout is not an object")

    version = data.get("version")

    if version != FORMAT_VERSION:
        raise LayoutError(f"unsupported layout version: {version!r}")

    arrangement_name = _field(data, "arrangement", str)

    try:
        arrangement = Arrangement(arrangement_name)
    except ValueError as exc:
        raise LayoutError(f"unknown arrangement: {arrangement_name!r}") from exc

    raw = _field(data, "areas", dict)
    areas: dict[Area, LayoutNode | None] = {}

    for name, node in raw.items():
        try:
            area = Area(name)
        except ValueError as exc:
            raise LayoutError(f"unknown area: {name!r}") from exc

        if node is not None and not isinstance(node, dict):
            raise LayoutError(f"area {name!r} must be a node or null")

        areas[area] = _node_from_dict(node) if node is not None else None

    sizes = valid_sizes(data.get("sizes"), 2)
    return LayoutState(areas, arrangement, sizes, _hidden_from_dict(data))  # type: ignore[arg-type]


def _hidden_from_dict(data: dict[str, Any]) -> dict[str, Anchor]:
    hidden = _field(data, "hidden", dict)

    if not all(isinstance(v, dict) for v in hidden.values()):
        raise LayoutError("hidden panels' anchors must be objects")

    return {pid: _anchor_from_dict(a) for pid, a in hidden.items()}


def _anchor_from_dict(data: dict[str, Any]) -> Anchor:
    neighbors = _field(data, "neighbors", list)

    if not all(isinstance(n, str) for n in neighbors):
        raise LayoutError("an anchor's neighbors must be panel ids")

    container = _field(data, "container", str)

    if container == _TABS:
        orientation = None
    else:
        try:
            orientation = Orientation(container)
        except ValueError as exc:
            raise LayoutError(f"unknown anchor container: {container!r}") from exc

    before = _field(data, "before", bool)
    share = data.get("share")

    if not (type(share) in (int, float) and 0 < share < 1):
        share = None

    saved_area = data.get("area")
    area = Area(saved_area) if saved_area in tuple(Area) else None  # unknown: its default area
    return Anchor(tuple(neighbors), orientation=orientation, before=before, share=share,
                  area=area)


def _node_from_dict(data: dict[str, Any]) -> LayoutNode:
    kind = data.get("type")

    if kind == "panel":
        return PanelNode(_field(data, "panel_id", str))

    if kind == "split":
        try:
            orientation = Orientation(_field(data, "orientation", str))
        except ValueError as exc:
            raise LayoutError(f"unknown orientation: {data['orientation']!r}") from exc

        children = tuple(_children(data))
        return SplitNode(orientation, children, valid_sizes(data.get("sizes"), len(children)),
                         by_hand=data.get("by_hand") is True)

    if kind == "tabs":
        tabs = tuple(_children(data))

        if not all(isinstance(t, PanelNode) for t in tabs):
            raise LayoutError("tabs can only hold panels")

        current = data.get("current", 0)

        if type(current) is not int:
            raise LayoutError(f"tabs 'current' must be an integer, not {current!r}")

        return TabsNode(tabs, current)

    raise LayoutError(f"unknown layout node type: {kind!r}")


def _children(data: dict[str, Any]) -> list[LayoutNode]:
    items = _field(data, "children", list)

    if not all(isinstance(item, dict) for item in items):
        raise LayoutError("layout children must be objects")

    return [_node_from_dict(item) for item in items]


def _field(data: dict[str, Any], name: str, kind: type) -> Any:
    value = data.get(name)

    if not isinstance(value, kind):
        raise LayoutError(f"layout field {name!r} must be {kind.__name__}, not {value!r}")

    return value
