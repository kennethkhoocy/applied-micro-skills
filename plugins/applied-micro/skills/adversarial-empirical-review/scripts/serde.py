"""Serialization helpers for crash-safe, separate-process driver resume.

`to_jsonable` converts any contracts dataclass/enum/Path tree to JSON-safe values.
`from_jsonable` reconstructs a dataclass instance from such a tree using its resolved
type hints. Callable fields (e.g. CheckSpec.run) are never serialized — the driver
persists check *ids* and re-resolves callables via battery.discover_checks on load.

Depends only on `contracts` and the standard library.
"""

from __future__ import annotations

import dataclasses
import enum
import json
import typing
from pathlib import Path
from typing import Any, get_args, get_origin

import contracts

#: Resolve string annotations (contracts uses `from __future__ import annotations`).
_NS = {**vars(contracts), "Path": Path}
_HINT_CACHE: dict[type, dict[str, Any]] = {}


def to_jsonable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, enum.Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if callable(obj) and not dataclasses.is_dataclass(obj):
        return None  # do not serialize callables
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        out = {}
        for f in dataclasses.fields(obj):
            val = getattr(obj, f.name)
            if callable(val) and not dataclasses.is_dataclass(val):
                continue  # skip Callable fields like CheckSpec.run
            out[f.name] = to_jsonable(val)
        return out
    if isinstance(obj, (list, tuple, set)):
        return [to_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    return obj  # last resort; let json raise if truly unsupported


def _hints(cls: type) -> dict[str, Any]:
    if cls not in _HINT_CACHE:
        try:
            _HINT_CACHE[cls] = typing.get_type_hints(cls, globalns=_NS)
        except Exception:
            _HINT_CACHE[cls] = {f.name: Any for f in dataclasses.fields(cls)}
    return _HINT_CACHE[cls]


def _coerce(value: Any, hint: Any) -> Any:
    if value is None:
        return None
    origin = get_origin(hint)
    # Optional[X] / Union[...]
    if origin is typing.Union:
        args = [a for a in get_args(hint) if a is not type(None)]
        for a in args:
            try:
                return _coerce(value, a)
            except Exception:
                continue
        return value
    if origin in (list, tuple, set):
        (inner,) = get_args(hint) or (Any,)
        return [_coerce(v, inner) for v in value]
    if origin is dict:
        return dict(value)
    if isinstance(hint, type):
        if issubclass(hint, enum.Enum):
            return hint(value)
        if hint is Path:
            return Path(value)
        if dataclasses.is_dataclass(hint):
            return from_jsonable(hint, value)
    return value


def from_jsonable(cls: type, data: Any) -> Any:
    """Reconstruct a dataclass instance of `cls` from a json-decoded dict."""
    if data is None:
        return None
    if not dataclasses.is_dataclass(cls):
        return data
    hints = _hints(cls)
    kwargs: dict[str, Any] = {}
    field_names = {f.name for f in dataclasses.fields(cls)}
    for name in field_names:
        if name not in data:
            continue
        kwargs[name] = _coerce(data[name], hints.get(name, Any))
    return cls(**kwargs)


def dumps(obj: Any, **kw) -> str:
    return json.dumps(to_jsonable(obj), indent=2, **kw)


def write_json(path: Path | str, obj: Any) -> None:
    """Atomic-ish write: temp file then replace, so a crash never leaves a half file."""
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(dumps(obj), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))
