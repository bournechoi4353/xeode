"""What the tools of an MCP server take and answer, as short text. As JSON Schema, a few dozen tools cost more tokens than all of xeode's own prompt."""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from contextlib import suppress

from .output import MAX_LINE, estimate

PLAIN = ("string", "integer", "number", "boolean", "null")
WAYS = ("anyOf", "oneOf", "allOf")  # how a schema is put together from others
CHOICES = 40  # values shown of a list to choose from
LONG = 400  # characters of a signature, above which a list of tools only says that there is one
BRIEF = 120  # characters of a description in a list
NO_LIMIT = 2**53 - 1  # the largest whole number of JavaScript, which many schemas name as the limit
WIDTH = 200  # characters in a line of JSON


# -- what a tool takes ----------------------------------------------------

def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _either(kinds: Iterable[str]) -> str:
    return " | ".join(dict.fromkeys(kinds))


def _grouped(kind: str) -> str:
    """A type as a part of a larger one: in parentheses if it is a choice itself."""
    bare, before = re.sub(r'"(?:[^"\\]|\\.)*"', "", kind), ""
    while bare != before:
        bare, before = re.sub(r"\{[^{}]*\}|\([^()]*\)", "", bare), bare
    return f"({kind})" if re.search(r" [|&] ", bare) else kind


class Shape:
    """The JSON Schema of what a tool takes, written as types the way TypeScript does. Its parts may refer to each other, also in circles."""

    def __init__(self, tool: dict):
        schema = tool.get("inputSchema")
        self.top: dict = schema if isinstance(schema, dict) else {}
        self._steps = 3_000  # parts still to be looked at: written out, a schema can grow without an end

    @property
    def empty(self) -> bool:
        """Whether the tool takes nothing at all."""
        return not any(self.top.get(key) for key in ("properties", *WAYS, "$ref")) and self.top.get("additionalProperties") in (None, False)

    def __str__(self) -> str:
        if self.empty:
            return ""
        try:
            parts = [] if self._ways(self.top) else self._parts(self.top)
            return ", ".join(parts) or self.kind(self.top)
        except RecursionError:
            return "..."

    def _found(self, ref: str):
        """What a reference such as #/$defs/Point stands for."""
        at = self.top
        for step in ref.removeprefix("#").strip("/").split("/") if ref.startswith("#") else ["?"]:
            at = at.get(step.replace("~1", "/").replace("~0", "~")) if isinstance(at, dict) and step else at
        return at

    def kind(self, schema, inside: tuple[str, ...] = ()) -> str:
        """A part as a type. inside: the references that led here."""
        self._steps -= 1
        if not isinstance(schema, dict) or self._steps < 0:
            return "any"
        if isinstance(ref := schema.get("$ref"), str):
            return ref.rsplit("/", 1)[-1] or "object" if ref in inside else self.kind(self._found(ref), (*inside, ref))
        if "const" in schema:
            return _json(schema["const"])
        if isinstance(some := schema.get("enum"), list) and some:
            return _either([*map(_json, some[:CHOICES]), *(["..."] if len(some) > CHOICES else [])])
        own, ways = self._own(schema, inside), self._ways(schema, inside)
        if ways and own not in ("any", "object"):
            ways = [own, *ways]
        return (" & ".join(map(_grouped, ways)) if len(ways) > 1 else ways[0]) if ways else own

    def _own(self, schema: dict, inside: tuple[str, ...]) -> str:
        """The type that a schema names itself."""
        what = schema.get("type")
        if isinstance(what, list):
            return _either(self._own(schema | {"type": one}, inside) for one in what) or "any"
        if what == "array" or what is None and "items" in schema:
            return f"{_grouped(self.kind(schema.get('items'), inside))}[]"
        if what == "object" or what is None and "properties" in schema:
            parts = self._parts(schema, inside)
            return "{" + ", ".join(parts) + "}" if parts else "object"
        return what if what in PLAIN else "any"

    def _ways(self, schema: dict, inside: tuple[str, ...] = ()) -> list[str]:
        """What it is put together from. Often these are only conditions, such as which fields are needed together, and no types."""
        found = []
        for way in WAYS:
            kinds = [self.kind(one, inside) for one in _list(schema, way)]
            found += kinds if way == "allOf" else [_either(kinds)]
        return [kind for kind in dict.fromkeys(found) if kind not in ("", "any")]

    def _parts(self, schema: dict, inside: tuple[str, ...] = ()) -> list[str]:
        """What an object holds: names with their types."""
        needed, more = _list(schema, "required"), schema.get("additionalProperties")
        parts = [self._field(name, one, name in needed, inside) for name, one in _fields(schema)]
        return [*parts, f"[key]: {self.kind(more, inside)}"] if isinstance(more, dict) and more else parts

    def _field(self, name: str, schema: dict, needed: bool, inside: tuple[str, ...]) -> str:
        what, default = self.kind(schema, inside), schema.get("default")
        if not needed and default is None:
            what = re.sub(r" \| null\Z", "", what)  # it can be left out anyway
        given = f" = {_json(default)}" if default is not None and len(_json(default)) <= 40 else ""
        return f"{name if re.fullmatch(r'[\w$-]+', name) else _json(name)}{'' if needed else '?'}: {what}{given}"

    def notes(self) -> list[str]:
        """What is said about each argument, also about those in objects and lists."""
        try:
            return [*dict.fromkeys(self._notes(self.top))]
        except RecursionError:
            return []

    def _notes(self, schema, path: str = "", inside: tuple[str, ...] = ()) -> Iterator[str]:
        while isinstance(schema, dict) and isinstance(ref := schema.get("$ref"), str):
            if ref in inside:
                return
            schema, inside = self._found(ref), (*inside, ref)
        self._steps -= 1
        if not isinstance(schema, dict) or self._steps < 0:
            return
        for name, one in _fields(schema):
            said, limits = one.get("description"), _limits(one)
            said = " ".join(said.split()) if isinstance(said, str) else ""
            if text := (said if limits and limits in said else f"{said} ({limits})" if limits else said).strip():
                yield f"  {path}{name}: {text}"
            yield from self._notes(one, f"{path}{name}.", inside)
        for part in (schema.get("items"), *(part for way in WAYS for part in _list(schema, way))):
            yield from self._notes(part, path, inside)


