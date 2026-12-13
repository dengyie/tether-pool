"""YAML loader/dumper helpers preferring LibYAML C extensions when available."""

import re
import yaml

_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_SAFE_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)

_YAML11_AMBIGUOUS_RE = re.compile(
    r"^(?:"
    r"|"  # empty string
    r"~|null|true|false|yes|no|on|off|y|n|"  # YAML 1.1 bool / null literals
    r"[+-]?\.(?:inf|nan)|"  # IEEE floats
    r"[+-]?(?:\d[\d_]*|0[xXoObB][\da-fA-F_]+)|"  # int / leading-zero / hex / oct / bin
    r"[+-]?(?:\d[\d_]*\.[\d_]*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|\d+(?:[eE][+-]?\d+))|"  # float
    r"[+-]?\d+(?::[0-5]?\d)+(?:\.\d+)?|"  # YAML 1.1 sexagesimal
    r"\d{4}-\d{1,2}-\d{1,2}(?:[tT\s].*)?"  # YAML timestamp
    r")$",
    re.IGNORECASE,
)
_ALWAYS_QUOTE_KEYS = frozenset({"password", "username", "short-id", "uuid"})


class _Quoted(str):
    """String marker dumped as a double-quoted YAML scalar to survive YAML 1.1 typing."""


def _represent_quoted(dumper, data):
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(data), style='"')


for _dumper in {yaml.SafeDumper, _SAFE_DUMPER}:
    _dumper.add_representer(_Quoted, _represent_quoted)


def _needs_yaml_quoting(value: str, key: str = "") -> bool:
    if key in _ALWAYS_QUOTE_KEYS:
        return True
    return bool(_YAML11_AMBIGUOUS_RE.match(value))


def quote_numeric_like_strings(obj, *, _key: str = ""):
    """Recursively wrap YAML-1.1-ambiguous / credential strings in double-quoted scalars."""
    if isinstance(obj, dict):
        return {
            k: quote_numeric_like_strings(v, _key=str(k))
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return [quote_numeric_like_strings(item, _key=_key) for item in obj]
    if isinstance(obj, str) and not isinstance(obj, _Quoted):
        if _needs_yaml_quoting(obj, _key):
            return _Quoted(obj)
    return obj


def yaml_safe_load(stream):
    """Parse YAML safely using CSafeLoader when LibYAML is installed."""
    return yaml.load(stream, Loader=_SAFE_LOADER)


def yaml_safe_dump(data, stream=None, **kwargs):
    """Serialize YAML safely using CSafeDumper when LibYAML is installed."""
    return yaml.dump(data, stream=stream, Dumper=_SAFE_DUMPER, **kwargs)
