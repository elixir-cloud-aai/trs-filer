"""Tests of roles on tools: owners, maintainers, groups and admins.

The app is created from `config.yaml` and the test overlay, whose identity
provider is mocked (see `tests/conftest.py`).
"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any
from urllib.parse import quote

from flask.testing import FlaskClient
from pymongo import MongoClient
from pymongo.collection import Collection
import pytest

from tests.conftest import (
    ADMIN,
    ADMIN_GROUP,
    COLLEAGUE,
    EDITOR,
    ISSUER,
    USER,
    USERS_GROUP,
    make_headers,
    namespaced,
)
from tests.mock_data import BASE_PATH, MOCK_TOOL, MOCK_VERSION_NO_ID
from tests.test_access_control import _doc_example, _overlay
from trs_filer.app import create_app
from trs_filer.ga4gh.trs import permissions, server
from trs_filer.ga4gh.trs.endpoints import register_objects
from trs_filer.ga4gh.trs.endpoints.register_objects import (
    CREATED_AT,
    CREATED_BY,
    UPDATED_AT,
    RegisterTool,
    RegisterToolVersion,
)
from trs_filer.utils import DB

TOOLS = f"{BASE_PATH}/tools"
# Another user, without a role on the tools of the tests and in no group
STRANGER = "mallory@example.org"


def _user_path(tool_id: str, user: str) -> str:
    """Get the path of the role of a user on a tool.

    Args:
        tool_id: Tool identifier.
        user: User (its `sub` claim, namespaced here).

    Returns:
        Path of the role, with the namespaced user encoded.
    """
    subject = quote(namespaced(user), safe="")
    return f"{TOOLS}/{tool_id}/permissions/users/{subject}"


def _register(client: FlaskClient, user: str = USER) -> str:
    """Register a tool.

    Args:
        client: Test client.
        user: User registering the tool.

    Returns:
        Identifier of the tool.
    """
    response = client.post(TOOLS, json=MOCK_TOOL, headers=make_headers(user))
    assert response.status_code == 200, response.get_json()
    tool_id: str = response.get_json()
    return tool_id


def _version_id(client: FlaskClient, tool_id: str) -> str:
    """Get the identifier of the first version of a tool.

    Args:
        client: Test client.
        tool_id: Tool identifier.

    Returns:
        Version identifier.
    """
    version_id: str = client.get(f"{TOOLS}/{tool_id}/versions").get_json()[0]["id"]
    return version_id


def _grant(
    client: FlaskClient,
    tool_id: str,
    subject: str,
    role: str,
    by: str = USER,
    group: bool = False,
) -> Any:
    """Grant a user or group a role on a tool.

    Args:
        client: Test client.
        tool_id: Tool identifier.
        subject: User (its `sub` claim, namespaced here) or group.
        role: Role to grant.
        by: User granting the role.
        group: Whether the subject is a group.

    Returns:
        Response.
    """
    if group:
        path = f"{TOOLS}/{tool_id}/permissions/groups/{quote(subject, safe='')}"
    else:
        path = _user_path(tool_id, subject)
    return client.put(
        path,
        json={"role": role},
        headers=make_headers(by),
    )


def _roles(client: FlaskClient, tool_id: str, by: str = ADMIN) -> Any:
    """List the roles on a tool.

    Args:
        client: Test client.
        tool_id: Tool identifier.
        by: User listing the roles.

    Returns:
        Response.
    """
    return client.get(f"{TOOLS}/{tool_id}/permissions", headers=make_headers(by))


def _changes(tool_id: str, version_id: str) -> dict[str, tuple[str, str, Any]]:
    """Get the changes of a tool, by name.

    Args:
        tool_id: Tool identifier.
        version_id: Identifier of a version of the tool.

    Returns:
        Method, path and body of each change.
    """
    tool = f"{TOOLS}/{tool_id}"
    return {
        "add version": ("POST", f"{tool}/versions", MOCK_VERSION_NO_ID),
        "replace version": (
            "PUT",
            f"{tool}/versions/{version_id}",
            MOCK_VERSION_NO_ID,
        ),
        "delete version": ("DELETE", f"{tool}/versions/{version_id}", None),
        "replace tool": ("PUT", tool, MOCK_TOOL),
        "list roles": ("GET", f"{tool}/permissions", None),
        "grant role": (
            "PUT",
            _user_path(tool_id, STRANGER),
            {"role": "maintainer"},
        ),
        "delete tool": ("DELETE", tool, None),
    }


def _check_changes(
    client: FlaskClient, tool_id: str, user: str, allowed: set[str]
) -> None:
    """Check which changes of a tool a user may make.

    The tool gets a second version first, so that one can be deleted.

    Args:
        client: Test client.
        tool_id: Tool identifier.
        user: User making the changes.
        allowed: Names of the changes the user may make (cf. `_changes()`).
    """
    response = client.post(
        f"{TOOLS}/{tool_id}/versions",
        json=MOCK_VERSION_NO_ID,
        headers=make_headers(ADMIN),
    )
    assert response.status_code == 200
    changes = _changes(tool_id, _version_id(client, tool_id))
    for name, (method, path, body) in changes.items():
        response = client.open(
            path, method=method, json=body, headers=make_headers(user)
        )
        expected = 200 if name in allowed else 403
        assert response.status_code == expected, (name, response.get_json())


def test_creator_owns_tool(client: FlaskClient) -> None:
    """The user registering a tool becomes its owner.

    Owners and admins list the roles; other users may not, also with the
    default rules for reads, and anonymous requests need a token.

    Args:
        client: Test client.
    """
    tool_id = _register(client)
    owner = [{"subject_type": "user", "subject": namespaced(USER), "role": "owner"}]
    for user in (USER, ADMIN):
        response = _roles(client, tool_id, by=user)
        assert response.status_code == 200
        assert response.get_json() == owner
    assert _roles(client, tool_id, by=STRANGER).status_code == 403
    anonymous = client.application.test_client()
    assert anonymous.get(f"{TOOLS}/{tool_id}/permissions").status_code == 401


def test_owner_changes(client: FlaskClient) -> None:
    """Owners may make all changes of their tools.

    Args:
        client: Test client.
    """
    tool_id = _register(client)
    _check_changes(client, tool_id, USER, set(_changes(tool_id, "x")))


def test_maintainer_changes(client: FlaskClient) -> None:
    """Maintainers may add and replace versions, nothing else.

    Args:
        client: Test client.
    """
    tool_id = _register(client)
    assert _grant(client, tool_id, COLLEAGUE, "maintainer").status_code == 200
    _check_changes(client, tool_id, COLLEAGUE, {"add version", "replace version"})


def test_others_changes(client: FlaskClient) -> None:
    """Users without a role on a tool may not change it.

    Args:
        client: Test client.
    """
    tool_id = _register(client)
    _check_changes(client, tool_id, STRANGER, set())


def test_admin_changes(client: FlaskClient) -> None:
    """Admins may make all changes of tools of others.

    Args:
        client: Test client.
    """
    tool_id = _register(client)
    _check_changes(client, tool_id, ADMIN, set(_changes(tool_id, "x")))


def test_put_new_tool(client: FlaskClient) -> None:
    """Any user may register a tool with `PUT`, but only its owners replace it.

    Args:
        client: Test client.
    """
    path = f"{TOOLS}/NEWTOOL"
    response = client.put(path, json=MOCK_TOOL, headers=make_headers(USER))
    assert response.status_code == 200
    assert _roles(client, "NEWTOOL").get_json() == [
        {"subject_type": "user", "subject": namespaced(USER), "role": "owner"}
    ]
    response = client.put(path, json=MOCK_TOOL, headers=make_headers(STRANGER))
    assert response.status_code == 403
    response = client.put(path, json=MOCK_TOOL, headers=make_headers(USER))
    assert response.status_code == 200
    # the owner stays the user who registered it
    assert _roles(client, "NEWTOOL").get_json() == [
        {"subject_type": "user", "subject": namespaced(USER), "role": "owner"}
    ]


def test_put_tool_unusable_id(
    client: FlaskClient, tools: Collection[dict[str, Any]]
) -> None:
    """New tools with identifiers that can't be stored in roles are refused.

    Args:
        client: Test client.
        tools: Collection `tools`.
    """
    response = client.put(f"{TOOLS}/A,B", json=MOCK_TOOL, headers=make_headers(USER))
    assert response.status_code == 400
    assert "commas" in response.get_json()["detail"]
    assert tools.count_documents({}) == 0


@pytest.mark.parametrize("again", [False, True], ids=["deleted", "registered again"])
def test_tool_deleted_while_owned(
    client: FlaskClient,
    tools: Collection[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    again: bool,
) -> None:
    """The owner role of a tool deleted while it is granted is revoked again.

    Also if a tool is registered again with the identifier meanwhile: the
    role isn't granted on that one.

    Args:
        client: Test client.
        tools: Collection `tools`.
        monkeypatch: Patch of the grant of the owner role.
        again: Whether the tool is registered again after it is deleted.
    """
    add_owner = permissions.add_owner

    def delete_first(path: str) -> None:
        tools.delete_one({"id": "NEWTOOL"})
        if again:
            tools.insert_one({**MOCK_TOOL, "id": "NEWTOOL", "name": "other"})
        add_owner(path)

    monkeypatch.setattr(permissions, "add_owner", delete_first)
    response = client.put(
        f"{TOOLS}/NEWTOOL", json=MOCK_TOOL, headers=make_headers(USER)
    )
    assert response.status_code == 200
    monkeypatch.setattr(permissions, "add_owner", add_owner)
    if not again:
        # to list the roles left on the identifier
        tools.insert_one({**MOCK_TOOL, "id": "NEWTOOL"})
    assert _roles(client, "NEWTOOL").get_json() == []


def test_owner_role_fails(
    client: FlaskClient,
    tools: Collection[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new tool is deleted again if its owner role can't be granted.

    Args:
        client: Test client.
        tools: Collection `tools`.
        monkeypatch: Patch of the grant of the owner role.
    """

    def fail(path: str) -> None:
        raise RuntimeError("Can't store roles")

    monkeypatch.setattr(permissions, "add_owner", fail)
    response = client.post(TOOLS, json=MOCK_TOOL, headers=make_headers(USER))
    assert response.status_code == 500
    assert tools.count_documents({}) == 0