def _list(schema: dict, key: str) -> list:
    return found if isinstance(found := schema.get(key), list) else []


def _fields(schema: dict) -> Iterator[tuple[str, dict]]:
    """The fields of an object, each with its schema."""
    fields = schema.get("properties")
    for name, one in fields.items() if isinstance(fields, dict) else ():
        yield str(name), one if isinstance(one, dict) else {}


def signature(tool: dict) -> str:
    return f"{tool['name']}({Shape(tool)})"


def _limits(schema: dict) -> str:
    """What a value has to be, as far as its type doesn't say it."""
    low, high = (next((schema[key] for key in keys if isinstance(schema.get(key), (int, float)) and abs(schema[key]) < NO_LIMIT), None)
                 for keys in (("minimum", "exclusiveMinimum", "minLength", "minItems"), ("maximum", "exclusiveMaximum", "maxLength", "maxItems")))
    size = "length " if {"minLength", "maxLength", "minItems", "maxItems"} & schema.keys() else ""
    said = [f"{size}{low}-{high}" if None not in (low, high) else f"{size}at least {low}" if high is None else f"{size}at most {high}"] if (low, high) != (None, None) else []
    said += [str(schema[key]) for key in ("format", "pattern") if isinstance(schema.get(key), str)]
    return ", ".join(said)


def about(tool: dict) -> str:
    """The description, or the title if there is none."""
    said = tool.get("description") or tool.get("title") or (tool.get("annotations") or {}).get("title") or ""
    return "\n".join(line.rstrip() for line in str(said).strip().splitlines() if line.strip())


def brief(text: str) -> str:
    """The first sentence, or as much of it as belongs in a list."""
    text = " ".join(text.split())
    first = re.match(r".*?[.!?](?=\s|\Z)", text)
    text = first[0].rstrip(".") if first else text
    return text if len(text) <= BRIEF else text[:BRIEF].rsplit(" ", 1)[0] + "..."


def described(tool: dict) -> str:
    """Everything that a call needs."""
    said = about(tool)
    return "\n".join([signature(tool) + (f": {said}" if said else ""), *Shape(tool).notes()])


def _line(tool: dict) -> str:
    text, said = signature(tool), brief(about(tool))
    return (text if len(text) <= LONG else f"{tool['name']}(...)") + (f": {said}" if said else "")


def _short(tool: dict) -> str:
    said = brief(about(tool))
    return tool["name"] + (f": {said}" if said else "")


# -- lists of tools -------------------------------------------------------

def listed(tools: list[dict], budget: int, full: int) -> str:
    """The tools with as much about each as fits in the budget. full: up to how many tokens they may have everything about them."""
    whole = "\n".join(map(described, tools))
    if estimate(whole) <= full:
        return whole
    for text, hint in (("\n".join(map(_line, tools)), "Name one without arguments to read all about it"),
                       ("\n".join(map(_short, tools)), "Name one without arguments to see what it takes, or give a pattern such as *issue* to list only those"),
                       (", ".join(tool["name"] for tool in tools), "Name one without arguments to see what it does and takes, or give a pattern such as *issue*")):
        if estimate(text) <= budget:
            return f"{text}\n[{hint}]"
    shown = text[:budget * 3].rsplit(", ", 1)[0]
    return f"{shown}\n[{len(tools) - shown.count(', ') - 1} of {len(tools)} tools left out. Give a pattern such as *issue* to list only those]"


# -- answers --------------------------------------------------------------

def folded(value, width: int = WIDTH) -> str:
    """JSON without the spaces that only make it look nice, in lines that aren't too long."""
    flat = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if len(flat) <= width or not value or not isinstance(value, (dict, list)):
        return flat
    named = isinstance(value, dict)
    rows: list[str] = []
    for text in (f"{_json(key)}:{folded(one, width)}" for key, one in value.items()) if named else (folded(one, width) for one in value):
        if rows and "\n" not in text and len(rows[-1]) - rows[-1].rfind("\n") + len(text) < width:
            rows[-1] += f",{text}"
        else:
            rows.append(text)
    return "{["[not named] + ",\n".join(rows) + "}]"[not named]


def tidy(text: str) -> str:
    """Text from a server, with JSON in it made shorter."""
    if text.lstrip()[:1] in ("{", "["):
        with suppress(ValueError, RecursionError):
            return folded(json.loads(text))
    return text


def wrapped(text: str, width: int = MAX_LINE) -> str:
    """Text in which no line is so long that reading would cut it off. In answers from the web, a paragraph is one line."""
    out = []
    for line in text.split("\n"):
        while len(line) > width:
            cut = line.rfind(" ", width // 2, width) + 1 or width
            out.append(line[:cut].rstrip())
            line = line[cut:]
        out.append(line)
    return "\n".join(out)
