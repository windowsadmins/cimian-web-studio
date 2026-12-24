"""Cimian catalogs: how they are named and read, and the checks a generated set
must pass before it replaces the repository's catalogs.

Cimian's makecatalogs reads each pkginfo into a typed model (YamlDotNet), fills
in its defaults, stamps each item with `loop_fingerprint`, and writes
`catalogs/<name>.yaml` as `items:` followed by the items. What it does with other
keys depends on its version (see `form_for`). The studio rebuilds every item the
same way from its own reading of the pkginfo and requires the generated files to
match it exactly, byte for byte.
"""

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any, cast

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import (
    AliasEvent,
    CollectionStartEvent,
    DocumentEndEvent,
    DocumentStartEvent,
    Event,
    MappingEndEvent,
    MappingStartEvent,
    NodeEvent,
    ScalarEvent,
    SequenceEndEvent,
    SequenceStartEvent,
    StreamEndEvent,
    StreamStartEvent,
)
from ruamel.yaml.tag import Tag

from cimian_web_studio.emitter import YamlDotNetEmitter

FOLDER = "catalogs"
SUFFIX = ".yaml"
# makecatalogs always writes this catalog, holding every pkginfo.
ALL = "All"


class CatalogError(ValueError):
    pass


def name_of(path: str) -> str:
    """The catalog a file holds: `catalogs/testing.yaml` holds `testing`."""
    file = path.rsplit("/", 1)[-1]
    return file.removesuffix(SUFFIX)


def file_for(name: str) -> str:
    return f"{FOLDER}/{name}{SUFFIX}"


# The model makecatalogs reads a pkginfo into (Cimian.CLI.Makecatalogs.Models),
# in the order it writes the fields. A field is a scalar type, a list of one,
# a nested model, or a list of nested models.
STR, BOOL, INT, DATE = "str", "bool", "int", "datetime"
Model = tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class ListOf:
    kind: Any


INSTALLER: Model = (
    ("location", STR),
    ("hash", STR),
    ("type", STR),
    ("size", INT),
    ("switches", ListOf(STR)),
    ("flags", ListOf(STR)),
    ("success_codes", ListOf(INT)),
    ("subcommand", STR),
    ("arguments", ListOf(STR)),
    ("args", ListOf(STR)),
    ("temp_dir", STR),
    ("product_code", STR),
    ("upgrade_code", STR),
    ("identity_name", STR),
)
INSTALL_ITEM: Model = tuple(
    (k, STR)
    for k in (
        "type",
        "path",
        "md5checksum",
        "version",
        "product_code",
        "upgrade_code",
        "display_name",
        "identity_name",
    )
)
REMOVAL_INFO: Model = (
    ("removal_days", INT),
    ("paths", ListOf(STR)),
    ("minimum_history_days", INT),
)
INSTALL_WINDOW: Model = (("start", STR), ("end", STR), ("weekdays", ListOf(STR)))
CHECK: Model = (
    ("registry", tuple((k, STR) for k in ("name", "version", "path", "value"))),
    ("file", tuple((k, STR) for k in ("path", "version", "hash"))),
    ("script", STR),
)
ITEM: Model = (
    ("name", STR),
    ("display_name", STR),
    ("identifier", STR),
    ("version", STR),
    ("description", STR),
    ("catalogs", ListOf(STR)),
    ("category", STR),
    ("developer", STR),
    ("icon_name", STR),
    ("requires", ListOf(STR)),
    ("update_for", ListOf(STR)),
    ("installs", ListOf(INSTALL_ITEM)),
    ("blocking_applications", ListOf(STR)),
    ("supported_architectures", ListOf(STR)),
    ("unattended_install", BOOL),
    ("unattended_uninstall", BOOL),
    ("unused_software_removal_info", REMOVAL_INFO),
    ("minimum_os_version", STR),
    ("maximum_os_version", STR),
    ("minimum_cimian_version", STR),
    ("installable_condition", STR),
    ("installer", INSTALLER),
    ("uninstaller", ListOf(INSTALLER)),
    ("preinstall_script", STR),
    ("postinstall_script", STR),
    ("preuninstall_script", STR),
    ("postuninstall_script", STR),
    ("installcheck_script", STR),
    ("uninstallcheck_script", STR),
    ("uninstallable", BOOL),
    ("install_script", STR),
    ("uninstall_script", STR),
    ("version_script", STR),
    ("restart_action_for_uninstall", STR),
    ("restart_action", STR),
    ("installer_timeout", INT),
    ("force_install_after_date", DATE),
    ("precache", BOOL),
    ("check", CHECK),
    ("install_window", INSTALL_WINDOW),
    ("OnDemand", BOOL),
    ("recurring", BOOL),
    ("loop_fingerprint", STR),
)


