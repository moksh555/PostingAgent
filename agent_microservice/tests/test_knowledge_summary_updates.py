"""Post-campaign knowledge summary updates.

These nodes decide whether accepted campaign output is written back into the
user's standing S3 knowledge files. Tests patch the tool loop so Gemini and
AWS are never called.
"""

import asyncio
from datetime import datetime

import pytest

from app.errorsHandler.errors import (
    FailedToUpdateFeedbackSummary,
    FailedToUpdatePreviousSummary,
)
from app.models.AgentModels import AgentPost, AgentRunRequest, AgentSummary
from app.services import agentGraph as AG


LONG_POST = (
    "A practical launch update for operators who need clearer planning, faster "
    "execution, and reliable follow-through across every campaign touchpoint."
)


def run(coro):
    return asyncio.run(coro)


def _payload():
    return AgentRunRequest(
        userId="user-123",
        url="https://example.com/docs",
        numberOfPosts=1,
        startDate=datetime(2026, 5, 1, 9, 0),
    )


def _notes():
    return AgentSummary(
        marketingBrief="A detailed marketing brief for the campaign.",
        fileName="brief.txt",
    )


def _accepted_post(post_number: int = 1, content: str = LONG_POST) -> AgentPost:
    return AgentPost(
        content=content,
        publishDate=datetime(2026, 5, 1, 9, 0),
        platform="LinkedIn",
        postNumber=post_number,
    )


def _capture_tool_loop(monkeypatch, error: Exception | None = None):
    calls = []

    async def fake_loop(model, system_instruction, user_input, **kwargs):
        calls.append(
            {
                "model": model,
                "system_instruction": system_instruction,
                "user_input": user_input,
            }
        )
        if error is not None:
            raise error
        return None

    monkeypatch.setattr(AG, "_ainvoke_update_llm_with_tool_loop", fake_loop)
    return calls


class TestUpdateFeedbackSummary:
    def test_acceptedPostsMergeSessionFeedbackIntoKnowledge(self, monkeypatch):
        calls = _capture_tool_loop(monkeypatch)
        feedback = ["shorter, more casual", "avoid hype"]

        result = run(
            AG.updateFeedbackSummary(
                {
                    "payload": _payload(),
                    "posts": [_accepted_post()],
                    "currentFeedback": feedback,
                }
            )
        )

        assert result == {"updatedCurrentFeedback": True}
        assert len(calls) == 1
        assert calls[0]["model"] is AG.updateLLMWithTool
        assert "user-123" in calls[0]["system_instruction"]
        assert "feedback_summary.txt" in calls[0]["system_instruction"]
        assert str(feedback) in calls[0]["user_input"]

    def test_rejectedCampaignSkipsFeedbackKnowledgeUpdate(self, monkeypatch):
        calls = _capture_tool_loop(monkeypatch)

        result = run(
            AG.updateFeedbackSummary(
                {
                    "payload": _payload(),
                    "posts": [],
                    "currentFeedback": ["unused"],
                }
            )
        )

        assert result is None
        assert calls == []

    def test_toolLoopFailureIsWrapped(self, monkeypatch):
        _capture_tool_loop(monkeypatch, error=RuntimeError("s3 write failed"))

        with pytest.raises(FailedToUpdateFeedbackSummary, match="s3 write failed"):
            run(
                AG.updateFeedbackSummary(
                    {
                        "payload": _payload(),
                        "posts": [_accepted_post()],
                        "currentFeedback": ["too long"],
                    }
                )
            )

    def test_domainErrorPropagates(self, monkeypatch):
        _capture_tool_loop(
            monkeypatch,
            error=FailedToUpdateFeedbackSummary("already classified"),
        )

        with pytest.raises(FailedToUpdateFeedbackSummary, match="already classified"):
            run(
                AG.updateFeedbackSummary(
                    {
                        "payload": _payload(),
                        "posts": [_accepted_post()],
                        "currentFeedback": ["too long"],
                    }
                )
            )


class TestUpdatePreviousSummary:
    def test_acceptedPostsArchiveBriefAndPostBodies(self, monkeypatch):
        calls = _capture_tool_loop(monkeypatch)
        first = _accepted_post(1, LONG_POST)
        second = _accepted_post(
            2,
            "Second accepted post covering rollout sequencing, owner handoff, "
            "and the measurement plan for the next campaign window.",
        )

        result = run(
            AG.updatePreviousSummary(
                {
                    "payload": _payload(),
                    "notes": _notes(),
                    "posts": [first, second],
                }
            )
        )

        assert result == {"updatedPreviousSummary": True}
        assert len(calls) == 1
        assert calls[0]["model"] is AG.updateLLMWithTool
        assert "user-123" in calls[0]["system_instruction"]
        assert "previous_summary.txt" in calls[0]["system_instruction"]
        user_input = calls[0]["user_input"]
        assert "A detailed marketing brief for the campaign." in user_input
        assert "--- Post 1 ---" in user_input
        assert first.content in user_input
        assert "--- Post 2 ---" in user_input
        assert second.content in user_input

    def test_rejectedCampaignSkipsHistoryArchive(self, monkeypatch):
        calls = _capture_tool_loop(monkeypatch)

        result = run(
            AG.updatePreviousSummary(
                {
                    "payload": _payload(),
                    "notes": _notes(),
                    "posts": [],
                }
            )
        )

        assert result is None
        assert calls == []

    def test_toolLoopFailureIsWrapped(self, monkeypatch):
        _capture_tool_loop(monkeypatch, error=RuntimeError("history write failed"))

        with pytest.raises(FailedToUpdatePreviousSummary, match="history write failed"):
            run(
                AG.updatePreviousSummary(
                    {
                        "payload": _payload(),
                        "notes": _notes(),
                        "posts": [_accepted_post()],
                    }
                )
            )
