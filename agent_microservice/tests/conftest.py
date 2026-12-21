"""Shared fixtures for the agent test suite.

Config defaults must be set before any app modules are imported because the
settings object and Gemini clients are created at module import time. Tests
patch graph/service collaborators, so these values are never used externally.
"""

import os

os.environ.setdefault("GEMINI_API_KEY", "test-key-unused-because-we-mock")
os.environ.setdefault("PORT", "8000")
os.environ.setdefault("POSTGRES_DB_URI", "postgresql://user:pass@localhost:5432/test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test-access-key")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test-secret-key")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_BUCKET_NAME", "test-bucket")

from datetime import datetime

import pytest


LONG_POST = (
    "A practical launch update for operators who need clearer planning, faster "
    "execution, and reliable follow-through across every campaign touchpoint."
)


@pytest.fixture
def samplePayload():
    from app.models.AgentModels import AgentRunRequest

    return AgentRunRequest(
        userId="user-123",
        url="https://example.com/docs",
        numberOfPosts=1,
        startDate=datetime(2026, 5, 1, 9, 0),
    )


@pytest.fixture
def multiPostPayload():
    from app.models.AgentModels import AgentRunRequest

    return AgentRunRequest(
        userId="user-123",
        url="https://example.com/docs",
        numberOfPosts=3,
        startDate=datetime(2026, 5, 1, 9, 0),
    )


@pytest.fixture
def sampleNotes():
    from app.models.AgentModels import AgentSummary

    return AgentSummary(
        marketingBrief="A detailed marketing brief for the campaign.",
        fileName="brief.txt",
    )


@pytest.fixture
def sampleDraft():
    from app.models.AgentModels import LLMPostGeneration

    return LLMPostGeneration(
        content=LONG_POST,
        publishDate=datetime(2026, 5, 1, 9, 0),
    )
