# Design: OpenAPI / JSON Schema Generation

Status: proposed
Feature: UPDATES.md #1

## Summary

Generate an OpenAPI 3.1 document from meander's already-existing route and
handler introspection, so users get machine-readable API docs for free. The
same signature annotations that drive parameter extraction in `annotate.py`
become the source of the spec — no decorators, no duplicate declarations,
consistent with meander's "wire functions, don't annotate endpoints"
philosophy.

## Goals

- Produce a valid OpenAPI 3.1 document (as a `dict`, serializable to JSON)
  from one or more `Server` instances.
- Derive paths, methods, parameters, required flags, and operation
  summaries entirely from existing route/handler data.
- Be purely additive and opt-in: no existing meander app changes behavior,
  and nothing runs unless the user asks for it.
- Stay testable with micro-tests (feed in a `Server`, assert on the returned
  dict — no network, no real server).

## Non-goals (this iteration)

- Response body schemas. Return types are not annotated/validated today;
  that is UPDATES.md #5. Operations emit an untyped `200` until #5 lands.
  #1 and #5 are complementary and should eventually meet.
- `$ref` component reuse for custom types. First cut inlines schemas.
- Auth/security schemes. Added once meander has an auth story.
- A bundled Swagger UI asset. We serve the spec; pointing a UI at it is a
  follow-up (see "Serving", phase 3).

## Background: what we can already read

No new introspection is needed. The generator only reads existing state.

- `Server.router.routes` — the list of `Route` objects (`server.py`,
  `router.py`). The generator takes `Server` instances as input; there is no
  hidden global to reach into, which keeps it testable.
- Each `Route` exposes:
  - `resource` — a compiled regex; `route.resource.pattern` gives the source
    string (with a trailing `$` appended at construction, and any `base_url`
    prefix already baked in).
  - `method` — the HTTP method string.
  - `handler` — the resolved callable (already run through `lookup_by_path`).
- `annotate.get_params(handler)` — returns, per parameter, a `Param` with:
  `type`, `name`, `no_annotation`, `is_request`, `is_connection_id`,
  `is_required`, `is_extra_kwarg`. This is exactly the raw material for
  OpenAPI parameters. It is already `@functools.cache`d and called on every
  request, so calling it here is free and side-effect-free.

## Public API

Match meander's flat-module, factory-style conventions (cf. `cors.py`).
New module: `meander/openapi.py`.

```python
def generate(
    servers: Server | list[Server],
    *,
    title: str = "meander API",
    version: str | None = None,   # defaults to installed package version
    description: str | None = None,
) -> dict:
    """Build an OpenAPI 3.1 document from one or more servers."""
```

- `version` defaults to `importlib.metadata.version("meander")` of the app,
  or falls back to `"0.0.0"` if unresolved. (Decision 4.)
- Returns a plain `dict`; the caller serializes with `json.dumps`. Keeps the
  function pure and trivially testable.

## Translation rules

### Paths (the main decision — see Decision 1)

`route.resource.pattern` is a raw regex such as `^/users/(\d+)$` (after
stripping the trailing `$` we added). OpenAPI wants a templated path like
`/users/{id}`. Capture groups in meander are **positional and unnamed** —
`call()` maps them to the first N handler params by order via
`zip(request.args, params)` (`annotate.py`), and routing uses
`match.groups()` (`router.py`), which returns groups in order whether or not
they are named.

Proposed rule:

1. If the pattern uses **named groups** `(?P<id>\d+)`, emit `/users/{id}`
   and type each path param from the matching handler parameter.
2. Otherwise, synthesize names from the handler's **first N parameter
   names** (N = number of capture groups), emitting `{name}` for each.
3. If a group cannot be named either way, fall back to a positional name
   (`{arg0}`) and flag it in generation output.

Both paths are backward compatible at runtime: named groups still land in
`.groups()` in order, so existing routes keep working untouched and named
groups become an *optional* opt-in for nicer specs.

### Parameter location: query vs. body (see Decision 2)

meander merges positional args and `request.content` into one dict and does
not distinguish query string from body (`annotate.py`). OpenAPI does.
Proposed convention:

- `GET` / `DELETE` → non-path params emit as `in: query`.
- `POST` / `PUT` / `PATCH` → non-path params emit as a `requestBody` JSON
  object schema.
- Path params (from capture groups) are always `in: path`, `required: true`.

