"""Turns claude's outline of an existing program (IMPORT_SCHEMA) into the file form of a flow graph."""
import uuid

from editor.export import NOTE_HEADINGS, PROJECT_NOTE_KIND
from editor.items import GROUP_KIND, NODE_KINDS, NodeItem, RegionItem, connection_error
from editor.scene import FORMAT_VERSION, EditorScene

COLUMN = 300  # distance between the centres of boxes side by side
ROW = 180  # distance between the layers of the flow
HALF_BOX = (130, 60)  # roughly half a box, for the rectangle of a logical group around its members
NOTE_KINDS = (PROJECT_NOTE_KIND, *NOTE_HEADINGS)


def _snap(value: float) -> float:
    grid = EditorScene.GRID_SIZE
    return float(round(value / grid) * grid)


def _layers(steps: list[str], succ: dict[str, list[str]]) -> dict[str, int]:
    """Longest path from the roots; the edges that close a loop (found by depth-first search) are left out."""
    on_stack, done, order, back = set(), set(), [], set()

    def visit(v: str) -> None:
        on_stack.add(v)
        for w in succ[v]:
            if w in on_stack:
                back.add((v, w))
            elif w not in done:
                visit(w)
        on_stack.discard(v)
        done.add(v)
        order.append(v)

    targets = {w for v in steps for w in succ[v]}
    for v in [v for v in steps if v not in targets] + steps:  # roots first, then what only a loop reaches
        if v not in done:
            visit(v)
    layer = dict.fromkeys(steps, 0)
    for v in reversed(order):  # a topological order once the loop edges are gone
        for w in succ[v]:
            if (v, w) not in back:
                layer[w] = max(layer[w], layer[v] + 1)
    return layer


def graph_from_outline(outline: dict) -> tuple[dict, int]:
    """The file form of the graph claude described, laid out, and how many of its entries were dropped.

    Entries the editor would refuse (unknown types or ids, connections its rules forbid, connections between
    canvases) are dropped instead of failing the import. Every id is replaced by a new uuid like the editor's own.
    """
    dropped = 0
    ids: dict[str, str] = {}  # claude's id -> uuid, for nodes, cases and logical groups

    def new_id(key) -> str | None:
        key = str(key)
        if key in ids:
            return None
        ids[key] = uuid.uuid4().hex
        return ids[key]

    def entries(name: str) -> list[dict]:
        value = outline.get(name)
        return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []

    nodes, groups = [], {}  # groups: uuid -> claude's group id of the node
    owner = {}  # case uuid -> decision uuid
    for entry in entries("nodes"):
        kind = entry.get("type")
        node_id = new_id(entry.get("id")) if kind in NODE_KINDS and NODE_KINDS[kind].insert else None
        if node_id is None:
            dropped += 1
            continue
        node = {"id": node_id, "type": kind, "x": 0.0, "y": 0.0, "title": str(entry.get("title", ""))}
        cases = [case for case in entry.get("cases") or [] if isinstance(case, dict)]
        if kind == "decision" and len(cases) >= 2:  # otherwise the decision keeps its two default cases
            node["cases"] = [
                {"id": new_id(case.get("id")) or uuid.uuid4().hex, "title": str(case.get("title", ""))}
                for case in cases
            ]
            owner.update((case["id"], node_id) for case in node["cases"])
        nodes.append(node)
        if entry.get("group") is not None:
            groups[node_id] = str(entry["group"])
    by_id = {node["id"]: node for node in nodes}
    for node in nodes:
        group = ids.get(groups.get(node["id"], ""))
        if group in by_id and by_id[group]["type"] == GROUP_KIND:
            node["group"] = group
    for node in nodes:  # a group inside itself, directly or not, goes back to the top canvas
        seen, group = {node["id"]}, node.get("group")
        while group is not None and group not in seen:
            seen.add(group)
            group = by_id[group].get("group")
        if group is not None:
            del node["group"]
            dropped += 1

    def box(end: str) -> str:
        return owner.get(end, end)

    # Throwaway items, so the editor's own rules decide which connections may stay.
    items = {node["id"]: NodeItem.from_dict(node) for node in nodes}
    ends = {**items, **{case.id: case for item in items.values() for case in item.cases}}
    edges, pairs = [], set()
    for entry in entries("edges"):
        source, target = ids.get(str(entry.get("source"))), ids.get(str(entry.get("target")))
        if (
            source in ends and target in ends and connection_error(ends[source], ends[target]) is not None
            and {by_id[box(source)]["type"], by_id[box(target)]["type"]} & set(NOTE_KINDS)
        ):
            source, target = target, source  # a note's connection has no direction, so the step may start it
        if (
            source in ends and target in ends and (source, target) not in pairs
            and by_id[box(source)].get("group") == by_id[box(target)].get("group")
            and box(source) != box(target)
            and connection_error(ends[source], ends[target]) is None
        ):
            pairs.add((source, target))
            edges.append({"source": source, "target": target})
        else:
            dropped += 1

    region_entries = entries("regions")
    # A step's first logical group, so the members of one group end up side by side in their layer.
    region_of = {}
    for index, entry in enumerate(region_entries):
        for member in entry.get("members") or []:
            region_of.setdefault(ids.get(str(member)), index)

    for canvas in {node.get("group") for node in nodes}:
        here = [node["id"] for node in nodes if node.get("group") == canvas]
        steps = [n for n in here if by_id[n]["type"] not in NOTE_KINDS]
        succ = {n: [] for n in steps}
        for edge in edges:
            source, target = box(edge["source"]), box(edge["target"])
            if source in succ and target in succ and target not in succ[source]:
                succ[source].append(target)
        layer = _layers(steps, succ)
        rows: dict[int, list[str]] = {}
        for n in steps:
            rows.setdefault(layer[n], []).append(n)
        width = max((len(row) for row in rows.values()), default=0)
        for number, row in rows.items():
            row.sort(key=lambda n: region_of.get(n, len(region_entries)))
            for index, n in enumerate(row):
                by_id[n]["x"] = _snap((index - (len(row) - 1) / 2) * COLUMN)
                by_id[n]["y"] = _snap(number * ROW)
        notes = [n for n in here if n not in succ]
        for index, n in enumerate(notes):  # a column left of the flow
            by_id[n]["x"] = _snap(-(width / 2 + 1) * COLUMN)
            by_id[n]["y"] = _snap(index * ROW)

    regions = []
    for entry in region_entries:
        members = [by_id[ids[m]] for m in map(str, entry.get("members") or []) if ids.get(m) in by_id]
        canvas = members[0].get("group") if members else None
        members = [m for m in members if m.get("group") == canvas]
        region_id = new_id(entry.get("id")) if members else None
        if region_id is None:
            dropped += 1
            continue
        # shortcut: a box that is not a member but lies in this rectangle becomes one; upgrade by laying out
        # each logical group as a block of its own.
        left = min(m["x"] for m in members) - HALF_BOX[0]
        top = min(m["y"] for m in members) - HALF_BOX[1] - RegionItem.HEADER
        region = {
            "id": region_id,
            "x": _snap(left),
            "y": _snap(top),
            "w": _snap(max(m["x"] for m in members) + HALF_BOX[0] - left),
            "h": _snap(max(m["y"] for m in members) + HALF_BOX[1] - top),
            "title": str(entry.get("title", "")),
        }
        if canvas is not None:
            region["group"] = canvas
        regions.append(region)

    return {"version": FORMAT_VERSION, "nodes": nodes, "edges": edges, "regions": regions}, dropped
