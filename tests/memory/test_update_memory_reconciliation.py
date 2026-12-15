from inspect import isawaitable
from unittest.mock import Mock

import pytest

from mem0 import AsyncMemory, Memory
from mem0.configs.base import MemoryConfig
from mem0.configs.extraction import ExtractionCategory, ExtractionPolicy
from mem0.exceptions import LLMError


async def _resolve(value):
    return await value if isawaitable(value) else value


def test_memory_config_supports_update_prompt_and_legacy_extraction_alias():
    default_cfg = MemoryConfig()
    assert default_cfg.custom_update_memory_prompt is None

    legacy_cfg = MemoryConfig(custom_fact_extraction_prompt="legacy extractor")
    assert legacy_cfg.custom_instructions == "legacy extractor"

    explicit_cfg = MemoryConfig(
        custom_instructions="explicit extractor",
        custom_fact_extraction_prompt="legacy extractor",
        custom_update_memory_prompt="reconcile prompt",
    )
    assert explicit_cfg.custom_instructions == "explicit extractor"
    assert explicit_cfg.custom_update_memory_prompt == "reconcile prompt"


@pytest.fixture(params=[Memory, AsyncMemory])
def memory(request, mocker, tmp_path):
    embedder = mocker.MagicMock()
    embedder.embed.return_value = [0.1, 0.2]
    embedder.embed_batch.side_effect = lambda texts, action="add": [[0.1, 0.2] for _ in texts]
    store = mocker.MagicMock()
    store.search.return_value = []
    llm = mocker.MagicMock()
    mocker.patch("mem0.utils.factory.EmbedderFactory.create", return_value=embedder)
    mocker.patch("mem0.utils.factory.VectorStoreFactory.create", return_value=store)
    mocker.patch("mem0.utils.factory.LlmFactory.create", return_value=llm)
    mocker.patch("mem0.memory.main.extract_entities_batch", return_value=[])
    mocker.patch("mem0.memory.main.capture_event")
    return request.param(MemoryConfig(history_db_path=str(tmp_path / "history.db")))


@pytest.mark.asyncio
async def test_default_without_update_prompt_stays_single_pass_add_only(memory):
    existing_doc = Mock(id="uuid-old", payload={"data": "Old fact", "user_id": "u1", "hash": "old-hash"})
    memory.vector_store.search.return_value = [existing_doc]
    memory.llm.generate_response.return_value = '{"memory": [{"text": "New durable fact"}]}'

    result = await _resolve(memory.add("New durable fact", user_id="u1"))

    assert memory.llm.generate_response.call_count == 1
    assert memory.vector_store.search.call_count == 1
    memory.vector_store.update.assert_not_called()
    memory.vector_store.delete.assert_not_called()
    memory.vector_store.insert.assert_called_once()
    assert [item["event"] for item in result["results"]] == ["ADD"]
    assert result["results"][0]["memory"] == "New durable fact"


@pytest.mark.asyncio
async def test_update_action_replaces_obsolete_pending_memory(memory):
    memory.custom_update_memory_prompt = "Replace stale pending entries."
    existing_doc = Mock(
        id="uuid-pending",
        payload={
            "data": "iPhone 信任授权尚未完成",
            "user_id": "u1",
            "hash": "hash-pending",
            "created_at": "2026-12-15T01:00:00+00:00",
        },
    )
    memory.vector_store.search.return_value = [existing_doc]
    memory.vector_store.get.return_value = existing_doc
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "iPhone 信任授权已完成"}]}',
        (
            '{"memory": [{"id": "0", "text": "iPhone 信任授权已完成", '
            '"event": "UPDATE", "old_memory": "iPhone 信任授权尚未完成"}]}'
        ),
    ]

    result = await _resolve(memory.add("iPhone 信任授权已完成", user_id="u1"))

    assert memory.llm.generate_response.call_count == 2
    stage2_prompt = memory.llm.generate_response.call_args_list[1].kwargs["messages"][0]["content"]
    assert "Replace stale pending entries." in stage2_prompt
    assert "iPhone 信任授权尚未完成" in stage2_prompt
    memory.vector_store.update.assert_called_once()
    assert memory.vector_store.update.call_args.kwargs["vector_id"] == "uuid-pending"
    assert memory.vector_store.update.call_args.kwargs["payload"]["data"] == "iPhone 信任授权已完成"
    memory.vector_store.insert.assert_not_called()
    assert result["results"] == [
        {
            "id": "uuid-pending",
            "memory": "iPhone 信任授权已完成",
            "event": "UPDATE",
            "previous_memory": "iPhone 信任授权尚未完成",
        }
    ]


