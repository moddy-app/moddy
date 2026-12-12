"""Machine-readable module configuration (PLAN §6.4, P2-03).

A module that sets ``ModuleBase.CONFIG_SCHEMA`` (a Pydantic model) can be read
and changed by a shade through the generic ``<module>.get_config`` /
``<module>.configure`` / ``<module>.set_state`` actions
(``services/module_config_actions.py``). Modules without one stay read-only
for the shades.

The schema **describes** the JSON already stored in
``guilds.data.modules.<id>`` (same keys, same types): it never replaces the
module's ``validate_config``, which stays the final authority at save time.
It adds what a model needs: types, limits, descriptions, and which fields a
shade may write.

Pure: no Discord, no database. Everything here is tested without a bot.

**Field markers** (``Field(json_schema_extra=...)``):

- :data:`READ_ONLY`: kept as stored, never in the patch a shade sends
  (``version``, ``created_by``, a privacy opt-in such as
  ``ai_detector.openai_check``);
- :data:`FREE_TEXT`: text written by people and shown to members (a welcome
  message). A shade's new text goes through the output moderation first;
- ``AUTO_ACTOR`` / ``AUTO_NOW``: read-only, filled for a new list entry with
  the requester's id / the current time, as ``/config`` does.

**Patch semantics** (what ``<module>.configure`` receives):

- a top-level field that is set replaces the stored value; a field that is
  absent or ``null`` is left as it is;
- a list of entries that have an ``id`` (welcome messages) is merged by id:
  ``{"id": X, ...}`` changes only the given fields of entry X,
  ``{"id": X, "remove": true}`` removes it, an entry without ``id`` is added,
  entries not mentioned are kept;
- a map of settings (``adaptive_slowmode.channels``) is merged by key:
  ``{key: {...}}`` adds or changes that key, ``{key: null}`` removes it.
"""

from __future__ import annotations

import copy
import json
import typing
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple, Type

from pydantic import BaseModel, Field, StringConstraints, ValidationError, create_model

READ_ONLY = {"read_only": True}
FREE_TEXT = {"free_text": True}
AUTO_ACTOR = {"read_only": True, "auto": "actor"}
AUTO_NOW = {"read_only": True, "auto": "now"}

#: A Discord id (channel, role) as stored: an integer.
Snowflake = typing.Annotated[int, Field(ge=1)]
#: A Discord id used as a JSON object key (always a string in JSON).
SnowflakeKey = typing.Annotated[str, StringConstraints(pattern=r"^[0-9]{1,22}$")]

KEY = "id"
REMOVE = "remove"

#: A snapshot bigger than this is not stored (its row says ``too_large``).
SNAPSHOT_MAX_BYTES = 64_000
SNAPSHOT_VERSION = 1

VALUE, KEYED_LIST, KEYED_MAP = "value", "keyed_list", "keyed_map"


class PatchError(ValueError):
    """A patch that cannot apply (an unknown entry id, a key to remove that is absent)."""

    def __init__(self, field: str, error: str):
        super().__init__(f"{field}: {error}")
        self.field, self.error = field, error


# --------------------------------------------------------------------------- #
# Introspection
# --------------------------------------------------------------------------- #

def _extra(field) -> dict:
    extra = getattr(field, "json_schema_extra", None)
    return extra if isinstance(extra, dict) else {}


def is_read_only(field) -> bool:
    return bool(_extra(field).get("read_only"))


def is_free_text(field) -> bool:
    return bool(_extra(field).get("free_text"))


def _unwrap_optional(annotation):
    if typing.get_origin(annotation) is typing.Union:
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def _model(annotation) -> Optional[Type[BaseModel]]:
    annotation = _unwrap_optional(annotation)
    if typing.get_origin(annotation) is typing.Annotated:
        annotation = typing.get_args(annotation)[0]
    return annotation if isinstance(annotation, type) and issubclass(annotation, BaseModel) else None


def field_kind(field) -> Tuple[str, Optional[Type[BaseModel]]]:
    """``(kind, entry model)`` of a schema field: a plain value, a list of
    entries with an ``id``, or a map of settings."""
    annotation = _unwrap_optional(field.annotation)
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin in (list, List) and args:
        entry = _model(args[0])
        if entry is not None and KEY in entry.model_fields:
            return KEYED_LIST, entry
    if origin in (dict, Dict) and len(args) == 2:
        entry = _model(args[1])
        if entry is not None:
            return KEYED_MAP, entry
    return VALUE, None


def writable_fields(schema: Type[BaseModel]) -> List[str]:
    """Top-level fields a shade may set."""
    return [name for name, field in schema.model_fields.items() if not is_read_only(field)]


