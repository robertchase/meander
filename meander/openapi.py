"""Generate an OpenAPI 3.1 document from meander servers.

The same handler signatures that drive parameter extraction in annotate.py
are the source of the spec, so no decorators or duplicate declarations are
needed. This module only reads existing route/handler state; it mutates
nothing and has no effect unless called. See design/openapi.md.
"""

from collections.abc import Callable
from importlib import metadata
import inspect

from meander import annotate
from meander import types_
from meander.server import Server

OPENAPI_VERSION = "3.1.0"

# HTTP methods whose client parameters are carried in the request body rather
# than the query string.
_BODY_METHODS = {"POST", "PUT", "PATCH"}


def generate(
    servers: Server | list[Server],
    *,
    title: str = "meander API",
    version: str | None = None,
    description: str | None = None,
) -> dict:
    """Build an OpenAPI 3.1 document from one or more servers.

    servers - a single Server or a list of them
    title - the API title for the document's info block
    version - the API version; defaults to meander's installed package
              version, or "0.0.0" if it cannot be resolved
    description - optional description for the info block

    Returns a plain dict ready to serialize with json.dumps.
    """
    if isinstance(servers, Server):
        servers = [servers]

    info: dict = {"title": title, "version": version or _package_version()}
    if description:
        info["description"] = description

    paths: dict = {}
    for server in servers:
        for route in server.router.routes:
            _add_route(paths, route)

    return {"openapi": OPENAPI_VERSION, "info": info, "paths": paths}


def serve(
    server: Server,
    *,
    spec_path: str = "/openapi.json",
    **generate_kwargs,
) -> Server:
    """Register a route on `server` that serves its OpenAPI document.

    server - the Server to add the spec route to
    spec_path - the resource path to serve the document from
    generate_kwargs - forwarded to generate (title, version, description)

    The document is generated per request, so routes added after this call
    are reflected. The spec route itself is excluded from the document.
    Opt-in: nothing is registered unless this function is called. Returns the
    server for chaining.
    """

    def openapi_spec() -> dict:
        """Return this server's OpenAPI 3.1 document."""
        return generate(server, **generate_kwargs)

    openapi_spec.openapi_exclude = True
    server.add_route(spec_path, openapi_spec, method="GET")
    return server


def _package_version() -> str:
    """Return meander's installed version, or a placeholder if unknown."""
    try:
        return metadata.version("meander")
    except metadata.PackageNotFoundError:
        return "0.0.0"


def _add_route(paths: dict, route) -> None:
    """Translate one Route into an operation and merge it into paths."""
    handler = route.handler
    if getattr(handler, "openapi_exclude", False):
        return
    params = annotate.get_params(handler)
    num_groups = route.resource.groups

    # meander zips URL capture groups onto the leading handler params (see
    # annotate.call), so the first num_groups params are the path params and
    # the rest come from the query string or request body.
    path_params = params[:num_groups]
    other_params = params[num_groups:]

    path, path_names = _template_path(route, path_params)
    method = route.method.lower()

    operation: dict = {"responses": {"200": {"description": "Successful response"}}}
    _add_docstring(operation, handler)

    parameters = [
        _path_parameter(name, param)
        for name, param in zip(path_names, path_params, strict=False)
    ]

    client_params = [
        param
        for param in other_params
        if not (param.is_request or param.is_connection_id)
    ]

    if route.method in _BODY_METHODS:
        body = _request_body(client_params)
        if body is not None:
            operation["requestBody"] = body
    else:
        parameters.extend(_query_parameter(param) for param in client_params)

    if parameters:
        operation["parameters"] = parameters

    paths.setdefault(path, {})[method] = operation


