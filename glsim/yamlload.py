# Author: t2b +Ai+ Ai. 2026
"""YAML loading with GitLab's `!reference` tag (lib/gitlab/ci/config/yaml/*) and spec:inputs interpolation."""
import copy
import re

import yaml


class Reference:
    """`!reference [a, b]` node (lib/gitlab/ci/config/yaml/tags/reference.rb)."""

    def __init__(self, path):
        self.path = path

    def __repr__(self):
        return f"!reference {self.path!r}"

    def __deepcopy__(self, memo):
        return Reference(copy.deepcopy(self.path, memo))


class _Loader(yaml.SafeLoader):
    pass


_Loader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:timestamp"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_constructor(
    "!reference",
    lambda loader, node: Reference(loader.construct_sequence(node, deep=True))
    if isinstance(node, yaml.SequenceNode) else Reference(None),
)


class YamlError(Exception):
    pass


def _stringify_keys(obj):
    if isinstance(obj, dict):
        return {(k if isinstance(k, str) else str(k)): _stringify_keys(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_stringify_keys(v) for v in obj]
    return obj


def load_documents(text):
    """Return (header|None, content dict). Mirrors Yaml::Loader (max 2 docs; first may only hold `spec`)."""
    try:
        docs = list(yaml.load_all(text, Loader=_Loader))
    except yaml.YAMLError as e:
        raise YamlError("Invalid configuration format: %s" % (str(e).splitlines()[0] if str(e) else e))
    if not docs or all(d is None for d in docs):
        return None, {}
    if len(docs) > 2:
        raise YamlError("Maximum of 2 YAML documents are allowed")
    docs = [_stringify_keys(d) for d in docs]
    if len(docs) == 2:
        header, content = docs
        if not (isinstance(header, dict) and set(header) == {"spec"}):
            raise YamlError("Invalid configuration format")
    else:
        header, content = None, docs[0]
    if content is None:
        content = {}
    if not isinstance(content, dict):
        raise YamlError("Invalid configuration format")
    return header, content


_BLOCK = re.compile(r"\$\[\[\s*(.*?)\s*\]\]")


class InterpolationError(Exception):
    pass


def resolve_inputs(header, given, *, included=True):
    spec_inputs = ((header or {}).get("spec") or {}).get("inputs") or {}
    given = dict(given or {})
    unknown = [k for k in given if k not in spec_inputs]
    if unknown:
        raise InterpolationError("unknown input arguments: %s" % ", ".join(unknown)
                                 if not included else
                                 "Given inputs not defined in the `spec` section of the included configuration file")
    out = {}
    types = {"string": str, "number": (int, float), "boolean": bool, "array": list}
    for name, spec in spec_inputs.items():
        spec = spec or {}
        if name in given:
            val = given[name]
            t = spec.get("type", "string")
            if t in types and (not isinstance(val, types[t]) or (t == "number" and isinstance(val, bool))):
                raise InterpolationError("`%s` input: provided value is not a %s" % (name, t))
            if spec.get("options") and val not in spec["options"]:
                raise InterpolationError("`%s` input: `%s` cannot be used because it is not in the list of allowed options" % (name, val))
            if spec.get("regex") and not re.search(spec["regex"], str(val)):
                raise InterpolationError("`%s` input: `%s` does not match required RegEx pattern" % (name, val))
            out[name] = val
        elif "default" in spec:
            out[name] = spec["default"]
        else:
            raise InterpolationError("`%s` input: required value has not been provided" % name)
    return out


def _apply_fn(fn, value):
    m = re.fullmatch(r"(\w+)\((.*)\)", fn.strip())
    if m and m.group(1) == "truncate" and isinstance(value, str):
        args = [a.strip() for a in m.group(2).split(",")]
        if len(args) == 2:
            return value[int(args[0]):int(args[0]) + int(args[1])]
    if m and m.group(1) == "expand_vars" and isinstance(value, str):
        return value
    raise InterpolationError("no function matching `%s`: check that the function name, arguments, and types are correct" % fn.strip())


def _eval_block(body, inputs):
    parts = [p.strip() for p in body.split("|")]
    if not parts[0].startswith("inputs."):
        raise InterpolationError("unknown interpolation provider: `%s`" % parts[0].split(".")[0])
    key = parts[0][len("inputs."):]
    if key not in inputs:
        raise InterpolationError("unknown interpolation key: `%s`" % key)
    val = inputs[key]
    for fn in parts[1:]:
        val = _apply_fn(fn, val)
    return val


def interpolate(obj, inputs):
    if isinstance(obj, str):
        if "$[[" not in obj:
            return obj
        whole = _BLOCK.fullmatch(obj)
        if whole:
            return _eval_block(whole.group(1), inputs)
        return _BLOCK.sub(lambda m: str(_eval_block(m.group(1), inputs)), obj)
    if isinstance(obj, list):
        return [interpolate(v, inputs) for v in obj]
    if isinstance(obj, dict):
        return {(interpolate(k, inputs) if isinstance(k, str) else k): interpolate(v, inputs) for k, v in obj.items()}
    return obj
