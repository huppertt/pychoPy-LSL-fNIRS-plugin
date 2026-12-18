"""Helpers shared by the Builder loop and component."""
from __future__ import annotations

import ast
import json

IMPORT_KW = dict(importName="runtime", importFrom="psychopy_lsl_events", importAs="lslEvents")


def parseDictParam(val) -> dict:
    """Read the value of an ``inputType="dict"`` Param (dict, or its JSON/Python repr)."""
    if isinstance(val, dict):
        return val
    text = str(val or "").strip()
    if not text:
        return {}
    for parse in (json.loads, ast.literal_eval):
        try:
            out = parse(text)
        except (ValueError, SyntaxError):
            continue
        if isinstance(out, dict):
            return out
    raise ValueError(f"Could not interpret metadata as a dict: {text!r}")


def dictParamToCode(val, extra: str = "") -> str:
    """Turn {key: expression} into Python source for a dict literal.

    Values are Python expressions (like other code fields in Builder), e.g. ``congruent``
    (a conditions column), ``'left'`` (a literal string) or ``key_resp.rt``. A leading ``$``
    is accepted and ignored. ``extra`` is a dict expression unpacked first (``**extra``).
    """
    entries = [f"**{extra}"] if extra else []
    for key, expr in parseDictParam(val).items():
        expr = str(expr).strip()
        if expr.startswith("$"):
            expr = expr[1:].strip()
        entries.append(f"{str(key)!r}: {expr or 'None'}")
    return "{" + ", ".join(entries) + "}"
