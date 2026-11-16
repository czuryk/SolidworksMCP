"""Tool schemas for MCP clients with a strict function-schema subset.

Some model APIs accept only an OpenAPI-like part of JSON Schema for tool parameters: no
additionalProperties, no exclusive bounds, no uniqueItems, string-only enums, and no object
without declared properties. The server always validates and repairs arguments against the
full schema (server._mcp_call_tool), so the portable copy only has to tell the model what to
send: an object whose keys are free becomes a JSON text parameter, which the server decodes
back into the object before validation.
"""

from __future__ import annotations

import copy
import os

# Keywords kept in a portable schema; everything else is dropped (bounds become inclusive).
PORTABLE_KEYS = frozenset({'type', 'description', 'enum', 'items', 'properties', 'required', 'minimum', 'maximum',
                           'minItems', 'maxItems', 'minLength', 'maxLength', 'pattern', 'default', 'format',
                           'title'})
# Clients served the portable profile by default, by a part of clientInfo.name (lower case).
DEFAULT_PORTABLE_CLIENTS = ('gemini',)
JSON_TEXT_NOTE = 'JSON object as text'


def portable_clients():
    names = os.environ.get('SOLIDWORKS_MCP_PORTABLE_CLIENTS')
    if names is None:
        return DEFAULT_PORTABLE_CLIENTS
    return tuple(name.strip().lower() for name in names.split(',') if name.strip())


def schema_profile(client_name):
    """'full' or 'portable' for this client: SOLIDWORKS_MCP_SCHEMA_PROFILE=full|portable|auto (default auto)."""
    choice = (os.environ.get('SOLIDWORKS_MCP_SCHEMA_PROFILE') or 'auto').strip().lower()
    if choice in {'full', 'portable'}:
        return choice
    name = (client_name or '').lower()
    return 'portable' if name and any(part in name for part in portable_clients()) else 'full'


def _free_object(node):
    return node.get('type') == 'object' and not node.get('properties')


def portable_schema(node, top=True):
    """A copy of a JSON schema in the portable subset (see the module docstring)."""
    if not isinstance(node, dict):
        return node
    if not top and _free_object(node):
        text = str(node.get('description') or '').strip()
        return {'type': 'string', 'description': f'{text} ({JSON_TEXT_NOTE})' if text else JSON_TEXT_NOTE}
    result = {}
    for key, value in node.items():
        if key == 'exclusiveMinimum' and isinstance(value, (int, float)) and not isinstance(value, bool):
            result.setdefault('minimum', value)
            continue
        if key == 'exclusiveMaximum' and isinstance(value, (int, float)) and not isinstance(value, bool):
            result.setdefault('maximum', value)
            continue
        if key not in PORTABLE_KEYS:
            continue
        if key == 'properties':
            result[key] = {name: portable_schema(sub, False) for name, sub in value.items()}
        elif key == 'items':
            result[key] = portable_schema(value, False) if isinstance(value, dict) else {'type': 'string'}
        elif key == 'enum' and not all(isinstance(item, str) for item in value):
            continue
        elif key == 'type' and isinstance(value, list):
            kinds = [kind for kind in value if kind != 'null']
            result[key] = kinds[0] if kinds else 'string'
        else:
            result[key] = copy.deepcopy(value)
    if result.get('type') == 'array' and 'items' not in result:
        result['items'] = {'type': 'string'}
    if not top and 'type' not in result:
        # A value of free type (a colour as [r, g, b] or "#rrggbb"): text, decoded by the server.
        text = str(result.get('description') or '').strip()
        result['type'] = 'string'
        result['description'] = f'{text} (a list as JSON text)' if text else 'Value or JSON text'
    if top:
        result['type'] = 'object'
        result.setdefault('properties', {})
        result['required'] = [name for name in result.get('required') or [] if name in result['properties']]
    return result


def portable_tool(tool):
    """A copy of an MCP Tool with a portable input schema."""
    return tool.model_copy(update={'inputSchema': portable_schema(tool.inputSchema)}, deep=True)