def test_delete_tool_revokes_roles(client: FlaskClient) -> None:
    """Deleting a tool revokes its roles, also for a tool with its identifier.

    Args:
        client: Test client.
    """
    path = f"{TOOLS}/NEWTOOL"
    response = client.put(path, json=MOCK_TOOL, headers=make_headers(USER))
    assert response.status_code == 200
    assert _grant(client, "NEWTOOL", COLLEAGUE, "maintainer").status_code == 200
    assert client.delete(path, headers=make_headers(USER)).status_code == 200
    response = client.put(path, json=MOCK_TOOL, headers=make_headers(STRANGER))
    assert response.status_code == 200
    assert _roles(client, "NEWTOOL").get_json() == [
        {"subject_type": "user", "subject": namespaced(STRANGER), "role": "owner"}
    ]
    response = client.delete(path, headers=make_headers(USER))
    assert response.status_code == 403


def test_last_owner(client: FlaskClient) -> None:
    """The last owner of a tool can't be removed or downgraded.

    Once another owner is granted, they can.

    Args:
        client: Test client.
    """
    tool_id = _register(client)
    path = _user_path(tool_id, USER)
    response = client.delete(path, headers=make_headers(USER))
    assert response.status_code == 409
    assert response.get_json()["status"] == 409
    assert _grant(client, tool_id, USER, "maintainer").status_code == 409
    assert _grant(client, tool_id, COLLEAGUE, "owner").status_code == 200
    assert _grant(client, tool_id, USER, "maintainer").status_code == 200
    response = _grant(client, tool_id, COLLEAGUE, "maintainer", by=COLLEAGUE)
    assert response.status_code == 409
    assert client.delete(path, headers=make_headers(COLLEAGUE)).status_code == 200
    assert _roles(client, tool_id).get_json() == [
        {"subject_type": "user", "subject": namespaced(COLLEAGUE), "role": "owner"}
    ]


