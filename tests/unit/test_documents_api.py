"""Documents management: list, upload / new version (multipart), retire (#24, FR-13)."""

import uuid
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.embeddings import EmbeddingError, EmbeddingTask
from app.main import create_app
from tests.admin_support import admin_client, admin_settings
from tests.fakes import FakeRepo, FakeVerifiedAnswer, FixedClock

MARKDOWN = b"""---
slug: drone-policy
title: Drone Policy
effective_date: 2027-01-01
---
# Drone Policy

## In the Everest region

Drones need a permit from the local municipality and are not allowed near monasteries.
"""
TEXT = b"Teahouses charge a small fee for charging phones. Wifi is slow above Chhomrong."


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def repos() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def app() -> FastAPI:
    return create_app(admin_settings())


@pytest.fixture
def client(app: FastAPI, repos: FakeRepo, clock: FixedClock) -> Iterator[TestClient]:
    with admin_client(app, repos, clock) as c:
        yield c


def upload(client: TestClient, name: str, data: bytes, **form: str) -> Any:
    return client.post("/admin/documents", files={"file": (name, data)}, data=form)


def test_markdown_with_front_matter(client: TestClient, repos: FakeRepo) -> None:
    response = upload(client, "drone-policy.md", MARKDOWN)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["outcome"], body["version"], body["rechecked"]) == ("created", 1, 0)
    assert body["chunks"] >= 1
    doc = body["document"]
    assert (doc["slug"], doc["title"], doc["status"], doc["expired"]) == (
        "drone-policy",
        "Drone Policy",
        "active",
        False,
    )
    assert doc["chunks"] == body["chunks"]
    assert doc["filename"] == "drone-policy.md"

    [listed] = client.get("/admin/documents").json()["items"]
    assert listed["id"] == doc["id"]


def test_text_with_form_fields(client: TestClient) -> None:
    body = upload(
        client,
        "C:\\\\Users\\\\owner\\\\teahouses.txt",
        TEXT,
        slug="teahouses",
        title="Teahouses",
        effective_date="2027-01-01",
        valid_until="2027-12-31",
    ).json()
    assert body["document"]["slug"] == "teahouses"
    assert body["document"]["filename"] == "teahouses.txt"  # no client path kept
    assert body["document"]["valid_until"] == "2027-12-31"


def test_form_wins_over_front_matter(client: TestClient) -> None:
    body = upload(
        client,
        "drone-policy.md",
        MARKDOWN,
        slug="drones",
        title="Drones (2027)",
        effective_date="2027-01-05",
    ).json()
    assert (body["document"]["slug"], body["document"]["title"]) == ("drones", "Drones (2027)")


def test_new_version_flags_linked_verified_answers(client: TestClient, repos: FakeRepo) -> None:
    first = upload(client, "drone-policy.md", MARKDOWN).json()
    same = upload(client, "drone-policy.md", MARKDOWN).json()
    assert (same["outcome"], same["version"], same["chunks"]) == ("unchanged", 1, 0)

    linked = FakeVerifiedAnswer([uuid.UUID(first["document"]["id"])])
    repos.documents.verified_answers.append(linked)
    changed = upload(client, "drone-policy.md", MARKDOWN + b"\nFines apply.\n").json()
    assert (changed["outcome"], changed["version"], changed["rechecked"]) == ("updated", 2, 1)
    assert linked.recheck_reason == "document_updated"
    [listed] = client.get("/admin/documents").json()["items"]
    assert (listed["version"], listed["status"]) == (2, "active")


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({"slug": "only-a-slug"}, "title"),
        ({"slug": "Bad Slug", "title": "T", "effective_date": "2027-01-01"}, "slug"),
        ({"slug": "s", "title": "T", "effective_date": "soon"}, "effective_date"),
        (
            {
                "slug": "s",
                "title": "T",
                "effective_date": "2027-02-01",
                "valid_until": "2027-01-01",
            },
            "valid_until is before effective_date",
        ),
    ],
)
def test_bad_form(client: TestClient, repos: FakeRepo, form: dict[str, str], message: str) -> None:
    response = upload(client, "teahouses.txt", TEXT, **form)
    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert repos.documents.documents == {}


