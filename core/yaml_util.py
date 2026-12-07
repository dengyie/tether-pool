"""YAML loader/dumper helpers preferring LibYAML C extensions when available."""

import yaml

_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_SAFE_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)


def yaml_safe_load(stream):
    """Parse YAML safely using CSafeLoader when LibYAML is installed."""
    return yaml.load(stream, Loader=_SAFE_LOADER)


def yaml_safe_dump(data, stream=None, **kwargs):
    """Serialize YAML safely using CSafeDumper when LibYAML is installed."""
    return yaml.dump(data, stream=stream, Dumper=_SAFE_DUMPER, **kwargs)
