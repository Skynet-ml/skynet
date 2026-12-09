"""Tests for the Drive-style sharing of library UIs.

The routes mirror the dataset and optimization sharing: member grants, a link
with a general-access policy, claim, transfer, and the tiers each one gives.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from ...storage.models import ArtifactLibraryShareGrantModel, ArtifactLibraryShareLinkModel
from ..auth import AuthenticatedUser
from ..routers.artifact_library_share import create_artifact_library_share_router
from .test_artifact_library_router import _ALICE, _BOB, _Harness

_CAROL = AuthenticatedUser(username="carol@example.test", role="user", groups=())
_ADMIN = AuthenticatedUser(username="root@example.test", role="admin", groups=())


@pytest.fixture
def harness() -> _Harness:
    """Build a harness with the share router mounted.

    Returns:
        The harness.
    """
    built = _Harness()
    built.app.include_router(create_artifact_library_share_router(job_store=built.store))
    return built


def _entry(harness: _Harness) -> str:
    """Save one of Alice's UIs to her library.

    Args:
        harness: The harness.

    Returns:
        The entry id.
    """
    saved = harness.client.post("/artifact-library", json={"artifact_id": harness.artifact()}).json()
    return saved["entry"]["id"]


def _invite(harness: _Harness, entry_id: str, role: str) -> None:
    """Invite Bob to Alice's entry.

    Args:
        harness: The harness.
        entry_id: The entry.
        role: The tier.
    """
    harness.as_user(_ALICE)
    response = harness.client.post(
        f"/artifact-library/{entry_id}/sharing/members", json={"username": _BOB.username, "role": role}
    )
    assert response.status_code == 200, response.text


def _open_as_bob(harness: _Harness, entry_id: str) -> dict:
    """Open an entry in Bob's chat on his dataset, and confirm its setup stage.

    Args:
        harness: The harness.
        entry_id: The entry.

    Returns:
        The open answer.
    """
    harness.as_user(_BOB)
    opened = harness.client.post(
        f"/artifact-library/{entry_id}/open",
        json={"conversation_id": "chat-b", "dataset_id": harness.datasets["bob_fits"]},
    ).json()
    assert opened["setup"]["state"] == "pending"
    confirmed = harness.client.post(f"/artifacts/{opened['artifact']['id']}/setup/confirm", json={"network": False})
    assert confirmed.status_code == 200, confirmed.text
    return opened


def test_owner_invites_and_the_member_lists_the_entry(harness: _Harness) -> None:
    """A named invite lists the entry for the member with its tier; only the owner manages it."""
    entry_id = _entry(harness)
    _invite(harness, entry_id, "viewer")
    state = harness.client.get(f"/artifact-library/{entry_id}/sharing").json()
    assert (state["owner"], state["members"]) == (_ALICE.username, [{"username": _BOB.username, "role": "viewer"}])
    harness.as_user(_BOB)
    [listed] = harness.client.get("/artifact-library").json()
    assert (listed["id"], listed["role"], listed["shared_by"]) == (entry_id, "viewer", _ALICE.username)
    assert harness.client.get(f"/artifact-library/{entry_id}/sharing").status_code == 403
    assert harness.client.patch(f"/artifact-library/{entry_id}", json={"title": "x"}).status_code == 404
    harness.as_user(_CAROL)
    assert harness.client.get(f"/artifact-library/{entry_id}/sharing").status_code == 404


def test_the_owner_cannot_invite_themself(harness: _Harness) -> None:
    """An invite to the owner is 400."""
    entry_id = _entry(harness)
    response = harness.client.post(
        f"/artifact-library/{entry_id}/sharing/members", json={"username": _ALICE.username, "role": "editor"}
    )
    assert (response.status_code, response.json()["code"]) == (400, "artifacts.share.cannot_grant_self")


def test_a_viewer_save_makes_their_own_copy(harness: _Harness) -> None:
    """A viewer's Save, after the setup stage, makes a new entry they own."""
    entry_id = _entry(harness)
    _invite(harness, entry_id, "viewer")
    opened = _open_as_bob(harness, entry_id)
    saved = harness.client.post("/artifact-library", json={"artifact_id": opened["artifact"]["id"]}).json()
    assert saved["entry"]["id"] != entry_id
    assert saved["entry"]["role"] == "owner"
    harness.as_user(_ALICE)
    [owned] = harness.client.get("/artifact-library").json()
    # Version 1 is the auto-save of the create; version 2 is the save in ``_entry``.
    assert (owned["id"], owned["latest_version"]) == (entry_id, 2)