def _template_path(route, path_params) -> tuple[str, list[str]]:
    """Return (templated path, ordered path-parameter names) for a route.

    The regex capture groups are replaced with ``{name}`` placeholders. A
    named group supplies its own name; otherwise the matching handler
    parameter name is used, falling back to a positional ``argN``.
    """
    pattern = route.resource.pattern
    if pattern.endswith("$"):
        pattern = pattern[:-1]

    groups = _capturing_groups(pattern)
    outermost = _outermost(groups)

    names: list[str] = []
    # Replace right-to-left so earlier spans keep their offsets.
    chars = list(pattern)
    for index, (_start, _end, number, group_name) in enumerate(outermost):
        if group_name is not None:
            name = group_name
        elif index < len(path_params):
            name = path_params[index].name
        else:
            name = f"arg{number - 1}"
        names.append(name)

    for (start, end, _number, _group_name), name in zip(
        reversed(outermost), reversed(names), strict=False
    ):
        chars[start:end] = list(f"{{{name}}}")

    return "".join(chars), names


def _capturing_groups(pattern: str) -> list[tuple[int, int, int, str | None]]:
    """Return (start, end, number, name) for each capturing group in pattern.

    start/end span the parentheses (end exclusive); number is the 1-based
    regex group number; name is the group's name or None. Non-capturing
    constructs ``(?:...)`` and lookarounds are tracked for nesting but not
    reported.
    """
    results: list[tuple[int, int, int, str | None]] = []
    stack: list[tuple[int, int | None, str | None]] = []
    number = 0
    in_class = False
    i = 0
    n = len(pattern)

    while i < n:
        char = pattern[i]
        if char == "\\":
            i += 2
            continue
        if in_class:
            if char == "]":
                in_class = False
            i += 1
            continue
        if char == "[":
            in_class = True
            i += 1
            continue
        if char == "(":
            if pattern.startswith("(?P<", i):
                close = pattern.index(">", i)
                name = pattern[i + 4 : close]
                number += 1
                stack.append((i, number, name))
            elif pattern.startswith("(?", i):
                stack.append((i, None, None))  # non-capturing / lookaround
            else:
                number += 1
                stack.append((i, number, None))
            i += 1
            continue
        if char == ")":
            start, grp_number, grp_name = stack.pop()
            if grp_number is not None:
                results.append((start, i + 1, grp_number, grp_name))
            i += 1
            continue
        i += 1

    results.sort()
    return results


def _outermost(
    groups: list[tuple[int, int, int, str | None]],
) -> list[tuple[int, int, int, str | None]]:
    """Keep only groups not nested inside another captured group."""
    outermost = []
    for group in groups:
        start, end, _number, _name = group
        if not any(
            other_start < start and end <= other_end
            for other_start, other_end, _, _ in groups
            if (other_start, other_end) != (start, end)
        ):
            outermost.append(group)
    return outermost


def _schema_for(param) -> dict:
    """Return the JSON Schema fragment for a handler parameter's type."""
    if param.type is types_.integer:
        return {"type": "integer"}
    if param.type is types_.boolean:
        return {"type": "boolean"}
    return {"type": "string"}


def _path_parameter(name: str, param) -> dict:
    """Build an OpenAPI path parameter object."""
    return {
        "name": name,
        "in": "path",
        "required": True,
        "schema": _schema_for(param) if param is not None else {"type": "string"},
    }


def _query_parameter(param) -> dict:
    """Build an OpenAPI query parameter object."""
    return {
        "name": param.name,
        "in": "query",
        "required": param.is_required,
        "schema": _schema_for(param),
    }


def _request_body(params) -> dict | None:
    """Build an OpenAPI requestBody for body-carrying methods, or None."""
    properties = {}
    required = []
    additional = False
    for param in params:
        if param.is_extra_kwarg:
            additional = True
            continue
        properties[param.name] = _schema_for(param)
        if param.is_required:
            required.append(param.name)

    if not properties and not additional:
        return None

    schema: dict = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    if additional:
        schema["additionalProperties"] = True

    return {
        "required": bool(required),
        "content": {"application/json": {"schema": schema}},
    }


def _add_docstring(operation: dict, handler: Callable) -> None:
    """Populate operation summary/description from the handler docstring."""
    doc = inspect.getdoc(handler)
    if not doc:
        return
    summary, _, rest = doc.partition("\n\n")
    operation["summary"] = summary.strip().splitlines()[0]
    if rest.strip():
        operation["description"] = rest.strip()