def test_role_errors(client: FlaskClient) -> None:
    """Invalid roles, tools and subjects without roles are refused.

    Args:
        client: Test client.
    """
    tool_id = _register(client)
    assert _grant(client, tool_id, COLLEAGUE, "admin").status_code == 400
    response = client.delete(
        _user_path(tool_id, STRANGER),
        headers=make_headers(USER),
    )
    assert response.status_code == 404
    assert _grant(client, "NOTOOL", COLLEAGUE, "owner", by=ADMIN).status_code == 404
    assert _roles(client, "NOTOOL").status_code == 404
    assert _grant(client, "NOTOOL", COLLEAGUE, "owner").status_code == 403


def test_group_roles(client: FlaskClient) -> None:
    """Owners grant roles to their groups, whose members then have them.

    Args:
        client: Test client.
    """
    tool_id = _register(client)
    response = _grant(client, tool_id, USERS_GROUP, "maintainer", group=True)
    assert response.status_code == 200
    assert response.get_json() == {
        "subject_type": "group",
        "subject": USERS_GROUP,
        "role": "maintainer",
    }
    _check_changes(client, tool_id, COLLEAGUE, {"add version", "replace version"})
    assert _roles(client, tool_id).get_json() == [
        {"subject_type": "user", "subject": namespaced(USER), "role": "owner"},
        {"subject_type": "group", "subject": USERS_GROUP, "role": "maintainer"},
    ]
    # Groups count as owners
    assert _grant(client, tool_id, USERS_GROUP, "owner", group=True).status_code == 200
    path = _user_path(tool_id, USER)
    assert client.delete(path, headers=make_headers(USER)).status_code == 200
    group_path = f"{TOOLS}/{tool_id}/permissions/groups/{quote(USERS_GROUP, safe='')}"
    response = client.delete(group_path, headers=make_headers(COLLEAGUE))
    assert response.status_code == 409