@pytest.mark.parametrize(
    ("name", "data", "message"),
    [
        ("teahouses.txt", TEXT, "slug, title and effective_date are required"),
        ("notes.docx", b"PK\x03\x04", "unsupported file type"),
        ("empty.md", b"", "file is empty"),
        ("fake.pdf", b"not a pdf", "doesn't match the file extension"),
    ],
)
def test_unusable_files(
    client: TestClient, repos: FakeRepo, name: str, data: bytes, message: str
) -> None:
    response = upload(client, name, data)
    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert repos.documents.documents == {}


def test_size_limit(repos: FakeRepo, clock: FixedClock) -> None:
    app = create_app(admin_settings().model_copy(update={"max_upload_mb": 1}))
    with admin_client(app, repos, clock) as c:
        response = upload(c, "big.md", MARKDOWN + b"x" * 1_048_576)
    assert response.status_code == 422
    assert "MAX_UPLOAD_MB" in response.json()["detail"]


class BrokenEmbedder:
    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[list[float]]:
        raise EmbeddingError("quota")


def test_embedding_failure_stores_nothing(
    app: FastAPI, client: TestClient, repos: FakeRepo
) -> None:
    app.state.embedder = BrokenEmbedder()
    assert upload(client, "drone-policy.md", MARKDOWN).status_code == 503
    app.state.embedder = None
    assert upload(client, "drone-policy.md", MARKDOWN).status_code == 503
    assert repos.documents.documents == {}


def test_retire(client: TestClient, repos: FakeRepo) -> None:
    doc = upload(client, "drone-policy.md", MARKDOWN).json()["document"]
    linked = FakeVerifiedAnswer([uuid.UUID(doc["id"])])
    repos.documents.verified_answers.append(linked)

    body = client.post(f"/admin/documents/{doc['id']}/retire").json()
    assert body["rechecked"] == 1
    assert (body["document"]["status"], body["document"]["chunks"]) == ("retired", 0)
    assert linked.recheck_reason == "document_retired"
    assert repos.documents.chunks.get(uuid.UUID(doc["id"])) is None
    [listed] = client.get("/admin/documents").json()["items"]
    assert (listed["status"], listed["chunks"]) == ("retired", 0)

    assert client.post(f"/admin/documents/{doc['id']}/retire").status_code == 409
    assert client.post(f"/admin/documents/{uuid.uuid4()}/retire").status_code == 404

    again = upload(client, "drone-policy.md", MARKDOWN).json()
    assert (again["outcome"], again["version"]) == ("created", 2)  # a retired slug comes back


def test_superseded_version_cant_be_retired(client: TestClient) -> None:
    v1 = upload(client, "drone-policy.md", MARKDOWN).json()["document"]["id"]
    upload(client, "drone-policy.md", MARKDOWN + b"\nMore.\n")
    assert client.post(f"/admin/documents/{v1}/retire").status_code == 409


def test_expired_documents_are_marked(client: TestClient) -> None:
    upload(
        client,
        "old.txt",
        TEXT,
        slug="old-policy",
        title="Old policy",
        effective_date="2025-01-01",
        valid_until="2025-12-31",
    )
    [listed] = client.get("/admin/documents").json()["items"]
    assert (listed["status"], listed["expired"]) == ("active", True)


def test_needs_the_admin_token(client: TestClient, repos: FakeRepo) -> None:
    del client.headers["Authorization"]
    assert client.get("/admin/documents").status_code == 401
    assert upload(client, "drone-policy.md", MARKDOWN).status_code == 401
    assert repos.documents.documents == {}