# --------------------------------------------------------------------------- #
# Patch models (what the model sends)
# --------------------------------------------------------------------------- #

_PATCH_CACHE: Dict[Tuple[type, str], Type[BaseModel]] = {}


def _optional(field, description: Optional[str] = None):
    annotation = field.annotation
    if field.metadata:
        annotation = typing.Annotated[(annotation, *field.metadata)]
    return (Optional[annotation], Field(None, description=description or field.description))


def _entry_patch(entry: Type[BaseModel], *, keyed: bool) -> Type[BaseModel]:
    cache_key = (entry, "keyed" if keyed else "map")
    if cache_key in _PATCH_CACHE:
        return _PATCH_CACHE[cache_key]
    fields: Dict[str, Any] = {}
    for name, field in entry.model_fields.items():
        if name == KEY and keyed:
            fields[name] = (Optional[str], Field(
                None, max_length=64, description="Id of an existing entry to change or remove "
                                                 "(from get_config). Omit it to add a new entry."))
        elif not is_read_only(field):
            fields[name] = _field_patch(field)
    if keyed:
        fields[REMOVE] = (Optional[bool], Field(None, description="true: remove the entry `id`."))
    model = create_model(f"{entry.__name__}Patch", __config__={"extra": "forbid"}, **fields)
    _PATCH_CACHE[cache_key] = model
    return model


def nested_model(field) -> Optional[Type[BaseModel]]:
    """The model of a field holding ONE nested object (``tickets.settings``), else None."""
    if field_kind(field)[0] != VALUE:
        return None
    return _model(field.annotation)


def _field_patch(field):
    """The patch type of one writable field: entries merged by id, maps by key,
    a nested object by field, anything else replaced."""
    kind, entry = field_kind(field)
    if kind == KEYED_LIST:
        item = _entry_patch(entry, keyed=True)
        return (Optional[List[item]], Field(
            None, max_length=25, description=(
                (field.description or "") + " Merged by id: entries you do not list are "
                "kept.").strip()))
    if kind == KEYED_MAP:
        value = _entry_patch(entry, keyed=False)
        key_type = typing.get_args(_unwrap_optional(field.annotation))[0]
        return (Optional[Dict[key_type, Optional[value]]], Field(
            None, description=((field.description or "") + " Merged by key: a key set to "
                               "null is removed, keys you do not list are kept.").strip()))
    nested = nested_model(field)
    if nested is not None:
        return (Optional[_entry_patch(nested, keyed=False)], Field(
            None, description=((field.description or "") + " Merged by field: fields you do "
                               "not set are kept.").strip()))
    return _optional(field)


def patch_model(schema: Type[BaseModel]) -> Type[BaseModel]:
    """The parameters of ``<module>.configure``: every writable field, optional."""
    cache_key = (schema, "top")
    if cache_key in _PATCH_CACHE:
        return _PATCH_CACHE[cache_key]
    fields: Dict[str, Any] = {}
    for name, field in schema.model_fields.items():
        if is_read_only(field):
            continue
        fields[name] = _field_patch(field)
    model = create_model(f"{schema.__name__}Patch", __config__={"extra": "forbid"}, **fields)
    _PATCH_CACHE[cache_key] = model
    return model


# --------------------------------------------------------------------------- #
# Applying a patch
# --------------------------------------------------------------------------- #

def _dump(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_unset=True, exclude_none=True)
    if isinstance(value, list):
        return [_dump(v) for v in value]
    if isinstance(value, dict):
        return {k: _dump(v) for k, v in value.items()}
    return value


def _auto_values(entry: Type[BaseModel], actor_id: Optional[int], now: str) -> dict:
    out = {}
    for name, field in entry.model_fields.items():
        auto = _extra(field).get("auto")
        if auto == "actor" and actor_id is not None:
            out[name] = actor_id
        elif auto == "now":
            out[name] = now
    return out


def _merge_list(name: str, entry: Type[BaseModel], current: Any, patch: list,
                actor_id: Optional[int], now: str) -> list:
    items = [dict(e) for e in (current or []) if isinstance(e, dict)]
    by_id = {str(e.get(KEY)): e for e in items if e.get(KEY) is not None}
    removed = set()
    for change in patch:
        data = _dump(change)
        entry_id = data.pop(KEY, None)
        remove = bool(data.pop(REMOVE, False))
        if entry_id is not None:
            target = by_id.get(str(entry_id))
            if target is None or str(entry_id) in removed:
                raise PatchError(name, f"no entry with id {entry_id!r}")
            if remove:
                removed.add(str(entry_id))
            else:
                _merge_into(entry, target, data, actor_id, now, prefix=f"{name}.{entry_id}")
        elif remove:
            raise PatchError(name, "remove needs the id of an existing entry")
        else:
            items.append({**_auto_values(entry, actor_id, now), **data})
    return [e for e in items if str(e.get(KEY)) not in removed]