@pytest.mark.asyncio
async def test_delete_and_add_replaces_obsolete_memory(memory):
    memory.custom_update_memory_prompt = "Delete superseded ports."
    existing_doc = Mock(
        id="uuid-port-old",
        payload={"data": "Mem0 server runs on port 8000", "user_id": "u1", "hash": "hash-port-old"},
    )
    memory.vector_store.search.return_value = [existing_doc]
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "Mem0 server runs on port 38888"}]}',
        (
            '{"memory": ['
            '{"id": "0", "text": "Mem0 server runs on port 8000", "event": "DELETE"}, '
            '{"id": "1", "text": "Mem0 server runs on port 38888", "event": "ADD"}'
            "]}"
        ),
    ]

    result = await _resolve(memory.add("Switch Mem0 server to port 38888", user_id="u1"))

    memory.vector_store.delete.assert_called_once_with(vector_id="uuid-port-old")
    memory.vector_store.insert.assert_called_once()
    payload = memory.vector_store.insert.call_args.kwargs["payloads"][0]
    assert payload["data"] == "Mem0 server runs on port 38888"
    assert result["results"][0] == {
        "id": "uuid-port-old",
        "memory": "Mem0 server runs on port 8000",
        "event": "DELETE",
    }
    assert result["results"][1]["event"] == "ADD"
    assert result["results"][1]["memory"] == "Mem0 server runs on port 38888"


@pytest.mark.asyncio
async def test_none_action_leaves_existing_memory_untouched(memory):
    memory.custom_update_memory_prompt = "Skip duplicates."
    existing_doc = Mock(
        id="uuid-same",
        payload={"data": "User prefers concise TypeScript examples", "user_id": "u1", "hash": "hash-same"},
    )
    memory.vector_store.search.return_value = [existing_doc]
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "User prefers concise TypeScript examples"}]}',
        '{"memory": [{"id": "0", "text": "User prefers concise TypeScript examples", "event": "NONE"}]}',
    ]

    result = await _resolve(memory.add("Keep TypeScript examples concise", user_id="u1"))

    assert result["results"] == []
    memory.vector_store.insert.assert_not_called()
    memory.vector_store.update.assert_not_called()
    memory.vector_store.delete.assert_not_called()


@pytest.mark.asyncio
async def test_unknown_ids_in_update_or_delete_are_skipped_safely(memory):
    memory.custom_update_memory_prompt = "Strict IDs only."
    existing_doc = Mock(id="uuid-0", payload={"data": "Existing entry", "user_id": "u1", "hash": "h0"})
    memory.vector_store.search.return_value = [existing_doc]
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "Updated entry"}]}',
        (
            '{"memory": ['
            '{"id": "99", "text": "Hallucinated update", "event": "UPDATE"}, '
            '{"id": "98", "text": "Hallucinated delete", "event": "DELETE"}'
            "]}"
        ),
    ]

    result = await _resolve(memory.add("Update entry", user_id="u1"))

    assert result["results"] == []
    memory.vector_store.insert.assert_not_called()
    memory.vector_store.update.assert_not_called()
    memory.vector_store.delete.assert_not_called()


@pytest.mark.asyncio
async def test_empty_extraction_skips_stage2_llm_call(memory):
    memory.custom_update_memory_prompt = "Reconcile facts."
    memory.vector_store.search.return_value = [Mock(id="uuid-0", payload={"data": "Existing", "user_id": "u1"})]
    memory.llm.generate_response.return_value = '{"memory": []}'

    result = await _resolve(memory.add("ok thanks", user_id="u1"))

    assert result["results"] == []
    assert memory.llm.generate_response.call_count == 1