def test_an_editor_saves_versions_and_the_owner_reviews_them(harness: _Harness) -> None:
    """An editor's save adds a version to the owner's entry; the owner's next open waits for the setup."""
    entry_id = _entry(harness)
    _invite(harness, entry_id, "editor")
    opened = _open_as_bob(harness, entry_id)
    saved = harness.client.post(
        f"/artifact-library/{entry_id}/versions", json={"artifact_id": opened["artifact"]["id"]}
    ).json()
    assert (saved["entry"]["id"], saved["entry"]["latest_version"], saved["entry"]["role"]) == (entry_id, 3, "editor")
    harness.as_user(_ALICE)
    reopened = harness.client.post(
        f"/artifact-library/{entry_id}/open",
        json={"conversation_id": "chat-a", "dataset_id": harness.datasets["alice"]},
    ).json()
    assert reopened["setup"]["state"] == "pending"


def test_a_link_claim_lists_the_entry_until_the_link_is_restricted(harness: _Harness) -> None:
    """An anyone link gives its tier on claim; a restricted link removes the link memberships."""
    entry_id = _entry(harness)
    state = harness.client.put(
        f"/artifact-library/{entry_id}/sharing", json={"general_access": "anyone", "general_role": "viewer"}
    ).json()
    token = state["token"]
    assert state["share_path"] == f"/artifacts/share/{token}"
    assert state["members"] == []
    harness.as_user(_BOB)
    summary = harness.client.get(f"/artifact-library/share/{token}").json()
    assert (summary["entry_id"], summary["role"], summary["owner"]) == (entry_id, "viewer", _ALICE.username)
    claimed = harness.client.post(f"/artifact-library/share/{token}/claim").json()
    assert claimed == {"entry_id": entry_id, "role": "viewer"}
    assert [e["id"] for e in harness.client.get("/artifact-library").json()] == [entry_id]
    harness.as_user(_ALICE)
    assert harness.client.get(f"/artifact-library/{entry_id}/sharing").json()["members"] == []
    harness.client.put(f"/artifact-library/{entry_id}/sharing", json={"general_access": "restricted"})
    harness.as_user(_BOB)
    assert harness.client.get("/artifact-library").json() == []
    assert harness.client.get(f"/artifact-library/share/{token}").status_code == 404
    assert harness.client.post(f"/artifact-library/share/{token}/claim").status_code == 404


def test_claim_returns_the_role_the_library_applies(harness: _Harness) -> None:
    """A named viewer under an editor link claims as viewer; an admin claims at the link tier.

    The summary reports the same role as the claim, and the same 404.
    """
    entry_id = _entry(harness)
    _invite(harness, entry_id, "viewer")
    token = harness.client.put(
        f"/artifact-library/{entry_id}/sharing", json={"general_access": "anyone", "general_role": "editor"}
    ).json()["token"]
    harness.as_user(_BOB)
    assert harness.client.get(f"/artifact-library/share/{token}").json()["role"] == "viewer"
    assert harness.client.post(f"/artifact-library/share/{token}/claim").json() == {
        "entry_id": entry_id,
        "role": "viewer",
    }
    [listed] = harness.client.get("/artifact-library").json()
    assert listed["role"] == "viewer"
    harness.as_user(_ADMIN)
    assert harness.client.get(f"/artifact-library/share/{token}").json()["role"] == "editor"
    assert harness.client.post(f"/artifact-library/share/{token}/claim").json()["role"] == "editor"
    harness.as_user(_ALICE)
    harness.client.put(f"/artifact-library/{entry_id}/sharing", json={"general_access": "restricted"})
    harness.as_user(_ADMIN)
    assert harness.client.get(f"/artifact-library/share/{token}").status_code == 404
    assert harness.client.post(f"/artifact-library/share/{token}/claim").status_code == 404
    harness.as_user(_CAROL)
    assert harness.client.get(f"/artifact-library/share/{token}").status_code == 404
    harness.as_user(_ALICE)
    assert harness.client.get(f"/artifact-library/share/{token}").json()["role"] == "owner"
    assert harness.client.post(f"/artifact-library/share/{token}/claim").json()["role"] == "owner"