def _merge_into(model: Type[BaseModel], target: dict, data: dict,
                actor_id: Optional[int], now: str, *, prefix: str) -> None:
    """``data`` (a dumped entry patch) into ``target``, merging nested lists by
    id and nested objects by field, like the top level."""
    for key, value in data.items():
        field = model.model_fields.get(key)
        kind, entry = field_kind(field) if field is not None else (VALUE, None)
        if kind == KEYED_LIST and isinstance(value, list):
            target[key] = _merge_list(f"{prefix}.{key}", entry, target.get(key), value,
                                      actor_id, now)
        elif kind == KEYED_MAP and isinstance(value, dict):
            target[key] = _merge_map(f"{prefix}.{key}", target.get(key), value)
        elif (field is not None and nested_model(field) is not None
              and isinstance(value, dict) and isinstance(target.get(key), dict)):
            target[key] = {**target[key], **value}
        else:
            target[key] = value


def _merge_map(name: str, current: Any, patch: dict) -> dict:
    out = {str(k): dict(v) if isinstance(v, dict) else v for k, v in (current or {}).items()}
    for key, change in patch.items():
        key = str(key)
        if change is None:
            if key not in out:
                raise PatchError(name, f"no key {key!r} to remove")
            out.pop(key)
        elif isinstance(out.get(key), dict):
            out[key].update(_dump(change))
        else:
            out[key] = _dump(change)
    return out


def apply_patch(schema: Type[BaseModel], current: Dict[str, Any], patch: BaseModel, *,
                actor_id: Optional[int] = None, now: Optional[str] = None) -> Dict[str, Any]:
    """``current`` (the config as the schema describes it) with ``patch`` applied.

    Raises :class:`PatchError`. ``current`` is not modified.
    """
    now = now or datetime.now(timezone.utc).isoformat()
    out = copy.deepcopy(dict(current or {}))
    for name in patch.model_fields_set:
        value = getattr(patch, name)
        if value is None or name not in schema.model_fields:
            continue
        kind, entry = field_kind(schema.model_fields[name])
        if kind == KEYED_LIST:
            out[name] = _merge_list(name, entry, out.get(name), value, actor_id, now)
        elif kind == KEYED_MAP:
            out[name] = _merge_map(name, out.get(name), value)
        elif nested_model(schema.model_fields[name]) is not None and isinstance(
                out.get(name), dict):
            out[name] = {**out[name], **_dump(value)}
        else:
            out[name] = _dump(value)
    return out


def is_empty(patch: BaseModel) -> bool:
    return all(getattr(patch, name) is None for name in patch.model_fields_set)


def errors_of(exc: ValidationError) -> List[Dict[str, str]]:
    return [{"field": ".".join(str(p) for p in err.get("loc", ())) or "config",
             "error": err.get("msg", "invalid")} for err in exc.errors()[:10]]


def validate(schema: Type[BaseModel], config: Dict[str, Any]
             ) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, str]]]:
    """``(config as stored, [])`` when it matches the schema, else ``(None, errors)``."""
    try:
        model = schema.model_validate(config)
    except ValidationError as exc:
        return None, errors_of(exc)
    return model.model_dump(mode="json"), []


# --------------------------------------------------------------------------- #
# Free text (moderated when a shade writes it)
# --------------------------------------------------------------------------- #

def free_texts(schema: Type[BaseModel], config: Dict[str, Any]) -> List[Tuple[tuple, str]]:
    """Every ``(path, text)`` of a :data:`FREE_TEXT` field in ``config``."""
    out: List[Tuple[tuple, str]] = []
    for name, field in schema.model_fields.items():
        value = (config or {}).get(name)
        if value is None:
            continue
        if is_free_text(field) and isinstance(value, str):
            out.append(((name,), value))
            continue
        kind, entry = field_kind(field)
        if kind == KEYED_LIST and isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, dict):
                    out.extend(((name, index) + path, text)
                               for path, text in free_texts(entry, item))
        elif kind == KEYED_MAP and isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, dict):
                    out.extend(((name, key) + path, text)
                               for path, text in free_texts(entry, item))
    return out


def new_free_texts(schema: Type[BaseModel], before: Dict[str, Any],
                   after: Dict[str, Any]) -> List[Tuple[tuple, str]]:
    """The free texts of ``after`` that ``before`` did not already hold."""
    known = {text for _, text in free_texts(schema, before)}
    return [(path, text) for path, text in free_texts(schema, after) if text not in known]