def test_group_roles_members_only(client: FlaskClient) -> None:
    """Owners grant roles only to their groups; admins to any group.

    Any owner may revoke the roles of groups.

    Args:
        client: Test client.
    """
    tool_id = _register(client)
    response = _grant(client, tool_id, ADMIN_GROUP, "maintainer", group=True)
    assert response.status_code == 403
    assert response.get_json()["status"] == 403
    response = _grant(client, tool_id, "other-team", "maintainer", by=ADMIN, group=True)
    assert response.status_code == 200
    path = f"{TOOLS}/{tool_id}/permissions/groups/other-team"
    assert client.delete(path, headers=make_headers(USER)).status_code == 200
    assert client.delete(path, headers=make_headers(USER)).status_code == 404


def test_tools_without_owners(
    client: FlaskClient, tools: Collection[dict[str, Any]]
) -> None:
    """Tools stored before tools had owners: admins grant the first owner.

    Args:
        client: Test client.
        tools: Collection `tools`.
    """
    tool_id = _register(client)
    tool = tools.find_one({"id": tool_id}, {"_id": False})
    assert tool is not None
    for field in (CREATED_BY, CREATED_AT, UPDATED_AT):
        del tool[field]
    tool["id"] = "OLDTOOL"
    tools.insert_one(tool)
    path = f"{TOOLS}/OLDTOOL"
    assert client.put(path, json=MOCK_TOOL, headers=make_headers(USER)).status_code == (
        403
    )
    assert _roles(client, "OLDTOOL").get_json() == []
    assert _roles(client, "OLDTOOL", by=USER).status_code == 403
    assert _grant(client, "OLDTOOL", USER, "owner").status_code == 403
    assert _grant(client, "OLDTOOL", USER, "maintainer", by=ADMIN).status_code == 400
    assert _grant(client, "OLDTOOL", USER, "owner", by=ADMIN).status_code == 200
    assert client.put(path, json=MOCK_TOOL, headers=make_headers(USER)).status_code == (
        200
    )