def test_sharing_reports_the_newest_of_two_live_links(harness: _Harness) -> None:
    """With two live links (an old double-click race), the config names the newest one every time."""
    entry_id = _entry(harness)
    first = harness.client.put(f"/artifact-library/{entry_id}/sharing", json={"general_access": "anyone"}).json()
    with Session(harness.store.engine) as session:
        session.add(
            ArtifactLibraryShareLinkModel(
                token="second",
                entry_id=entry_id,
                created_by=_ALICE.username,
                created_at=datetime.now(UTC) + timedelta(minutes=1),
                general_access="restricted",
                general_role="viewer",
            )
        )
        session.commit()
    assert first["token"] != "second"
    state = harness.client.get(f"/artifact-library/{entry_id}/sharing").json()
    assert (state["token"], state["general_access"]) == ("second", "restricted")


def test_transfer_moves_ownership_and_demotes_the_old_owner(harness: _Harness) -> None:
    """A transfer makes the member the owner and the old owner an editor."""
    entry_id = _entry(harness)
    _invite(harness, entry_id, "editor")
    state = harness.client.post(
        f"/artifact-library/{entry_id}/sharing/transfer", json={"username": _BOB.username}
    ).json()
    assert (state["owner"], state["members"]) == (_BOB.username, [{"username": _ALICE.username, "role": "editor"}])
    assert harness.client.get(f"/artifact-library/{entry_id}/sharing").status_code == 403
    harness.as_user(_BOB)
    [listed] = harness.client.get("/artifact-library").json()
    assert (listed["role"], listed["shared_by"]) == ("owner", None)


def test_member_delete_hides_and_owner_delete_removes(harness: _Harness) -> None:
    """A member's delete hides the entry for them only; the owner's delete removes it and its grants."""
    entry_id = _entry(harness)
    _invite(harness, entry_id, "viewer")
    harness.as_user(_BOB)
    assert harness.client.delete(f"/artifact-library/{entry_id}").status_code == 204
    assert harness.client.get("/artifact-library").json() == []
    harness.as_user(_ALICE)
    assert len(harness.client.get("/artifact-library").json()) == 1
    _invite(harness, entry_id, "viewer")
    harness.as_user(_BOB)
    assert len(harness.client.get("/artifact-library").json()) == 1
    harness.as_user(_ALICE)
    assert harness.client.delete(f"/artifact-library/{entry_id}").status_code == 204
    with Session(harness.store.engine) as session:
        assert session.query(ArtifactLibraryShareGrantModel).count() == 0
    harness.as_user(_BOB)
    assert harness.client.get("/artifact-library").json() == []


def test_members_change_and_go(harness: _Harness) -> None:
    """The owner changes a member's tier and removes the member; an unknown member is 404."""
    entry_id = _entry(harness)
    _invite(harness, entry_id, "viewer")
    path = f"/artifact-library/{entry_id}/sharing/members/{_BOB.username}"
    assert harness.client.patch(path, json={"role": "editor"}).json()["members"][0]["role"] == "editor"
    assert harness.client.delete(path).json()["members"] == []
    missing = harness.client.delete(path)
    assert (missing.status_code, missing.json()["code"]) == (404, "artifacts.share.member_not_found")
