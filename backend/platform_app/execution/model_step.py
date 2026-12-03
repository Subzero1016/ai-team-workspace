"""Translate platform capabilities to model proposals for the native executor."""

import re
from hashlib import sha256


def tool_definitions(vocabulary):
    wire = {}

    for alias, spec in vocabulary.items():
        handle = (
            alias
            if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", alias) and alias not in wire
            else "fn_" + sha256(alias.encode()).hexdigest()[:20]
        )
        wire[handle] = {
            "id": alias,
            "definition": {
                "type": "function",
                "function": {
                    "name": handle,
                    "description": spec["name"] + " " + spec["description"],
                    "parameters": spec["schema"],
                },
            },
        }
    return wire