def set_path(config: Dict[str, Any], path: tuple, value: Any) -> None:
    node: Any = config
    for step in path[:-1]:
        node = node[step]
    node[path[-1]] = value


# --------------------------------------------------------------------------- #
# Diff and summary
# --------------------------------------------------------------------------- #

def _entries(value: Any) -> Dict[str, dict]:
    return {str(e.get(KEY)): e for e in (value or []) if isinstance(e, dict)}


def diff(schema: Type[BaseModel], before: Dict[str, Any], after: Dict[str, Any]) -> List[dict]:
    """What changed between two configs, field by field (keys of the schema only)."""
    before, after = before or {}, after or {}
    changes: List[dict] = []
    for name, field in schema.model_fields.items():
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        kind, _ = field_kind(field)
        if kind in (KEYED_LIST, KEYED_MAP):
            olds = _entries(old) if kind == KEYED_LIST else {
                str(k): v for k, v in (old or {}).items()}
            news = _entries(new) if kind == KEYED_LIST else {
                str(k): v for k, v in (new or {}).items()}
            changed = {}
            for key in olds.keys() & news.keys():
                a, b = olds[key] or {}, news[key] or {}
                fields = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
                if fields:
                    changed[key] = fields
            changes.append({"field": name, "kind": kind,
                            "added": sorted(news.keys() - olds.keys()),
                            "removed": sorted(olds.keys() - news.keys()),
                            "changed": dict(sorted(changed.items()))})
        else:
            changes.append({"field": name, "kind": VALUE, "before": old, "after": new})
    return changes


def short(value: Any, limit: int = 60) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False,
                                                           default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def change_lines(changes: Sequence[dict]) -> List[str]:
    """One English line per changed field (logs, the model)."""
    lines = []
    for change in changes:
        name = change["field"]
        if change["kind"] == VALUE:
            lines.append(f"{name}: {short(change['before'])} -> {short(change['after'])}")
            continue
        parts = []
        if change["added"]:
            parts.append(f"{len(change['added'])} added")
        if change["changed"]:
            what = ", ".join(f"{key} ({'/'.join(fields)})"
                             for key, fields in list(change["changed"].items())[:5])
            parts.append(f"{len(change['changed'])} changed: {what}")
        if change["removed"]:
            parts.append(f"{len(change['removed'])} removed ({', '.join(change['removed'][:5])})")
        lines.append(f"{name}: " + "; ".join(parts))
    return lines


def summary(module_id: str, changes: Sequence[dict], *, limit: int = 400) -> str:
    """The change in one English sentence (the shade says it in its own voice)."""
    if not changes:
        return f"Nothing changed in {module_id}."
    return short(f"Changed {module_id}: " + "; ".join(change_lines(changes)) + ".", limit)


# --------------------------------------------------------------------------- #
# What the model reads, what P2-04 restores
# --------------------------------------------------------------------------- #

def compact(schema: Type[BaseModel], config: Dict[str, Any], *, budget: int = 1000
            ) -> Dict[str, Any]:
    """``config`` for the model, under ``budget`` characters: long texts cut first."""
    for limit in (300, 160, 80, 40):
        view = copy.deepcopy(config or {})
        for path, text in free_texts(schema, view):
            if len(text) > limit:
                set_path(view, path, text[: limit - 1] + "…")
        if len(json.dumps(view, ensure_ascii=False, default=str)) <= budget:
            return view
    return {"note": "config too long to show in full", "fields": sorted(view)}


def snapshot(kind: str, module_id: str, before: Any, after: Any) -> Dict[str, Any]:
    """The before / after record kept in ``action_runs.snapshot`` (undo, P2-04).

    ``kind``: ``module_config`` (``before`` / ``after`` = the stored config,
    ``None`` = never configured) or ``module_state`` (the state strings).
    """
    record = {"version": SNAPSHOT_VERSION, "kind": kind, "module": module_id,
              "before": before, "after": after}
    size = len(json.dumps(record, ensure_ascii=False, default=str).encode("utf-8"))
    if size > SNAPSHOT_MAX_BYTES:
        return {"version": SNAPSHOT_VERSION, "kind": kind, "module": module_id,
                "too_large": True}
    return record


__all__ = [
    "READ_ONLY", "FREE_TEXT", "AUTO_ACTOR", "AUTO_NOW", "Snowflake", "SnowflakeKey", "PatchError", "patch_model",
    "apply_patch", "validate", "writable_fields", "free_texts", "new_free_texts", "set_path",
    "diff", "change_lines", "summary", "compact", "snapshot", "is_empty", "errors_of",
]
