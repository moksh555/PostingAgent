"""Deterministic tests for current async `app.services.agentGraph` contracts.

LLM, S3, and Postgres collaborators are patched. Node-level review tests mock
`interrupt`. End-to-end tests compile the graph with an in-memory checkpointer
and resume HITL interrupts through LangGraph.
"""

import asyncio
import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.types import Command

from app.errorsHandler.errors import (
    FailedToBuildMarketingBriefError,
    FailedToBuildPosts,
    FailedToSaveThreadIdForUser,
    NoPayloadError,
    NoUserIdError,
)
from app.models.AgentModels import (
    AgentPostGenerationInterrupt,
    AgentSummary,
    LLMPostGeneration,
)
from app.services import agentGraph as AG
from tests.conftest import LONG_POST


def run(coro):
    return asyncio.run(coro)


def _runtime(thread_id: str = "thread-123"):
    return SimpleNamespace(execution_info=SimpleNamespace(thread_id=thread_id))


# --------------------------------------------------------------------------- #
#  receiverNode                                                               #
# --------------------------------------------------------------------------- #


class TestReceiverNode:
    def test_happyPathPersistsThreadForUser(self, samplePayload, monkeypatch):
        calls = []

        class FakeRepository:
            async def saveThreadIdForUser(self, user_id, thread_id):
                calls.append((user_id, thread_id))

        async def get_fake_repository():
            return FakeRepository()

        monkeypatch.setattr(AG, "get_postgres_repository_posts", get_fake_repository)

        assert run(AG.receiverNode({"payload": samplePayload}, _runtime())) == {}
        assert calls == [("user-123", "thread-123")]

    def test_raisesWhenPayloadMissing(self):
        with pytest.raises(NoPayloadError):
            run(AG.receiverNode({}, _runtime()))

    def test_raisesWhenUserIdMissing(self, samplePayload):
        payload = samplePayload.model_copy(update={"userId": None})
        with pytest.raises(NoUserIdError):
            run(AG.receiverNode({"payload": payload}, _runtime()))

    def test_repositoryFailurePropagates(self, samplePayload, monkeypatch):
        class FakeRepository:
            async def saveThreadIdForUser(self, user_id, thread_id):
                raise FailedToSaveThreadIdForUser("db down")

        async def get_fake_repository():
            return FakeRepository()

        monkeypatch.setattr(AG, "get_postgres_repository_posts", get_fake_repository)

        with pytest.raises(FailedToSaveThreadIdForUser):
            run(AG.receiverNode({"payload": samplePayload}, _runtime()))


# --------------------------------------------------------------------------- #
#  Routers                                                                    #
# --------------------------------------------------------------------------- #


class TestRoutingGeneratePostsNode:
    def test_regenerateTruthyRoutesToRegen(self, samplePayload):
        state = {
            "regeneratePost": True,
            "payload": samplePayload,
            "currentLoopStartNumber": 0,
        }
        assert AG.routingGneratePostsNode(state) == "Regenerating_With_Feedback"

    def test_moreSlotsRemainingRoutesBackToGen(self, multiPostPayload):
        state = {
            "regeneratePost": False,
            "payload": multiPostPayload,
            "currentLoopStartNumber": 1,
        }
        assert AG.routingGneratePostsNode(state) == "Drafting_And_Reviewing_Posts"

    def test_allSlotsDoneRoutesToPersistence(self, samplePayload):
        state = {
            "regeneratePost": False,
            "payload": samplePayload,
            "currentLoopStartNumber": 1,
        }
        assert AG.routingGneratePostsNode(state) == "Saving_Data_To_Database"

    def test_noneCounterTreatedAsZero(self, samplePayload):
        state = {"regeneratePost": False, "payload": samplePayload}
        assert AG.routingGneratePostsNode(state) == "Drafting_And_Reviewing_Posts"


