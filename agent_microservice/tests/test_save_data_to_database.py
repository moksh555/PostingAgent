"""Persistence mapping for completed campaigns."""

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.errorsHandler.errors import (
    FailedToSaveFinalPostData,
    FailedToWriteSummaryToS3,
)
from app.models.AgentModels import AgentPost
from app.services import agentGraph as AG
from tests.conftest import LONG_POST


def run(coro):
    return asyncio.run(coro)


def _runtime(thread_id: str = "thread-123"):
    return SimpleNamespace(execution_info=SimpleNamespace(thread_id=thread_id))


def _state(samplePayload, sampleNotes, posts):
    return {
        "payload": samplePayload,
        "notes": sampleNotes,
        "posts": posts,
    }


class TestSaveDataToDatabase:
    def test_mapsAcceptedPostsIntoInsertRows(
        self, samplePayload, sampleNotes, monkeypatch
    ):
        saved_rows = []
        written = []

        class FakeS3:
            async def writeSummaryToS3(self, notes, userId):
                written.append((notes.fileName, userId))
                return "https://example.test/notes"

        class FakeRepository:
            async def saveFinalPostDataExecuteMany(self, data):
                saved_rows.extend(data)
                return {"status": "success"}

        async def get_fake_repository():
            return FakeRepository()

        monkeypatch.setattr(AG, "get_s3_connection", lambda: FakeS3())
        monkeypatch.setattr(AG, "get_postgres_repository_posts", get_fake_repository)

        posts = [
            AgentPost(
                content=LONG_POST,
                publishDate=datetime(2026, 5, 1, 9, 0),
                platform="LinkedIn",
                postNumber=1,
            )
        ]

        assert run(
            AG.saveDataToDatabase(_state(samplePayload, sampleNotes, posts), _runtime())
        ) == {}
        assert written == [("brief.txt", "user-123")]
        assert len(saved_rows) == 1
        row = saved_rows[0]
        assert row[0] == "user-123"
        assert row[1] == "https://example.com/docs"
        assert row[2] == "LinkedIn"
        assert row[3] == LONG_POST
        assert row[4] == datetime(2026, 5, 1, 9, 0)
        assert row[5] == "thread-123"
        assert isinstance(row[6], datetime)
        assert row[7] == "https://example.test/notes"

    def test_emptyPostsStillPersistsSummaryAndEmptyBatch(
        self, samplePayload, sampleNotes, monkeypatch
    ):
        saved_rows = []

        class FakeS3:
            async def writeSummaryToS3(self, notes, userId):
                return "https://example.test/notes"

        class FakeRepository:
            async def saveFinalPostDataExecuteMany(self, data):
                saved_rows.append(list(data))
                return {"status": "success"}

        async def get_fake_repository():
            return FakeRepository()

        monkeypatch.setattr(AG, "get_s3_connection", lambda: FakeS3())
        monkeypatch.setattr(AG, "get_postgres_repository_posts", get_fake_repository)

        assert run(
            AG.saveDataToDatabase(_state(samplePayload, sampleNotes, []), _runtime())
        ) == {}
        assert saved_rows == [[]]

    def test_postgresFailureRaisesSaveError(
        self, samplePayload, sampleNotes, monkeypatch
    ):
        class FakeS3:
            async def writeSummaryToS3(self, notes, userId):
                return "https://example.test/notes"

        class FakeRepository:
            async def saveFinalPostDataExecuteMany(self, data):
                raise RuntimeError("insert failed")

        async def get_fake_repository():
            return FakeRepository()

        monkeypatch.setattr(AG, "get_s3_connection", lambda: FakeS3())
        monkeypatch.setattr(AG, "get_postgres_repository_posts", get_fake_repository)

        with pytest.raises(FailedToSaveFinalPostData, match="insert failed"):
            run(
                AG.saveDataToDatabase(
                    _state(samplePayload, sampleNotes, []), _runtime()
                )
            )

    def test_s3FailureRaisesWriteSummaryError(
        self, samplePayload, sampleNotes, monkeypatch
    ):
        class FakeS3:
            async def writeSummaryToS3(self, notes, userId):
                raise FailedToWriteSummaryToS3("bucket missing")

        monkeypatch.setattr(AG, "get_s3_connection", lambda: FakeS3())

        with pytest.raises(FailedToWriteSummaryToS3, match="bucket missing"):
            run(
                AG.saveDataToDatabase(
                    _state(samplePayload, sampleNotes, []), _runtime()
                )
            )
