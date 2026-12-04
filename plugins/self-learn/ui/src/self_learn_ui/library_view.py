"""Presentation of a bounded host library response."""
from urllib.parse import quote, urlencode

from . import ledger

VIEWS = {
    "active": "All active lessons", "pending": "Waiting", "postponed": "Postponed",
    "seen": "Seen again", "retired": "Retired", "replaced": "Replaced", "rejected": "Rejected",
}
SORTS = {"name": "Name", "pending": "Most waiting", "postponed": "Most postponed"}
KINDS = {
    "anti-pattern": "Something to avoid",
    "reasoning-pattern": "A way of thinking",
    "surface-rule": "A rule for one place",
    "knowledge": "A fact",
    "behavior": "A way to work",
}


def lesson_kind(kind: str) -> str:
    return KINDS.get(kind) or (kind or "").replace("-", " ").capitalize()


def bucket_url(scope: str, name: str) -> str:
    return f"/bucket/{quote(scope, safe='')}/{quote(name, safe='')}"


def browse_context(page: dict, scope: str, name: str, view: str, kind: str,
                   order: str, path: str) -> dict:
    """Keep selected place identity scoped, including in the quiet groups."""
    if not (isinstance(page.get("rows"), list) and isinstance(page.get("places"), list)
            and isinstance(page.get("matching"), int) and isinstance(page.get("totals"), dict)
            and isinstance(page.get("place_count"), int) and "next_cursor" in page):
        raise ledger.ReadFailed("The lesson directory is incomplete.")
    for row in page["rows"]:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ledger.ReadFailed("A lesson row is incomplete.")
    places = []
    for place in page["places"]:
        if not (isinstance(place, dict) and isinstance(place.get("counts"), dict)
                and isinstance(place["counts"].get("active"), int)
                and all(isinstance(place.get(key), str) for key in ("scope", "name", "label"))):
            raise ledger.ReadFailed("A lesson place is incomplete.")
        # The host may use the entire path as the label of a worktree.
        label = place["label"].replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        parent = (place.get("parent") or "").replace("\\", "/").rstrip("/")
        places.append({**place, "label": label or place["label"], "parent_tail": "/".join(parent.split("/")[-2:])})
    selected = next((p for p in places if (p["scope"], p["name"]) == (scope, name)), None)

    def sort_key(place: dict) -> tuple:
        count = 0 if order == "name" else place["counts"].get(order, 0)
        return (-count, place["label"].casefold(), place["name"])

    groups = {}
    for group in ("project", "skill"):
        members = sorted((p for p in places if p["scope"] == group), key=sort_key)
        groups[group] = {
            "busy": members if order != "name" else [p for p in members if p["counts"]["active"] > 1],
            "quiet": [] if order != "name" else [p for p in members if p["counts"]["active"] <= 1],
        }
    params = {k: v for k, v in (("view", view if view != "place" else ""),
                                ("kind", kind), ("sort", order if order != "name" else "")) if v}
    cursor = page["next_cursor"]
    return dict(page=page, selected=selected, groups=groups, views=VIEWS, sorts=SORTS,
                kinds=sorted(set(KINDS) | {r["kind"] for r in page["rows"] if r.get("kind")}
                             | ({kind} if kind else set())),
                view=view, kind=kind, order=order, path=path,
                global_place=next((p for p in places if (p["scope"], p["name"]) == ("user", "user")), None),
                queue_url=bucket_url(scope, name) + "?queue=1",
                more_url=path + "?" + urlencode({**params, "cursor": cursor}) if cursor else None)
