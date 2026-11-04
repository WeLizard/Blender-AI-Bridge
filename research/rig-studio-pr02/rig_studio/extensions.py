"""Explicit first-party extension hooks for UI sections and JSON commands.

Profiles and imported JSON never load code. Only installed Python modules may
register handlers, and the Blender adapter remains the sole command gateway.
"""
from dataclasses import dataclass
import importlib
import importlib.util
import re

from . import core

_NAME = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$")
_FIELD = re.compile(r"^[a-z][a-z0-9_]*$")
_REQUIRED_FIELDS = frozenset(("command", "character_id", "expected_revision"))
_BASE_FIELDS = _REQUIRED_FIELDS | {"expected_scene_token"}
_ACCESS = frozenset(("read", "candidate", "profile_write"))
_COMMANDS = {}
_PANELS = {}
_BUILTIN_MODULES = ("suggest.skintokens",)


@dataclass(frozen=True)
class CommandSpec:
    name: str
    handler: object
    required: frozenset
    optional: frozenset
    access: str


@dataclass(frozen=True)
class PanelSpec:
    section_id: str
    draw_fn: object
    order: int


def register_command(name, handler, schema, access):
    """Register a trusted Python handler.

    schema is {"required": (...), "optional": (...)} for payload fields.
    Every call additionally requires the common profile and scene guards.
    The handler receives (context, profile_copy, command_copy, model_copy).
    Read/candidate handlers return a JSON result; profile_write returns a patch.
    """
    if not isinstance(name, str) or "." not in name or not _NAME.fullmatch(name):
        raise ValueError("Extension command needs a dotted lowercase name")
    if name in core.COMMANDS or name in _COMMANDS:
        raise ValueError("Command already registered")
    if not callable(handler):
        raise TypeError("Command handler must be callable")
    if not isinstance(schema, dict) or set(schema) != {"required", "optional"}:
        raise ValueError("Command schema needs required and optional fields")
    rows = []
    for key in ("required", "optional"):
        fields = schema[key]
        if not isinstance(fields, (tuple, list, set, frozenset)):
            raise TypeError("Schema fields must be a sequence")
        if any(not isinstance(field, str) or not _FIELD.fullmatch(field) for field in fields):
            raise ValueError("Invalid command field")
        if len(fields) != len(set(fields)):
            raise ValueError("Duplicate command field")
        rows.append(frozenset(fields))
    required, optional = rows
    if required & optional or (required | optional) & _BASE_FIELDS:
        raise ValueError("Schema fields overlap")
    if access not in _ACCESS:
        raise ValueError("Unknown command access")
    _COMMANDS[name] = CommandSpec(name, handler, required, optional, access)


def command(name):
    return _COMMANDS.get(name)


def command_names():
    return tuple(sorted(_COMMANDS))


def validate_fields(spec, payload):
    keys = set(payload)
    if not (_REQUIRED_FIELDS | spec.required).issubset(keys) or keys - (
            _BASE_FIELDS | spec.required | spec.optional):
        core.fail("schema", "Incorrect extension command fields")


def register_panel_section(section_id, draw_fn, order=100):
    if not isinstance(section_id, str) or not _NAME.fullmatch(section_id):
        raise ValueError("Invalid panel section ID")
    if section_id in _PANELS:
        raise ValueError("Panel section already registered")
    if not callable(draw_fn):
        raise TypeError("Panel draw function must be callable")
    if type(order) is not int or not -1000 <= order <= 1000:
        raise ValueError("Panel order must be an integer between -1000 and 1000")
    _PANELS[section_id] = PanelSpec(section_id, draw_fn, order)


def panel_sections():
    return tuple(sorted(_PANELS.values(), key=lambda section: (section.order, section.section_id)))


def clear():
    _COMMANDS.clear()
    _PANELS.clear()


def load_builtins():
    """Load only known installed packages; never discover code from a profile."""
    for relative_name in _BUILTIN_MODULES:
        name = importlib.util.resolve_name("." + relative_name, __package__)
        try:
            spec = importlib.util.find_spec(name)
        except ModuleNotFoundError as exc:
            if exc.name == name or name.startswith(exc.name + "."):
                continue
            raise
        if spec is None:
            continue
        hook = getattr(importlib.import_module(name), "register_extension", None)
        if hook is not None:
            if not callable(hook):
                raise TypeError(name + ".register_extension must be callable")
            hook()