class TestRoutingRegeneratePostsNode:
    def test_regenerateFalsyReturnsToGen(self):
        assert (
            AG.routingReGneratePostsNode({"regeneratePost": False})
            == "Drafting_And_Reviewing_Posts"
        )

    def test_regenerateTruthyStaysInRegen(self):
        assert (
            AG.routingReGneratePostsNode({"regeneratePost": True})
            == "Regenerating_With_Feedback"
        )


# --------------------------------------------------------------------------- #
#  buildingMarketingBrief                                                     #
# --------------------------------------------------------------------------- #


class TestBuildingMarketingBrief:
    def test_happyPathReturnsNotes(self, samplePayload, monkeypatch):
        fakeSummary = AgentSummary(marketingBrief="A real brief.", fileName="t.txt")

        async def fake_loop(*_args, **_kwargs):
            return fakeSummary

        monkeypatch.setattr(AG, "_ainvoke_update_llm_with_tool_loop", fake_loop)

        result = run(AG.buildingMarketingBrief({"payload": samplePayload}))
        assert result == {"notes": fakeSummary}

    def test_emptyBriefRaises(self, samplePayload, monkeypatch):
        fakeSummary = AgentSummary(marketingBrief="", fileName="t.txt")

        async def fake_loop(*_args, **_kwargs):
            return fakeSummary

        monkeypatch.setattr(AG, "_ainvoke_update_llm_with_tool_loop", fake_loop)

        with pytest.raises(FailedToBuildMarketingBriefError):
            run(AG.buildingMarketingBrief({"payload": samplePayload}))


# --------------------------------------------------------------------------- #
#  generatingMarketingPosts                                                   #
# --------------------------------------------------------------------------- #