### Type mapping

From `get_type()` in `annotate.py`, the full type universe is small:

| annotation                    | schema                    |
| ----------------------------- | ------------------------- |
| `int`                         | `{"type": "integer"}`     |
| `bool`                        | `{"type": "boolean"}`     |
| `str` / unannotated / passthrough | `{"type": "string"}`  |
| other callable converter      | `{"type": "string"}` (fallback) |

Future: let a converter advertise its own schema via a convention (e.g. an
`__openapi__` attribute) so custom types map to something better than
`string`. Out of scope for the first cut.

### Injected / skipped params

Excluded from the spec entirely (they are not client inputs):

- `is_request` (the `Request`/`ServerDocument` injection)
- `is_connection_id` (the `ConnectionId` injection)
- params defaulted to `Ignore` (already dropped by `get_params`)

`is_extra_kwarg` (a `**kwargs` param) maps to `additionalProperties: true`
on the request body object.

`is_required` drives the `required` array directly.

### Descriptions

`inspect.getdoc(handler)` supplies the operation `summary` (first line) and
`description` (remainder). This dovetails with the repo rule that handlers
carry docstrings.

### Responses

Until #5: emit a single `"200": {"description": "Successful response"}` with
no schema. Document this as a known limitation in the generated `info`.

## Serving (opt-in, phase 2+)

A helper that registers routes on a server the user explicitly calls:

```python
def serve(
    server: Server,
    *,
    spec_path: str = "/openapi.json",
    docs_path: str | None = "/docs",
    **generate_kwargs,
) -> Server:
    """Register spec (and optionally a docs UI) routes on `server`."""
```

- Adds a `GET spec_path` route returning the generated dict as JSON.
- `docs_path` (phase 3) serves a minimal HTML page pointing a CDN-hosted
  Swagger UI / Redoc at `spec_path`; `None` disables it.
- **Never auto-registered.** The user opts in by calling `serve`, so there is
  no risk of colliding with an existing `/docs` or `/openapi.json` route and
  no surprise exposure of the API surface.

## Backward compatibility

This feature breaks no existing meander app, by construction:

- The generator only reads existing state; it mutates nothing and is never
  invoked unless called.
- No existing signature, import, or route-declaration syntax changes.
- Named regex groups are optional, not required (runtime already tolerates
  them via `match.groups()`).
- Serving is opt-in via an explicit `serve(server)` call.

Robustness note (quality, not a runtime break): `generate` must tolerate
every handler shape or it throws *at generation time*. In particular,
string-constant "handlers" from `.routes` config compile to a zero-param
closure via `simple_string` (`router.py`) — `get_params` returns `[]`;
emit a minimal operation or skip and flag. Handlers with `*args`/`**kwargs`
or exotic annotations degrade to `string` schemas rather than erroring.

## Testing

Micro-tests only (mock nothing external — there is nothing external):

- `generate` with a server built via `add_route`, asserting path templating
  for named groups, synthesized names for bare groups, and positional
  fallback.
- Type mapping for `int` / `bool` / `str` / unannotated / custom callable.
- Injected params (`Request`, `ConnectionId`, `Ignore`) excluded.
- `required` array correctness from defaults.
- Query vs. requestBody placement by method.
- Docstring → summary/description.
- Edge: zero-param closure handler (`simple_string`) does not crash.
- `serve` registers the expected routes and the spec round-trips through
  JSON.

## Decisions

1. **Path naming** — RESOLVED: support both. Prefer named groups, fall back
   to handler signature names for bare groups, then positional `{argN}`.
2. **Query vs. body convention** — method-based default (above). Per-route
   override deferred until a need appears.
3. **Module layout** — flat (`meander/openapi.py`) to match the existing
   codebase, not the global `cli/`+`logic/` layout meander does not use.
4. **CLI surface** — RESOLVED: ship the library function `generate` first
   (phase 1). No CLI yet; it would need a `click` dependency and a `cli/`
   package that does not exist, and requires separate approval.
5. **Spec version target** — OpenAPI 3.1 (JSON Schema aligned).

## Phasing

1. `generate(servers) -> dict` + micro-tests. Library-only, zero runtime
   impact.
2. `serve(server, spec_path=...)` opt-in route for `/openapi.json`.
3. `docs_path` Swagger UI / Redoc page.
4. (With #5) real response schemas and `$ref` component reuse.