@pytest.mark.asyncio
async def test_empty_existing_store_skips_stage2_llm_call_and_adds_directly(memory):
    memory.custom_update_memory_prompt = "Reconcile facts."
    memory.vector_store.search.return_value = []
    memory.llm.generate_response.return_value = '{"memory": [{"text": "Project uses PostgreSQL 17"}]}'

    result = await _resolve(memory.add("Project uses PostgreSQL 17", user_id="u1"))

    assert memory.llm.generate_response.call_count == 1
    memory.vector_store.insert.assert_called_once()
    assert len(result["results"]) == 1
    assert result["results"][0]["event"] == "ADD"
    assert result["results"][0]["memory"] == "Project uses PostgreSQL 17"


@pytest.mark.asyncio
async def test_stage2_provider_error_raises_llm_error(memory):
    memory.custom_update_memory_prompt = "Reconcile facts."
    memory.vector_store.search.return_value = [Mock(id="uuid-0", payload={"data": "Old fact", "user_id": "u1"})]
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "Updated fact"}]}',
        RuntimeError("503 upstream failure"),
    ]

    with pytest.raises(LLMError, match="LLM memory update reconciliation failed"):
        await _resolve(memory.add("Updated fact", user_id="u1"))

    memory.vector_store.insert.assert_not_called()
    memory.vector_store.update.assert_not_called()
    memory.vector_store.delete.assert_not_called()


@pytest.mark.asyncio
async def test_extraction_policy_validates_before_stage2_and_persists_on_update(memory):
    policy = ExtractionPolicy(
        version=2,
        categories=[ExtractionCategory(name="alpha", description="Durable architecture decisions")],
    )
    memory.custom_update_memory_prompt = "Reconcile decisions."
    existing_doc = Mock(
        id="uuid-arch",
        payload={"data": "Architecture uses REST", "user_id": "u1", "hash": "hash-arch"},
    )
    memory.vector_store.search.return_value = [existing_doc]
    memory.vector_store.get.return_value = existing_doc

    memory.llm.generate_response.return_value = '{"memory": [{"text": "Invalid", "category": "foreign"}]}'
    with pytest.raises(LLMError):
        await _resolve(memory.add("Invalid", user_id="u1", extraction_policy=policy))
    assert memory.llm.generate_response.call_count == 1

    memory.llm.generate_response.reset_mock()
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "Architecture uses FastAPI REST + pgvector", "category": "alpha"}]}',
        (
            '{"memory": [{"id": "0", "text": "Architecture uses FastAPI REST + pgvector", '
            '"event": "UPDATE", "old_memory": "Architecture uses REST"}]}'
        ),
    ]

    result = await _resolve(
        memory.add("Switch architecture to FastAPI REST + pgvector", user_id="u1", extraction_policy=policy)
    )

    assert len(result["results"]) == 1
    assert result["results"][0]["event"] == "UPDATE"
    payload = memory.vector_store.update.call_args.kwargs["payload"]
    assert payload["categories"] == ["alpha"]
    assert payload["extraction_policy_version"] == 2
    assert payload["expiration_date"] is None