@dataclass(frozen=True)
class Form:
    """How one range of makecatalogs releases writes catalogs."""

    model: Model
    # Keys outside the model are copied into the entry, at any depth.
    carries: bool = False
    # `${{ name }}` is replaced, and a pkginfo with no name is left out.
    variables: bool = False


def _without(*keys: str) -> Model:
    return tuple(field for field in ITEM if field[0] not in keys)


NEXT = Form(ITEM, carries=True, variables=True)
CARRYING = Form(_without("installable_condition"), carries=True)
DROPPING = Form(_without("installable_condition", "restart_action_for_uninstall"))

_VERSION = re.compile(r"(\d{4})\.(\d{1,2})\.(\d{1,2})\.(\d{1,4})")


def form_for(version: str) -> Form:
    """The form written by the makecatalogs a worker reports, by its dated file
    version. A worker that reports none is held to the oldest form."""
    found = _VERSION.fullmatch(version)
    date = tuple(int(part) for part in found.groups()) if found else ()
    if date >= (2026, 12, 24):
        return NEXT
    return CARRYING if date >= (2026, 12, 10) else DROPPING


# Added to every entry that leaves them out.
_DEFAULTS = ("unattended_install", "unattended_uninstall", "OnDemand", "recurring")
# Top-level text fields whose blank lines makecatalogs keeps; in every other
# top-level text field it collapses three or more line breaks to two.
_SCRIPTS = frozenset(k for k, _ in ITEM if k.endswith("_script"))
# The only fields it cleans up in an entry that carries extra keys.
_CLEANED = frozenset(
    {
        "description",
        "preinstall_script",
        "postinstall_script",
        "preuninstall_script",
        "postuninstall_script",
        "installcheck_script",
        "uninstallcheck_script",
    }
)
_NULLS = frozenset({"", "~", "null", "Null", "NULL"})
_INTEGER = re.compile(r"-?(0|[1-9][0-9]*)")
_REFERENCE = re.compile(r"\$\{\{(.*?)\}\}")


# YAML as written: what is needed to copy a value with its own style.


@dataclass(frozen=True)
class Scalar:
    text: str
    style: str = ""  # plain


@dataclass(frozen=True)
class Map:
    pairs: tuple[tuple[Scalar, Node], ...]
    flow: bool = False

    def get(self, name: str) -> Node | None:
        return next((v for k, v in self.pairs if k.text == name), None)


@dataclass(frozen=True)
class Seq:
    items: tuple[Node, ...]
    flow: bool = False


type Node = Scalar | Map | Seq


def _excluded(name: str, form: Form) -> bool:
    return name == "notes" or name.startswith("_") or (form.variables and name == "variables")


def dropped_keys(source: dict[str, Any], form: Form) -> set[str]:
    """The top-level keys of a pkginfo that makecatalogs leaves out of its entry."""
    if form.carries:
        return {k for k in source if _excluded(k, form)}
    return set(source) - {k for k, _ in form.model}