class TestGeneratingMarketingPosts:
    def _baseState(self, payload, notes, **overrides):
        state = {
            "payload": payload,
            "notes": notes,
            "posts": [],
            "currentLoopStartNumber": 0,
            "cacheDraft": None,
            "currentFeedback": [],
        }
        state.update(overrides)
        return state

    def test_coldPathCachesDraftWithoutCallingInterrupt(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        calls = []

        async def fake_loop(*_args, **_kwargs):
            calls.append("llm")
            return sampleDraft.model_copy()

        def fail_interrupt(_payload):
            raise AssertionError("interrupt should not run on the produce step")

        monkeypatch.setattr(AG, "_ainvoke_update_llm_with_tool_loop", fake_loop)
        monkeypatch.setattr(AG, "interrupt", fail_interrupt)

        result = run(
            AG.generatingMarketingPosts(self._baseState(samplePayload, sampleNotes))
        )

        assert calls == ["llm"]
        assert result["cacheDraft"].content == LONG_POST
        assert "posts" not in result

    def test_escapedNewlinesAreNormalizedBeforeCache(
        self, samplePayload, sampleNotes, monkeypatch
    ):
        draft = LLMPostGeneration(
            content=LONG_POST.replace(" ", "\\n", 1),
            publishDate=datetime(2026, 5, 1, 9, 0),
        )

        async def fake_loop(*_args, **_kwargs):
            return draft

        monkeypatch.setattr(AG, "_ainvoke_update_llm_with_tool_loop", fake_loop)

        result = run(
            AG.generatingMarketingPosts(self._baseState(samplePayload, sampleNotes))
        )
        assert "\\n" not in result["cacheDraft"].content
        assert "\n" in result["cacheDraft"].content

    def test_shortContentRaisesFailedToBuildPosts(
        self, samplePayload, sampleNotes, monkeypatch
    ):
        draft = LLMPostGeneration(
            content="too short", publishDate=datetime(2026, 5, 1, 9, 0)
        )

        async def fake_loop(*_args, **_kwargs):
            return draft

        monkeypatch.setattr(AG, "_ainvoke_update_llm_with_tool_loop", fake_loop)

        with pytest.raises(FailedToBuildPosts):
            run(AG.generatingMarketingPosts(self._baseState(samplePayload, sampleNotes)))

    def test_cachedDraftSkipsSecondLLMCall(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        async def fail_loop(*_args, **_kwargs):
            raise AssertionError("cached drafts must not regenerate on review replay")

        monkeypatch.setattr(AG, "_ainvoke_update_llm_with_tool_loop", fail_loop)
        monkeypatch.setattr(
            AG,
            "interrupt",
            lambda _payload: AgentPostGenerationInterrupt(actions="Accept"),
        )

        result = run(
            AG.generatingMarketingPosts(
                self._baseState(
                    samplePayload, sampleNotes, cacheDraft=sampleDraft
                )
            )
        )
        assert result["posts"][0].content == LONG_POST

    def test_acceptAppendsPostAndAdvancesSlot(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        interrupt_payloads = []

        def fake_interrupt(payload):
            interrupt_payloads.append(payload)
            return AgentPostGenerationInterrupt(actions="Accept")

        monkeypatch.setattr(AG, "interrupt", fake_interrupt)

        result = run(
            AG.generatingMarketingPosts(
                self._baseState(
                    samplePayload, sampleNotes, cacheDraft=sampleDraft
                )
            )
        )

        assert interrupt_payloads[0]["actions"] == ["Accept", "Reject", "Regenerate"]
        assert interrupt_payloads[0]["postContent"] == LONG_POST
        accepted = result["posts"][0]
        assert accepted.content == LONG_POST
        assert accepted.platform == "LinkedIn"
        assert accepted.postNumber == 1
        assert result["cacheDraft"] is None
        assert result["currentLoopStartNumber"] == 1

    def test_rejectSkipsSlotWithoutAppendingPost(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        monkeypatch.setattr(
            AG,
            "interrupt",
            lambda _payload: AgentPostGenerationInterrupt(actions="Reject"),
        )

        result = run(
            AG.generatingMarketingPosts(
                self._baseState(
                    samplePayload, sampleNotes, cacheDraft=sampleDraft
                )
            )
        )

        assert "posts" not in result
        assert result["cacheDraft"] is None
        assert result["currentLoopStartNumber"] == 1

    def test_regenerateStoresFeedbackAndRoutesAwayFromDraft(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        monkeypatch.setattr(
            AG,
            "interrupt",
            lambda _payload: AgentPostGenerationInterrupt(
                actions="Regenerate",
                postChangeDescription="shorter, more casual",
            ),
        )

        result = run(
            AG.generatingMarketingPosts(
                self._baseState(
                    samplePayload,
                    sampleNotes,
                    cacheDraft=sampleDraft,
                    currentFeedback=["earlier note"],
                )
            )
        )

        assert result["regeneratePost"] is True
        assert result["postRegenerationDescription"] == "shorter, more casual"
        assert result["postToRegenerate"] == sampleDraft
        assert result["cacheDraft"] is None
        assert result["currentLoopStartNumber"] == 1
        assert result["currentFeedback"] == ["earlier note", "shorter, more casual"]


# --------------------------------------------------------------------------- #
#  regeneratePost                                                             #
# --------------------------------------------------------------------------- #


class TestRegeneratePost:
    def _baseState(self, payload, notes, draft, **overrides):
        state = {
            "payload": payload,
            "notes": notes,
            "posts": [],
            "postToRegenerate": draft,
            "postRegenerationDescription": "make it shorter",
            "cacheDraft": None,
            "currentFeedback": ["make it shorter"],
        }
        state.update(overrides)
        return state

    def test_coldPathCachesRegeneratedDraft(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        revised = sampleDraft.model_copy(update={"content": LONG_POST + " Revised."})

        async def fake_loop(*_args, **_kwargs):
            return revised

        monkeypatch.setattr(AG, "_ainvoke_update_llm_with_tool_loop", fake_loop)

        result = run(
            AG.regeneratePost(
                self._baseState(samplePayload, sampleNotes, sampleDraft)
            )
        )
        assert result == {"cacheDraft": revised}

    def test_shortRegeneratedContentRaises(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        empty = LLMPostGeneration(
            content="nope", publishDate=datetime(2026, 5, 1, 9, 0)
        )

        async def fake_loop(*_args, **_kwargs):
            return empty

        monkeypatch.setattr(AG, "_ainvoke_update_llm_with_tool_loop", fake_loop)

        with pytest.raises(FailedToBuildPosts):
            run(
                AG.regeneratePost(
                    self._baseState(samplePayload, sampleNotes, sampleDraft)
                )
            )

    def test_acceptClearsRegenerationState(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        monkeypatch.setattr(
            AG,
            "interrupt",
            lambda _payload: AgentPostGenerationInterrupt(actions="Accept"),
        )

        result = run(
            AG.regeneratePost(
                self._baseState(
                    samplePayload,
                    sampleNotes,
                    sampleDraft,
                    cacheDraft=sampleDraft,
                )
            )
        )

        assert result["posts"][0].content == LONG_POST
        assert result["regeneratePost"] is False
        assert result["cacheDraft"] is None
        assert result["postToRegenerate"] is None

    def test_rejectClearsRegenerationWithoutAppending(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        monkeypatch.setattr(
            AG,
            "interrupt",
            lambda _payload: AgentPostGenerationInterrupt(actions="Reject"),
        )

        result = run(
            AG.regeneratePost(
                self._baseState(
                    samplePayload,
                    sampleNotes,
                    sampleDraft,
                    cacheDraft=sampleDraft,
                )
            )
        )

        assert "posts" not in result
        assert result["regeneratePost"] is False
        assert result["cacheDraft"] is None

    def test_secondRegenerateKeepsLoopOpenAndAppendsFeedback(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        monkeypatch.setattr(
            AG,
            "interrupt",
            lambda _payload: AgentPostGenerationInterrupt(
                actions="Regenerate",
                postChangeDescription="add a CTA",
            ),
        )

        result = run(
            AG.regeneratePost(
                self._baseState(
                    samplePayload,
                    sampleNotes,
                    sampleDraft,
                    cacheDraft=sampleDraft,
                    currentFeedback=["make it shorter"],
                )
            )
        )

        assert result["regeneratePost"] is True
        assert result["postRegenerationDescription"] == "add a CTA"
        assert result["currentFeedback"] == ["make it shorter", "add a CTA"]

    def test_invalidActionRaisesFailedToBuildPosts(
        self, samplePayload, sampleNotes, sampleDraft, monkeypatch
    ):
        monkeypatch.setattr(
            AG,
            "interrupt",
            lambda _payload: AgentPostGenerationInterrupt(actions="Skip"),
        )

        with pytest.raises(FailedToBuildPosts, match="Invalid action"):
            run(
                AG.regeneratePost(
                    self._baseState(
                        samplePayload,
                        sampleNotes,
                        sampleDraft,
                        cacheDraft=sampleDraft,
                    )
                )
            )


# --------------------------------------------------------------------------- #
#  End-to-end HITL through the compiled graph                                 #
# --------------------------------------------------------------------------- #


_SERDE = JsonPlusSerializer(
    allowed_msgpack_modules=[
        ("app.models.AgentModels", "AgentRunRequest"),
        ("app.models.AgentModels", "AgentSummary"),
        ("app.models.AgentModels", "LLMPostGeneration"),
        ("app.models.AgentModels", "AgentPost"),
        ("app.models.AgentModels", "AgentPostGenerationInterrupt"),
    ],
)


class TestEndToEndHitl:
    def _installFakes(self, monkeypatch, post_responses, post_calls=None):
        queue = list(post_responses)

        class FakeRepository:
            async def saveThreadIdForUser(self, user_id, thread_id):
                return None

            async def saveFinalPostDataExecuteMany(self, data):
                return {"status": "success"}

        class FakeS3:
            async def check_if_file_exists(self, bucketName, key):
                return True

            async def put_object(self, body, bucketName, key):
                return None

            async def writeSummaryToS3(self, notes, userId):
                return "https://example.test/notes"

        async def get_fake_repository():
            return FakeRepository()

        async def fake_loop(model, system_instruction, user_input, **_kwargs):
            if "Generate a marketing brief" in user_input:
                return AgentSummary(marketingBrief="brief", fileName="t.txt")
            if "Generate exactly ONE post" in user_input or "postToRegenerate" in user_input:
                if post_calls is not None:
                    post_calls.append(user_input)
                if not queue:
                    raise AssertionError("post LLM queue exhausted")
                return queue.pop(0)
            return "summary-updated"

        monkeypatch.setattr(AG, "get_postgres_repository_posts", get_fake_repository)
        monkeypatch.setattr(AG, "get_s3_connection", lambda: FakeS3())
        monkeypatch.setattr(AG, "_ainvoke_update_llm_with_tool_loop", fake_loop)
        return AG.workflow.compile(checkpointer=MemorySaver(serde=_SERDE))

    def _config(self):
        return {"configurable": {"thread_id": str(uuid.uuid4())}}

    def test_singlePostAcceptProducesFinalPost(
        self, samplePayload, sampleDraft, monkeypatch
    ):
        graph = self._installFakes(monkeypatch, [sampleDraft])
        config = self._config()

        paused = run(graph.ainvoke({"payload": samplePayload}, config=config))
        assert paused.get("__interrupt__")
        snapshot = run(graph.aget_state(config))
        assert snapshot.next == ("Drafting_And_Reviewing_Posts",)

        final = run(
            graph.ainvoke(
                Command(resume=AgentPostGenerationInterrupt(actions="Accept")),
                config=config,
            )
        )
        posts = final["posts"]
        assert len(posts) == 1
        assert posts[0].content == LONG_POST
        assert posts[0].platform == "LinkedIn"
        assert posts[0].postNumber == 1
        assert run(graph.aget_state(config)).next == ()

    def test_cacheDraftPreventsDoubleLLMCallOnResume(
        self, samplePayload, sampleDraft, monkeypatch
    ):
        calls: list[str] = []
        graph = self._installFakes(monkeypatch, [sampleDraft], post_calls=calls)
        config = self._config()

        run(graph.ainvoke({"payload": samplePayload}, config=config))
        run(
            graph.ainvoke(
                Command(resume=AgentPostGenerationInterrupt(actions="Accept")),
                config=config,
            )
        )
        assert len(calls) == 1

    def test_regenerateThenAcceptFlow(
        self, samplePayload, sampleDraft, monkeypatch
    ):
        revised = sampleDraft.model_copy(update={"content": LONG_POST + " Revised."})
        graph = self._installFakes(monkeypatch, [sampleDraft, revised])
        config = self._config()

        run(graph.ainvoke({"payload": samplePayload}, config=config))
        run(
            graph.ainvoke(
                Command(
                    resume=AgentPostGenerationInterrupt(
                        actions="Regenerate",
                        postChangeDescription="shorter, more casual",
                    )
                ),
                config=config,
            )
        )
        snapshot = run(graph.aget_state(config))
        assert snapshot.next == ("Regenerating_With_Feedback",)

        final = run(
            graph.ainvoke(
                Command(resume=AgentPostGenerationInterrupt(actions="Accept")),
                config=config,
            )
        )
        assert len(final["posts"]) == 1
        assert final["posts"][0].content == LONG_POST + " Revised."

    def test_rejectSkipsSlotAndEndsWithNoPosts(
        self, samplePayload, sampleDraft, monkeypatch
    ):
        graph = self._installFakes(monkeypatch, [sampleDraft])
        config = self._config()

        run(graph.ainvoke({"payload": samplePayload}, config=config))
        final = run(
            graph.ainvoke(
                Command(resume=AgentPostGenerationInterrupt(actions="Reject")),
                config=config,
            )
        )
        assert final.get("posts") in (None, [])
        assert run(graph.aget_state(config)).next == ()