@pytest.mark.asyncio
async def test_reconciliation_preserves_per_fact_classification_when_rephrased(memory):
    policy = ExtractionPolicy(
        version=4,
        categories=[
            ExtractionCategory(name="temporary", description="Short-term tasks", ttl_days=2),
            ExtractionCategory(name="permanent", description="Durable preferences"),
        ],
    )
    memory.custom_update_memory_prompt = "Reconcile multi-category facts."
    existing_doc = Mock(
        id="uuid-pg16",
        payload={"data": "User prefers PostgreSQL 16", "user_id": "u1", "hash": "hash-pg16"},
    )
    memory.vector_store.search.return_value = [existing_doc]
    memory.vector_store.get.return_value = existing_doc
    memory.llm.generate_response.side_effect = [
        (
            '{"memory": ['
            '{"text": "Temporary task: renew SSL cert this week", "category": "temporary"}, '
            '{"text": "User prefers PostgreSQL 17", "category": "permanent"}'
            "]}"
        ),
        (
            '{"memory": ['
            '{"id": "0", "text": "User prefers PostgreSQL 17 for all services", '
            '"event": "UPDATE", "old_memory": "User prefers PostgreSQL 16"}, '
            '{"id": "1", "text": "Renew SSL cert before Friday", "event": "ADD"}'
            "]}"
        ),
    ]

    result = await _resolve(
        memory.add("Renew SSL cert this week and switch preference to PostgreSQL 17", user_id="u1", extraction_policy=policy)
    )

    assert len(result["results"]) == 2
    stage2_prompt = memory.llm.generate_response.call_args_list[1].kwargs["messages"][0]["content"]
    assert '"category": "temporary"' in stage2_prompt
    assert '"category": "permanent"' in stage2_prompt

    update_payload = memory.vector_store.update.call_args.kwargs["payload"]
    assert update_payload["categories"] == ["permanent"]
    assert update_payload["expiration_date"] is None

    insert_payload = memory.vector_store.insert.call_args.kwargs["payloads"][0]
    assert insert_payload["categories"] == ["temporary"]
    assert isinstance(insert_payload["expiration_date"], str)

    # Explicit category from Stage-2 wins even when text is completely rewritten; bad category aborts before mutation.
    memory.vector_store.update.reset_mock()
    memory.vector_store.insert.reset_mock()
    memory.llm.generate_response.side_effect = [
        (
            '{"memory": ['
            '{"text": "Temporary task: renew SSL cert this week", "category": "temporary"}, '
            '{"text": "User prefers PostgreSQL 17", "category": "permanent"}'
            "]}"
        ),
        (
            '{"memory": ['
            '{"id": "0", "text": "Primary relational datastore standardized on PG17", '
            '"category": "permanent", "event": "UPDATE", "old_memory": "User prefers PostgreSQL 16"}'
            "]}"
        ),
    ]
    await _resolve(memory.add("Standardized on PG17", user_id="u1", extraction_policy=policy))
    assert memory.vector_store.update.call_args.kwargs["payload"]["categories"] == ["permanent"]
    assert memory.vector_store.update.call_args.kwargs["payload"]["expiration_date"] is None

    memory.vector_store.update.reset_mock()
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "User prefers PostgreSQL 17", "category": "permanent"}]}',
        '{"memory": [{"id": "0", "text": "PG17", "category": "bogus", "event": "UPDATE"}]}',
    ]
    with pytest.raises(LLMError):
        await _resolve(memory.add("Standardized on PG17", user_id="u1", extraction_policy=policy))
    memory.vector_store.update.assert_not_called()
    memory.vector_store.insert.assert_not_called()


@pytest.mark.asyncio
async def test_update_into_permanent_category_clears_obsolete_expiration(memory):
    policy = ExtractionPolicy(
        version=5,
        categories=[
            ExtractionCategory(name="temporary", description="Short-term trials", ttl_days=2),
            ExtractionCategory(name="permanent", description="Confirmed architecture"),
        ],
    )
    memory.custom_update_memory_prompt = "Promote confirmed trials to permanent."
    existing_doc = Mock(
        id="uuid-trial",
        payload={
            "data": "Trialing FastAPI + pgvector for two days",
            "user_id": "u1",
            "hash": "hash-trial",
            "categories": ["temporary"],
            "expiration_date": "2026-12-20",
            "created_at": "2026-12-15T01:00:00+00:00",
        },
    )
    memory.vector_store.search.return_value = [existing_doc]
    memory.vector_store.get.return_value = existing_doc
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "User permanently adopted FastAPI + pgvector", "category": "permanent"}]}',
        (
            '{"memory": [{"id": "0", "text": "User permanently adopted FastAPI + pgvector", '
            '"event": "UPDATE", "old_memory": "Trialing FastAPI + pgvector for two days"}]}'
        ),
    ]

    result = await _resolve(memory.add("FastAPI + pgvector is now permanent", user_id="u1", extraction_policy=policy))

    assert len(result["results"]) == 1
    assert result["results"][0]["event"] == "UPDATE"
    payload = memory.vector_store.update.call_args.kwargs["payload"]
    assert payload["categories"] == ["permanent"]
    assert payload["expiration_date"] is None