def test_internal_fields(
    client: FlaskClient,
    tools: Collection[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Who registered a tool and when is stored, but not served.

    Replacing the tool keeps them; changes of the tool and of its versions
    update when it last changed.

    Args:
        client: Test client.
        tools: Collection `tools`.
        monkeypatch: Patch of the clock, which advances a second per call.
    """
    start = datetime(2026, 1, 1, tzinfo=UTC)
    seconds = count()

    def clock() -> datetime:
        return start + timedelta(seconds=next(seconds))

    monkeypatch.setattr(register_objects, "now", clock)
    monkeypatch.setattr(server, "now", clock)
    tool_id = _register(client)
    stored = tools.find_one({"id": tool_id})
    assert stored is not None
    assert stored[CREATED_BY] == namespaced(USER)
    assert stored[CREATED_AT] == stored[UPDATED_AT]
    for response in (
        client.get(f"{TOOLS}/{tool_id}"),
        client.get(TOOLS),
    ):
        for field in (CREATED_BY, CREATED_AT, UPDATED_AT):
            assert field not in response.get_data(as_text=True)
    updated = stored[UPDATED_AT]
    tool = deepcopy(MOCK_TOOL)
    tool["name"] = "renamed"
    changes = [
        ("PUT", f"{TOOLS}/{tool_id}", tool, ADMIN),
        ("POST", f"{TOOLS}/{tool_id}/versions", MOCK_VERSION_NO_ID, USER),
    ]
    for method, path, body, user in changes:
        response = client.open(
            path, method=method, json=body, headers=make_headers(user)
        )
        assert response.status_code == 200
        changed = tools.find_one({"id": tool_id})
        assert changed is not None
        assert changed[CREATED_BY] == namespaced(USER)
        assert changed[CREATED_AT] == stored[CREATED_AT]
        assert changed[UPDATED_AT] > updated
        updated = changed[UPDATED_AT]
    version_id = _version_id(client, tool_id)
    version_changes: list[tuple[str, dict[str, Any] | None]] = [
        ("PUT", MOCK_VERSION_NO_ID),
        ("DELETE", None),
    ]
    for method, version in version_changes:
        response = client.open(
            f"{TOOLS}/{tool_id}/versions/{version_id}",
            method=method,
            json=version,
            headers=make_headers(USER),
        )
        assert response.status_code == 200
        changed = tools.find_one({"id": tool_id})
        assert changed is not None
        assert changed[UPDATED_AT] > updated
        updated = changed[UPDATED_AT]


def test_tool_classes(
    client: FlaskClient, toolclasses: Collection[dict[str, Any]]
) -> None:
    """Any user adds tool classes; only admins replace and delete them.

    Args:
        client: Test client.
        toolclasses: Collection `toolclasses`.
    """
    tool_class = {"name": "Workflow", "description": "A workflow."}
    path = f"{BASE_PATH}/toolClasses/new"
    response = client.put(path, json=tool_class, headers=make_headers(USER))
    assert response.status_code == 200
    response = client.put(path, json=tool_class, headers=make_headers(USER))
    assert response.status_code == 403
    assert client.delete(path, headers=make_headers(USER)).status_code == 403
    changed = {**tool_class, "name": "Changed"}
    response = client.put(path, json=changed, headers=make_headers(ADMIN))
    assert response.status_code == 200
    # the user who added the tool class is kept
    assert toolclasses.find_one({"id": "new"}, {"_id": False}) == {
        **changed,
        "id": "new",
        "_createdBy": namespaced(USER),
    }
    response = client.post(
        f"{BASE_PATH}/toolClasses", json=tool_class, headers=make_headers(USER)
    )
    assert response.status_code == 200


def test_editors_no_roles(
    mongo_client: MongoClient[dict[str, Any]], overlay: Path
) -> None:
    """Editors of the documented example may not change roles on tools.

    Args:
        mongo_client: MongoDB client.
        overlay: Config overlay.
    """
    _overlay(overlay, _doc_example("editors.yaml"))
    editors_client = create_app().app.test_client()
    tool_id = _register(editors_client)
    response = _grant(editors_client, tool_id, EDITOR, "owner", by=EDITOR)
    assert response.status_code == 403
    assert _roles(editors_client, tool_id, by=EDITOR).status_code == 403
    response = editors_client.delete(f"{TOOLS}/{tool_id}", headers=make_headers(EDITOR))
    assert response.status_code == 200


@pytest.mark.parametrize("again", [False, True], ids=["deleted", "registered again"])
def test_delete_tool_concurrently(
    client: FlaskClient,
    tools: Collection[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    again: bool,
) -> None:
    """A tool deleted meanwhile is not found.

    A tool registered again with the identifier meanwhile isn't deleted.

    Args:
        client: Test client.
        tools: Collection `tools`.
        monkeypatch: Patch of the revocation of roles, called between the
            check and the deletion.
        again: Whether the tool is registered again after it is deleted.
    """
    tool_id = _register(client)
    remove_roles = server.remove_roles

    def delete_first(id: str) -> None:
        if tools.delete_one({"id": id}).deleted_count and again:
            tools.insert_one({**MOCK_TOOL, "id": id, "name": "other"})
        remove_roles(id)

    monkeypatch.setattr(server, "remove_roles", delete_first)
    response = client.delete(f"{TOOLS}/{tool_id}", headers=make_headers(ADMIN))
    assert response.status_code == 404
    assert tools.count_documents({"id": tool_id}) == int(again)


def test_restricted_adding(
    mongo_client: MongoClient[dict[str, Any]], overlay: Path
) -> None:
    """Without the rules for adding, users add neither with `POST` nor `PUT`.

    Admins still do.

    Args:
        mongo_client: MongoDB client.
        overlay: Config overlay.
    """
    _overlay(
        overlay,
        {
            "security": {
                "access_control": {
                    "policies": {"add-tool-classes": None, "register-tools": None}
                }
            }
        },
    )
    client = create_app().app.test_client()
    tool_class = {"name": "Workflow", "description": "A workflow."}
    writes = [
        ("POST", TOOLS, MOCK_TOOL),
        ("PUT", f"{TOOLS}/NEWTOOL", MOCK_TOOL),
        ("POST", f"{BASE_PATH}/toolClasses", tool_class),
        ("PUT", f"{BASE_PATH}/toolClasses/new", tool_class),
    ]
    for user, expected in ((USER, 403), (ADMIN, 200)):
        for method, path, body in writes:
            response = client.open(
                path, method=method, json=body, headers=make_headers(user)
            )
            assert response.status_code == expected, (user, method, path)


def test_replace_rules_dont_add(
    mongo_client: MongoClient[dict[str, Any]], overlay: Path
) -> None:
    """Rules for the paths of objects let users replace them, not add them.

    Adding with `PUT` needs the rule for adding to the collection (`POST`),
    e.g., also for editors, or users with a role left on the identifier.

    Args:
        mongo_client: MongoDB client.
        overlay: Config overlay.
    """
    editors = _doc_example("editors.yaml")
    editors["security"]["access_control"]["policies"].update(
        {
            "add-tool-classes": None,
            "register-tools": None,
            "editors-replace-tool-classes": [
                "p",
                "editor",
                "/ga4gh/trs/v2/toolClasses/:id",
                "PUT",
            ],
        }
    )
    _overlay(overlay, editors)
    client = create_app().app.test_client()
    tool_class = {"name": "Workflow", "description": "A workflow."}
    writes = [
        (f"{TOOLS}/NEWTOOL", MOCK_TOOL),
        (f"{BASE_PATH}/toolClasses/new", tool_class),
    ]
    for path, body in writes:
        response = client.put(path, json=body, headers=make_headers(EDITOR))
        assert response.status_code == 403, path
        response = client.put(path, json=body, headers=make_headers(ADMIN))
        assert response.status_code == 200, path
        response = client.put(path, json=body, headers=make_headers(EDITOR))
        assert response.status_code == 200, path


def test_put_tool_class_deleted_meanwhile(
    client: FlaskClient,
    toolclasses: Collection[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool class deleted after the check for replacing isn't added again.

    Args:
        client: Test client.
        toolclasses: Collection `toolclasses`.
        monkeypatch: Patch of the existence check of tool classes.
    """
    path = f"{BASE_PATH}/toolClasses/new"
    tool_class = {"name": "Workflow", "description": "A workflow."}
    monkeypatch.setattr(server, "tool_class_exists", lambda id: True)
    response = client.put(path, json=tool_class, headers=make_headers(ADMIN))
    assert response.status_code == 409
    assert toolclasses.count_documents({"id": "new"}) == 0


@pytest.mark.parametrize("again", [False, True], ids=["deleted", "registered again"])
def test_put_tool_replaced_concurrently(
    client: FlaskClient,
    tools: Collection[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    again: bool,
) -> None:
    """Only the tool checked is replaced, not one registered again meanwhile.

    Nor is a tool deleted meanwhile added again.

    Args:
        client: Test client.
        tools: Collection `tools`.
        monkeypatch: Patch of the registration of tools.
        again: Whether the tool is registered again after it is deleted.
    """
    path = f"{TOOLS}/NEWTOOL"
    response = client.put(path, json=MOCK_TOOL, headers=make_headers(USER))
    assert response.status_code == 200
    register = RegisterTool.register_metadata

    def delete_first(tool: RegisterTool) -> None:
        # the tool is deleted (and registered again) after the check
        tools.delete_one({"id": "NEWTOOL"})
        if again:
            tools.insert_one({**MOCK_TOOL, "id": "NEWTOOL", "name": "other"})
        register(tool)

    monkeypatch.setattr(RegisterTool, "register_metadata", delete_first)
    response = client.put(path, json=MOCK_TOOL, headers=make_headers(USER))
    assert response.status_code == 409
    stored = tools.find_one({"id": "NEWTOOL"})
    if again:
        assert stored is not None
        assert stored["name"] == "other"
    else:
        assert stored is None


def test_put_tool_deleted_while_replaced(
    client: FlaskClient,
    tools: Collection[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tool deleted after it was read for replacing isn't added again.

    Args:
        client: Test client.
        tools: Collection `tools`.
        monkeypatch: Patch of the meta versions, called between reading and
            replacing the tool.
    """
    path = f"{TOOLS}/NEWTOOL"
    response = client.put(path, json=MOCK_TOOL, headers=make_headers(USER))
    assert response.status_code == 200
    next_meta_version = register_objects.next_meta_version

    def delete_first(*args: Any, **kwargs: Any) -> str:
        tools.delete_one({"id": "NEWTOOL"})
        return next_meta_version(*args, **kwargs)

    monkeypatch.setattr(register_objects, "next_meta_version", delete_first)
    response = client.put(path, json=MOCK_TOOL, headers=make_headers(USER))
    assert response.status_code == 409
    assert tools.find_one({"id": "NEWTOOL"}) is None


@pytest.mark.parametrize("again", [False, True], ids=["deleted", "registered again"])
@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_version_of_tool_deleted_meanwhile(
    client: FlaskClient,
    tools: Collection[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    again: bool,
) -> None:
    """Versions go only to the tool checked, not to one registered again.

    Args:
        client: Test client.
        tools: Collection `tools`.
        monkeypatch: Patch of the processing of versions.
        method: Whether the version is added or replaced.
        again: Whether the tool is registered again after it is deleted.
    """
    response = client.put(
        f"{TOOLS}/NEWTOOL", json=MOCK_TOOL, headers=make_headers(USER)
    )
    assert response.status_code == 200
    stored = tools.find_one({"id": "NEWTOOL"})
    assert stored is not None
    version_id = stored["versions"][0]["id"]
    process = RegisterToolVersion.process_metadata

    def delete_first(version: RegisterToolVersion) -> None:
        # the tool is deleted (and registered again) while files are fetched
        tools.delete_one({"id": "NEWTOOL"})
        if again:
            tools.insert_one({"id": "NEWTOOL", "name": "other", "versions": []})
        process(version)

    monkeypatch.setattr(RegisterToolVersion, "process_metadata", delete_first)
    path = f"{TOOLS}/NEWTOOL/versions"
    if method == "PUT":
        path = f"{path}/{version_id}"
    response = client.open(
        path, method=method, json=MOCK_VERSION_NO_ID, headers=make_headers(USER)
    )
    assert response.status_code == 409
    stored = tools.find_one({"id": "NEWTOOL"})
    if again:
        assert stored is not None
        assert stored["versions"] == []
    else:
        assert stored is None


def test_bare_subjects(
    mongo_client: MongoClient[dict[str, Any]], overlay: Path
) -> None:
    """With `namespace: ""` for the issuer, subjects are stored bare.

    As before FOCA 0.23, so that the roles and `_createdBy` fields stored by
    earlier images keep applying (see `docs/upgrading.md`).

    Args:
        mongo_client: MongoDB client.
        overlay: Config overlay.
    """
    _overlay(
        overlay,
        {"security": {"auth": {"issuers": [{"issuer": ISSUER, "namespace": ""}]}}},
    )
    bare_client = create_app().app.test_client()
    tool_id = _register(bare_client)
    response = bare_client.get(
        f"{TOOLS}/{tool_id}/permissions", headers=make_headers(USER)
    )
    assert response.get_json() == [
        {"subject_type": "user", "subject": USER, "role": "owner"}
    ]
    tool = mongo_client[DB]["tools"].find_one({"id": tool_id})
    assert tool is not None
    assert tool[CREATED_BY] == USER
    response = bare_client.put(
        f"{TOOLS}/{tool_id}/permissions/users/{COLLEAGUE}",
        json={"role": "maintainer"},
        headers=make_headers(USER),
    )
    assert response.status_code == 200
    response = bare_client.post(
        f"{TOOLS}/{tool_id}/versions",
        json=MOCK_VERSION_NO_ID,
        headers=make_headers(COLLEAGUE),
    )
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("issuer", "user", "known"),
    [
        (ISSUER, namespaced(COLLEAGUE), True),
        (ISSUER, COLLEAGUE, False),
        ({"issuer": ISSUER, "namespace": ""}, COLLEAGUE, True),
    ],
    ids=["namespaced", "bare", "bare-kept"],
)
@pytest.mark.parametrize("api", ["roles", "permissions"])
def test_unknown_user(
    mongo_client: MongoClient[dict[str, Any]],
    overlay: Path,
    issuer: str | dict[str, str],
    user: str,
    known: bool,
    api: str,
) -> None:
    """Users that no trusted issuer has can't be granted roles (FOCA 0.24).

    For example, users without the namespace of the issuer, unless it keeps
    its subjects bare: the role would apply to nobody.

    Args:
        mongo_client: MongoDB client.
        overlay: Config overlay.
        issuer: Trusted issuer, as configured.
        user: User identifier to grant the role to.
        known: Whether the issuer has the user.
        api: Whether to grant the role via the API of the app (`roles`) or
            FOCA's permissions API.
    """
    _overlay(overlay, {"security": {"auth": {"issuers": [issuer]}}})
    client = create_app().app.test_client()
    tool = f"{TOOLS}/{_register(client)}"
    if api == "roles":
        response = client.put(
            f"{tool}/permissions/users/{quote(user, safe='')}",
            json={"role": "maintainer"},
            headers=make_headers(USER),
        )
        location = ("parameter", "userId")
    else:
        rule = {"v0": f"user:{user}", "v1": "admin"}
        response = client.post(
            "/admin/access-control/permissions",
            json={"policy_type": "g", "rule": rule},
            headers=make_headers(ADMIN),
        )
        location = ("pointer", "#/rule/v0")
    if known:
        assert response.status_code in (200, 201)
    else:
        assert response.status_code == 400
        key, value = location
        assert [(e[key], e["code"]) for e in response.get_json()["errors"]] == [
            (value, "unknown-user")
        ]
    response = client.post(
        f"{tool}/versions", json=MOCK_VERSION_NO_ID, headers=make_headers(COLLEAGUE)
    )
    assert response.status_code == (200 if known else 403)


def test_last_known_owner(
    mongo_client: MongoClient[dict[str, Any]], overlay: Path
) -> None:
    """Owners that no trusted issuer has don't count as other owners.

    For example, bare owners stored before the issuer namespaced its subjects
    (FOCA 0.24): nobody could act as owner if the last other one was removed.

    Args:
        mongo_client: MongoDB client.
        overlay: Config overlay.
    """
    bare = {"issuer": ISSUER, "namespace": ""}
    _overlay(overlay, {"security": {"auth": {"issuers": [bare]}}})
    tool_id = _register(create_app().app.test_client())
    _overlay(overlay, {"security": {"auth": {"issuers": [ISSUER]}}})
    client = create_app().app.test_client()
    path = _user_path(tool_id, USER)
    admin = make_headers(ADMIN)
    response = client.put(path, json={"role": "owner"}, headers=admin)
    assert response.status_code == 200
    user = make_headers(USER)
    assert client.delete(path, headers=user).status_code == 409
    response = client.put(path, json={"role": "maintainer"}, headers=user)
    assert response.status_code == 409
    # the bare owner can be removed
    bare_path = f"{TOOLS}/{tool_id}/permissions/users/{USER}"
    assert client.delete(bare_path, headers=user).status_code == 200


@pytest.mark.parametrize("bare", [False, True], ids=["namespaced", "bare"])
def test_bare_user_in_policies(
    mongo_client: MongoClient[dict[str, Any]], overlay: Path, bare: bool
) -> None:
    """Configured rules may name bare users only with `namespace: ""`.

    Otherwise the app refuses to start (see `docs/upgrading.md`).

    Args:
        mongo_client: MongoDB client.
        overlay: Config overlay.
        bare: Whether the issuer keeps its subjects bare.
    """
    issuer: Any = {"issuer": ISSUER, "namespace": ""} if bare else ISSUER
    _overlay(
        overlay,
        {
            "security": {
                "auth": {"issuers": [issuer]},
                "access_control": {
                    "policies": {"bare-admin": ["g", f"user:{USER}", "admin"]}
                },
            }
        },
    )
    if bare:
        create_app()
    else:
        with pytest.raises(ValueError, match="bare-admin"):
            create_app()
