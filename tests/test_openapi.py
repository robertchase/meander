"""unit tests for openapi spec generation"""

from meander import openapi
from meander import Request
from meander.server import Server


def make_server() -> Server:
    """Return a server with an empty router for a test to populate."""
    return Server(port=0)


# --- handlers used as route targets ---------------------------------------


def get_user(user_id: int):
    """Fetch a single user.

    Returns the user identified by the path id.
    """
    return {"id": user_id}


def get_item(item_id: int):
    """Fetch an item."""
    return {"item_id": item_id}


def search(q: str, limit: int = 10):
    """Search the catalog."""
    return []


def create_user(name: str, admin: bool = False):
    """Create a user."""
    return {"name": name}


def with_injected(q: str, request: Request):
    """Handler that takes an injected request plus a client param."""
    return q


def with_kwargs(name: str, **rest):
    """Handler with a catch-all keyword parameter."""
    return name


def hyphen(x):
    """Handler whose type is unannotated."""
    return x


# --- tests ----------------------------------------------------------------


def test_document_skeleton():
    server = make_server()
    server.add_route(r"/ping", lambda: "pong")
    spec = openapi.generate(server, title="T", version="9.9.9")
    assert spec["openapi"] == "3.1.0"
    assert spec["info"] == {"title": "T", "version": "9.9.9"}
    assert "/ping" in spec["paths"]


def test_version_defaults_to_package_version():
    server = make_server()
    spec = openapi.generate(server)
    # meander is installed editable, so a real version resolves.
    assert spec["info"]["version"] != ""


def test_named_group_becomes_path_template():
    server = make_server()
    server.add_route(r"/users/(?P<id>\d+)", get_user)
    spec = openapi.generate(server)
    assert "/users/{id}" in spec["paths"]
    op = spec["paths"]["/users/{id}"]["get"]
    (param,) = op["parameters"]
    assert param == {
        "name": "id",
        "in": "path",
        "required": True,
        "schema": {"type": "integer"},
    }


def test_bare_group_named_from_signature():
    server = make_server()
    server.add_route(r"/items/(\d+)", get_item)
    spec = openapi.generate(server)
    assert "/items/{item_id}" in spec["paths"]
    (param,) = spec["paths"]["/items/{item_id}"]["get"]["parameters"]
    assert param["name"] == "item_id"
    assert param["schema"] == {"type": "integer"}


def test_get_params_become_query():
    server = make_server()
    server.add_route(r"/search", search)
    op = openapi.generate(server)["paths"]["/search"]["get"]
    by_name = {p["name"]: p for p in op["parameters"]}
    assert by_name["q"]["in"] == "query"
    assert by_name["q"]["required"] is True
    assert by_name["limit"]["required"] is False
    assert by_name["limit"]["schema"] == {"type": "integer"}
    assert "requestBody" not in op


def test_post_params_become_request_body():
    server = make_server()
    server.add_route(r"/users", create_user, method="POST")
    op = openapi.generate(server)["paths"]["/users"]["post"]
    assert "parameters" not in op
    schema = op["requestBody"]["content"]["application/json"]["schema"]
    assert schema["properties"] == {
        "name": {"type": "string"},
        "admin": {"type": "boolean"},
    }
    assert schema["required"] == ["name"]
    assert op["requestBody"]["required"] is True


def test_injected_params_excluded():
    server = make_server()
    server.add_route(r"/thing", with_injected)
    op = openapi.generate(server)["paths"]["/thing"]["get"]
    names = {p["name"] for p in op["parameters"]}
    assert names == {"q"}


def test_kwargs_become_additional_properties():
    server = make_server()
    server.add_route(r"/bag", with_kwargs, method="POST")
    op = openapi.generate(server)["paths"]["/bag"]["post"]
    schema = op["requestBody"]["content"]["application/json"]["schema"]
    assert schema["additionalProperties"] is True
    assert schema["properties"] == {"name": {"type": "string"}}


def test_unannotated_param_is_string():
    server = make_server()
    server.add_route(r"/u", hyphen)
    (param,) = openapi.generate(server)["paths"]["/u"]["get"]["parameters"]
    assert param["schema"] == {"type": "string"}


def test_docstring_becomes_summary_and_description():
    server = make_server()
    server.add_route(r"/users/(?P<id>\d+)", get_user)
    op = openapi.generate(server)["paths"]["/users/{id}"]["get"]
    assert op["summary"] == "Fetch a single user."
    assert "identified by the path id" in op["description"]


def test_string_constant_handler_does_not_crash():
    server = make_server()
    server.add_route(r"/hello", "world")  # simple_string closure, no params
    op = openapi.generate(server)["paths"]["/hello"]["get"]
    assert op["responses"]["200"]
    assert "parameters" not in op


def test_methods_merge_on_one_path():
    server = make_server()
    server.add_route(r"/users", search)
    server.add_route(r"/users", create_user, method="POST")
    paths = openapi.generate(server)["paths"]
    assert set(paths["/users"].keys()) == {"get", "post"}


def test_multiple_servers_combine():
    one = make_server()
    one.add_route(r"/a", lambda: "a")
    two = make_server()
    two.add_route(r"/b", lambda: "b")
    paths = openapi.generate([one, two])["paths"]
    assert "/a" in paths and "/b" in paths


# --- serve() (phase 2) ----------------------------------------------------


def test_serve_registers_spec_route():
    server = make_server()
    openapi.serve(server)
    endpoint = server.router("/openapi.json", "GET")
    assert endpoint is not None
    spec = endpoint.handler()
    assert spec["openapi"] == "3.1.0"


def test_serve_reflects_routes_added_after():
    server = make_server()
    openapi.serve(server)
    server.add_route(r"/late", get_item)  # added after serve()
    spec = server.router("/openapi.json", "GET").handler()
    assert "/late" in spec["paths"]


def test_serve_excludes_its_own_route():
    server = make_server()
    server.add_route(r"/real", search)
    openapi.serve(server)
    spec = server.router("/openapi.json", "GET").handler()
    assert "/real" in spec["paths"]
    assert "/openapi.json" not in spec["paths"]


def test_serve_custom_path_and_kwargs():
    server = make_server()
    openapi.serve(server, spec_path="/spec", title="Custom")
    assert server.router("/openapi.json", "GET") is None
    spec = server.router("/spec", "GET").handler()
    assert spec["info"]["title"] == "Custom"


def test_serve_returns_server_for_chaining():
    server = make_server()
    assert openapi.serve(server) is server