def key(item: dict[str, Any]) -> tuple[str, str]:
    return str(item.get("name", "")), str(item.get("version", ""))


def same(a: Any, b: Any) -> bool:
    """Equal values of the same types, keys in the same order, all the way down,
    so True never stands in for 1 or 1.0 for 1."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        x, y = cast(dict[Any, Any], a), cast(dict[Any, Any], b)
        return list(x) == list(y) and all(same(x[k], y[k]) for k in x)
    if isinstance(a, list):
        x, y = cast(list[Any], a), cast(list[Any], b)
        return len(x) == len(y) and all(same(i, j) for i, j in zip(x, y, strict=True))
    return bool(a == b)


# Reading a pkginfo the way makecatalogs does.


def _unpredictable(path: str, value: Any) -> CatalogError:
    shown = value.text if isinstance(value, Scalar) else value
    return CatalogError(f"{path}: cannot tell how makecatalogs reads {shown!r}")


def _expect(node: Node | None, kind: Any, path: str, form: Form) -> Any:
    """A pkginfo value as the model holds it, or None when the field is left out."""
    if node is None or (isinstance(node, Scalar) and not node.style and node.text in _NULLS):
        return None
    if isinstance(kind, ListOf):
        if not isinstance(node, Seq):
            raise _unpredictable(path, node)
        items: list[Any] = []
        for i, entry in enumerate(node.items):
            # An empty string is left out as a field but kept as a list entry.
            empty = kind.kind == STR and isinstance(entry, Scalar)
            empty = empty and cast(Scalar, entry).style != "" and cast(Scalar, entry).text == ""
            item = "" if empty else _expect(entry, kind.kind, f"{path}[{i}]", form)
            if item is None:
                raise _unpredictable(f"{path}[{i}]", entry)
            items.append(item)
        return items or None
    if isinstance(kind, tuple):
        if not isinstance(node, Map):
            raise _unpredictable(path, node)
        return _project(node, cast(Model, kind), path, form)
    if not isinstance(node, Scalar):
        raise _unpredictable(path, node)
    if kind == STR:
        # YamlDotNet reads the scalar's text, and counts a string as a
        # collection, so an empty one is left out like an empty list.
        return node.text or None
    # Quoting does not matter to a number or a switch.
    if kind == BOOL and node.text.lower() in ("true", "false"):
        return node.text.lower() == "true"
    if kind == INT and _INTEGER.fullmatch(node.text):
        return int(node.text)
    raise _unpredictable(path, node)


def _project(source: Map, model: Model, path: str, form: Form) -> dict[str, Any]:
    """The model's fields in its order, then any carried keys in the source's."""
    result: dict[str, Any] = {}
    for field, kind in model:
        where = f"{path}.{field}" if path else field
        value = _expect(source.get(field), kind, where, form)
        if value is None and not path and field in _DEFAULTS:
            value = False
        if value is not None:
            result[field] = value
    if form.carries:
        known = {field for field, _ in model}
        for name, node in source.pairs:
            if name.text not in known and (path or not _excluded(name.text, form)):
                result[name.text] = node
    return result


def _expand(root: Map) -> Map:
    """Replace `${{ name }}` everywhere, as makecatalogs does when it reads a
    file with a `variables` key."""
    declared = root.get("variables")
    if declared is None:
        return root
    if not isinstance(declared, Map):
        raise CatalogError("variables must be name: value pairs")
    variables: dict[str, Scalar] = {}
    for name, value in declared.pairs:
        if not name.text or not isinstance(value, Scalar) or _REFERENCE.search(value.text):
            raise CatalogError(f"variables: {name.text!r} must be a single value of its own")
        variables[name.text] = value

    def lookup(match: re.Match[str]) -> Scalar:
        found = variables.get(match[1].strip())
        if found is None:
            raise CatalogError(f"{match[0]} is not defined under variables")
        return found

    def walk(node: Node) -> Node:
        if isinstance(node, Seq):
            return Seq(tuple(walk(n) for n in node.items), node.flow)
        if isinstance(node, Map):
            return Map(tuple((scalar(k), walk(v)) for k, v in node.pairs), node.flow)
        return scalar(node)

    def scalar(node: Scalar) -> Scalar:
        first = _REFERENCE.search(node.text)
        if first is None:
            return node
        # A value that is only a variable takes over how the variable was
        # written; mixed with other text it is always text.
        style = node.style or (lookup(first).style if first[0] == node.text else '"')
        return Scalar(_REFERENCE.sub(lambda m: lookup(m).text, node.text), style)

    return Map(tuple((scalar(k), walk(v)) for k, v in root.pairs), root.flow)


def _carried(value: Any) -> bool:
    if isinstance(value, Scalar | Map | Seq):
        return True
    if isinstance(value, dict):
        return any(_carried(v) for v in cast(dict[str, Any], value).values())
    return isinstance(value, list) and any(_carried(v) for v in cast(list[Any], value))


def _normalize(item: dict[str, Any]) -> None:
    """The line-ending clean-up makecatalogs applies to top-level text fields."""
    carried = _carried(item)
    for field, value in item.items():
        if not isinstance(value, str) or (carried and field not in _CLEANED):
            continue
        if "\r" not in value and "\n\n\n" not in value:
            continue
        text = value.replace("\r\n", "\n").replace("\r", "\n")
        while field not in _SCRIPTS and "\n\n\n" in text:
            text = text.replace("\n\n\n", "\n\n")
        item[field] = text


def expected_item(raw: bytes, form: Form) -> dict[str, Any] | None:
    """The catalog entry makecatalogs writes for a pkginfo file, or None when it
    leaves the file out."""
    root = _tree(raw, catalog=False)
    if not isinstance(root, Map):
        return None
    if form.variables:
        root = _expand(root)
    date = root.get("force_install_after_date")
    if date is not None and not (isinstance(date, Scalar) and not date.style and not date.text):
        raise CatalogError("force_install_after_date cannot be checked yet")
    item = _project(root, form.model, "", form)
    if form.variables and not str(item.get("name", "")).strip():
        return None
    item.pop("loop_fingerprint", None)
    names = [k for k, v in item.items() if isinstance(v, Scalar | Map | Seq)]
    carried = {k: item.pop(k) for k in names}
    item |= carried
    _normalize(item)
    stamp = fingerprint(item)
    for name in carried:
        del item[name]
    return item | {"loop_fingerprint": stamp} | carried


# Writing YAML the way YamlDotNet does. Its emitter and ruamel's are both ports
# of libyaml, so they choose the same scalar styles; the settings below match
# Cimian's serializer (indented sequences, no line folding, `|` for any text
# with a line break).


_STR = Tag(suffix="tag:yaml.org,2002:str")


def _scalar(value: Any) -> ScalarEvent:
    if isinstance(value, bool):
        return ScalarEvent(None, None, (True, False), "true" if value else "false")
    if isinstance(value, int):
        return ScalarEvent(None, None, (True, False), str(value))
    text = cast(str, value)
    # YamlDotNet writes an empty string as ''; ruamel would leave it bare.
    style = "'" if not text else "|" if "\n" in text else None
    return ScalarEvent(None, _STR, (True, True), text, style=style)


def _value_events(value: Any) -> Iterator[Event]:
    if isinstance(value, Scalar):
        yield ScalarEvent(None, _STR, (True, True), value.text, style=value.style or None)
    elif isinstance(value, Map):
        yield MappingStartEvent(None, None, True, flow_style=value.flow)
        for name, v in value.pairs:
            yield from _value_events(name)
            yield from _value_events(v)
        yield MappingEndEvent()
    elif isinstance(value, Seq):
        yield SequenceStartEvent(None, None, True, flow_style=value.flow)
        for v in value.items:
            yield from _value_events(v)
        yield SequenceEndEvent()
    elif isinstance(value, dict):
        # An object with every field of its model left out is written in flow
        # style, `{}` or holding only carried keys.
        entries = cast(dict[str, Any], value)
        flow = all(isinstance(v, Scalar | Map | Seq) for v in entries.values())
        yield MappingStartEvent(None, None, True, flow_style=flow)
        for k, v in entries.items():
            yield _scalar(k)
            yield from _value_events(v)
        yield MappingEndEvent()
    elif isinstance(value, list):
        yield SequenceStartEvent(None, None, True, flow_style=False)
        for v in cast(list[Any], value):
            yield from _value_events(v)
        yield SequenceEndEvent()
    else:
        yield _scalar(value)


def _emit(root: Any, *, indented: bool, newline: str) -> str:
    yaml = YAML(typ="safe", pure=True)
    yaml.Emitter = YamlDotNetEmitter
    yaml.width = 1 << 30
    yaml.allow_unicode = True
    yaml.line_break = newline  # pyright: ignore[reportAttributeAccessIssue]
    if indented:
        yaml.indent(mapping=2, sequence=4, offset=2)
    else:
        yaml.indent(mapping=2, sequence=2, offset=0)
    events: list[Event] = [StreamStartEvent(), DocumentStartEvent(explicit=False)]
    events += _value_events(root)
    events += [DocumentEndEvent(explicit=False), StreamEndEvent()]
    out = StringIO()
    yaml.emit(events, out)
    return out.getvalue()


def render(items: list[dict[str, Any]], newline: str = "\r\n") -> bytes:
    """A catalog file as makecatalogs writes it. On Windows lines end in CRLF."""
    root: dict[str, Any] = {"items": items} if items else {}
    return _emit(root, indented=True, newline=newline).encode("utf-8")


def fingerprint(item: dict[str, Any]) -> str:
    """makecatalogs' loop_fingerprint: the first 16 hex digits of the SHA-256 of
    the item without its own fingerprint. An item with carried keys is hashed as
    its catalog holds it, with CRLF as the worker runs on Windows. Any other is
    written as a pkginfo: name, display_name and version first, then the other
    keys in ordinal order, empty top-level strings left out, sequences not
    indented, LF line endings."""
    if _carried(item):
        whole = {k: v for k, v in item.items() if k != "loop_fingerprint"}
        text = _emit(whole, indented=True, newline="\r\n")
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    first = [k for k in ("name", "display_name", "version") if k in item]
    rest = sorted(k for k in item if k not in first and k != "loop_fingerprint")
    ordered = {k: item[k] for k in [*first, *rest] if item[k] != ""}
    text = _emit(ordered, indented=False, newline="\n")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# Reading YAML strictly.


def _tree(raw: bytes, *, catalog: bool = True) -> Node | None:
    """One YAML document of mappings, sequences and scalars: no anchors,
    aliases, tags or duplicate keys, and in a catalog no document markers, any of
    which a client might read differently from the studio. Flow style is left to
    the byte comparison in `canonical`."""
    try:
        text = raw.decode("utf-8" if catalog else "utf-8-sig")
    except UnicodeDecodeError as error:
        raise CatalogError(f"not UTF-8: {error.reason}") from None
    try:
        parser = cast(Any, YAML(typ="safe", pure=True))
        events = cast(list[Event], list(parser.parse(text)))
    except YAMLError as error:
        raise CatalogError(f"not YAML: {error}") from None
    # Each open collection: whether it is flow style, and its children in order.
    stack: list[tuple[type[Map] | type[Seq], bool, list[Node]]] = []
    root: Node | None = None
    documents = 0
    for event in events:
        # ruamel's events carry their fields untyped.
        fields = cast(Any, event)
        if isinstance(event, AliasEvent):
            raise CatalogError("aliases are not allowed")
        if isinstance(event, NodeEvent) and fields.anchor is not None:
            raise CatalogError("anchors are not allowed")
        if isinstance(event, ScalarEvent | CollectionStartEvent) and fields.tag is not None:
            raise CatalogError("tags are not allowed")
        if isinstance(event, DocumentStartEvent):
            documents += 1
            if documents > 1 or (catalog and fields.explicit):
                raise CatalogError("a catalog must be one implicit document")
            continue
        if isinstance(event, DocumentEndEvent) and catalog and fields.explicit:
            raise CatalogError("a catalog must be one implicit document")
        node: Node
        if isinstance(event, ScalarEvent):
            node = Scalar(str(fields.value), fields.style or "")
        elif isinstance(event, MappingStartEvent | SequenceStartEvent):
            kind = Map if isinstance(event, MappingStartEvent) else Seq
            stack.append((kind, bool(fields.flow_style), []))
            continue
        elif isinstance(event, MappingEndEvent | SequenceEndEvent):
            kind, flow, children = stack.pop()
            if kind is Seq:
                node = Seq(tuple(children), flow)
            else:
                names = children[::2]
                seen: set[str] = set()
                for name in names:
                    if not isinstance(name, Scalar):
                        raise CatalogError("keys must be plain text")
                    if name.text in seen:
                        raise CatalogError(f"duplicate key {name.text!r}")
                    seen.add(name.text)
                node = Map(tuple(zip(cast(list[Scalar], names), children[1::2], strict=True)), flow)
        else:
            continue
        if stack:
            stack[-1][2].append(node)
        else:
            root = node
    return root


def _read(node: Node, kind: Any, path: str, form: Form) -> Any:
    if isinstance(kind, ListOf):
        if not isinstance(node, Seq):
            raise CatalogError(f"{path} must be a list")
        return [_read(n, kind.kind, f"{path}[{i}]", form) for i, n in enumerate(node.items)]
    if isinstance(kind, tuple):
        if not isinstance(node, Map):
            raise CatalogError(f"{path} must be a mapping")
        model = dict(cast(Model, kind))
        unknown = sorted(name.text for name, _ in node.pairs if name.text not in model)
        if unknown and not form.carries:
            raise CatalogError(f"{path} has keys makecatalogs does not write: {unknown}")
        result: dict[str, Any] = {}
        for name, value in node.pairs:
            if name.text not in model:
                result[name.text] = value
                continue
            if name.style:
                raise CatalogError("keys must be plain text")
            result[name.text] = _read(value, model[name.text], f"{path}.{name.text}", form)
        return result
    if not isinstance(node, Scalar):
        raise CatalogError(f"{path} must be a single value")
    plain = not node.style
    if kind == BOOL:
        if not plain or node.text not in ("true", "false"):
            raise CatalogError(f"{path} must be true or false")
        return node.text == "true"
    if kind == INT:
        if not plain or not _INTEGER.fullmatch(node.text):
            raise CatalogError(f"{path} must be a whole number")
        return int(node.text)
    if kind == STR:
        if plain and node.text in _NULLS:
            raise CatalogError(f"{path} reads as null")
        return node.text
    raise CatalogError(f"{path} cannot be checked")


def entries(raw: bytes, form: Form = NEXT) -> list[dict[str, Any]]:
    """A catalog's items, each read into makecatalogs' model. The default form
    reads the catalogs of every version."""
    root = _tree(raw)
    if not isinstance(root, Map):
        raise CatalogError("A catalog must be a mapping holding items")
    if any(name.text != "items" or name.style for name, _ in root.pairs):
        raise CatalogError("A catalog holds only items")
    items = root.get("items")
    if items is None:
        return []
    if not isinstance(items, Seq):
        raise CatalogError("items must be a list")
    return [_read(i, form.model, f"items[{n}]", form) for n, i in enumerate(items.items)]


def canonical(raw: bytes, form: Form = NEXT) -> list[dict[str, Any]]:
    """A generated catalog's items, but only if the file is exactly what
    makecatalogs writes for them: the strict reading above, then the items
    written back out the way YamlDotNet writes them must give the same bytes.
    That refuses comments, other quoting, key order or indentation, and anything
    else a client might read differently. Either line ending is accepted, as long
    as every line uses it."""
    items = entries(raw, form)
    newline = "\r\n" if b"\r\n" in raw else "\n"
    if render(items, newline) != raw:
        raise CatalogError("not in the form makecatalogs writes")
    return items


def check_output(folder: Path, sources: list[bytes], version: str) -> dict[str, int]:
    """Refuse generated catalogs that are not exactly what the pkginfo say.

    The worker is trusted to run makecatalogs, not to decide what clients
    install, so every entry is compared with the item the studio builds from its
    own reading of the pkginfo, fingerprint included. Each catalog must hold
    exactly the pkginfo that list it, and no catalog may appear that no pkginfo
    names. Catalog names match without regard to case, as in makecatalogs, and
    the first spelling seen names the file. `sources` are the pkginfo files and
    `version` the makecatalogs that ran. Returns each catalog's item count."""
    try:
        return _check(folder, sources, form_for(version))
    except CatalogError as error:
        raise CatalogError(f"{error} (checked as makecatalogs {version!r})") from None


