"""Request validation for campaign start payloads."""

from datetime import datetime

import pytest
from pydantic import ValidationError

from app.models.AgentModels import AgentRunRequest


def _payload(**overrides):
    data = {
        "userId": "user-123",
        "url": "https://example.com/docs",
        "numberOfPosts": 1,
        "startDate": datetime(2026, 5, 1, 9, 0),
    }
    data.update(overrides)
    return data


class TestAgentRunRequest:
    def test_acceptsBoundaryPostCounts(self):
        assert AgentRunRequest(**_payload(numberOfPosts=1)).numberOfPosts == 1
        assert AgentRunRequest(**_payload(numberOfPosts=9)).numberOfPosts == 9

    @pytest.mark.parametrize("count", [0, -1, 10])
    def test_rejectsOutOfRangePostCounts(self, count):
        with pytest.raises(ValidationError):
            AgentRunRequest(**_payload(numberOfPosts=count))

    @pytest.mark.parametrize(
        "url",
        [
            "ftp://example.com/docs",
            "example.com/docs",
            "https://",
            "not a url",
        ],
    )
    def test_rejectsInvalidUrls(self, url):
        with pytest.raises(ValidationError):
            AgentRunRequest(**_payload(url=url))

    def test_requiresUserId(self):
        payload = _payload()
        del payload["userId"]
        with pytest.raises(ValidationError):
            AgentRunRequest(**payload)

    def test_forbidsUnknownFields(self):
        with pytest.raises(ValidationError):
            AgentRunRequest(**_payload(extraField="nope"))