def _check(folder: Path, sources: list[bytes], form: Form) -> dict[str, int]:
    expected: dict[str, list[dict[str, Any]]] = {ALL: []}
    spelling: dict[str, str] = {ALL.lower(): ALL}
    for source in sources:
        item = expected_item(source, form)
        if item is None:
            continue
        expected[ALL].append(item)
        for listed in cast(list[str], item.get("catalogs", [])):
            if not listed.strip():
                continue
            name = spelling.setdefault(listed.lower(), listed)
            expected.setdefault(name, []).append(item)
    counts: dict[str, int] = {}
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        if path.name.startswith("."):
            continue
        if path.is_symlink() or not path.is_file() or not path.name.endswith(SUFFIX):
            raise CatalogError(f"{path.name} is not a catalog file")
        name = name_of(path.name)
        if name not in expected:
            raise CatalogError(f"{path.name} is not a catalog any pkginfo names")
        try:
            items = canonical(path.read_bytes(), form)
        except CatalogError as error:
            raise CatalogError(f"{path.name} cannot be read: {error}") from None
        remaining = list(expected[name])
        for item in items:
            match = next((i for i, want in enumerate(remaining) if same(want, item)), None)
            if match is None:
                label = " ".join(key(item)).strip() or "an item"
                raise CatalogError(f"{path.name}: {label} does not match any pkginfo")
            remaining.pop(match)
        if remaining:
            missing = ", ".join(sorted({" ".join(key(i)) for i in remaining}))
            raise CatalogError(f"{path.name} is missing {missing}")
        counts[name] = len(items)
    absent = sorted(set(expected) - set(counts))
    if absent:
        raise CatalogError(f"No catalog was generated for {', '.join(absent)}")
    return counts


def with_variables(data: dict[str, Any]) -> dict[str, Any]:
    """A pkginfo's plain values with its variables replaced, to list it by. The
    check itself replaces them in the file as written."""
    declared = data.get("variables")
    if not isinstance(declared, dict):
        return data
    variables = cast(dict[str, Any], declared)

    def replace(value: Any) -> Any:
        if isinstance(value, str):
            return _REFERENCE.sub(lambda m: str(variables.get(m[1].strip(), m[0])), value)
        if isinstance(value, list):
            return [replace(v) for v in cast(list[Any], value)]
        if isinstance(value, dict):
            return {k: replace(v) for k, v in cast(dict[str, Any], value).items()}
        return value

    return cast(dict[str, Any], replace(data))
