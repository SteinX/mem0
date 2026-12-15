from inspect import isawaitable
from unittest.mock import Mock

import pytest

from mem0 import AsyncMemory, Memory
from mem0.configs.base import MemoryConfig
from mem0.configs.extraction import ExtractionCategory, ExtractionPolicy
from mem0.exceptions import LLMError, VectorStoreError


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


@pytest.mark.asyncio
async def test_delete_and_add_persists_replacement_before_deleting_obsolete(memory):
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

    call_order = []
    memory.vector_store.insert.side_effect = lambda **kwargs: call_order.append("insert")
    memory.vector_store.delete.side_effect = lambda **kwargs: call_order.append("delete")

    result = await _resolve(memory.add("Switch Mem0 server to port 38888", user_id="u1"))

    assert call_order == ["insert", "delete"]
    assert [item["event"] for item in result["results"]] == ["DELETE", "ADD"]


@pytest.mark.asyncio
async def test_delete_is_skipped_when_replacement_add_embedding_fails(memory):
    memory.custom_update_memory_prompt = "Delete superseded ports."
    existing_doc = Mock(
        id="uuid-port-old",
        payload={"data": "Mem0 server runs on port 8000", "user_id": "u1", "hash": "hash-port-old"},
    )
    memory.vector_store.search.return_value = [existing_doc]

    def embed_batch_side_effect(texts, action="add"):
        if any("Rephrased replacement" in text for text in texts):
            raise RuntimeError("batch embed unavailable")
        return [[0.1, 0.2] for _ in texts]

    def embed_side_effect(text, action="add"):
        if "Rephrased replacement" in text:
            raise RuntimeError("embed unavailable")
        return [0.1, 0.2]

    memory.embedding_model.embed_batch.side_effect = embed_batch_side_effect
    memory.embedding_model.embed.side_effect = embed_side_effect
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "New port info"}]}',
        (
            '{"memory": ['
            '{"id": "0", "text": "Mem0 server runs on port 8000", "event": "DELETE"}, '
            '{"id": "1", "text": "Rephrased replacement port 38888", "event": "ADD"}'
            "]}"
        ),
    ]

    result = await _resolve(memory.add("New port info", user_id="u1"))

    memory.vector_store.insert.assert_not_called()
    memory.vector_store.delete.assert_not_called()
    assert result["results"] == []


@pytest.mark.asyncio
async def test_delete_is_skipped_when_replacement_add_insert_fails_or_partially_fails(memory):
    memory.custom_update_memory_prompt = "Delete superseded ports."
    existing_doc = Mock(
        id="uuid-port-old",
        payload={"data": "Mem0 server runs on port 8000", "user_id": "u1", "hash": "hash-port-old"},
    )
    memory.vector_store.search.return_value = [existing_doc]

    # Full insert failure raises VectorStoreError before any DELETE runs.
    memory.vector_store.insert.side_effect = RuntimeError("store down")
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "Mem0 server runs on port 38888"}]}',
        (
            '{"memory": ['
            '{"id": "0", "text": "Mem0 server runs on port 8000", "event": "DELETE"}, '
            '{"id": "1", "text": "Mem0 server runs on port 38888", "event": "ADD"}'
            "]}"
        ),
    ]

    with pytest.raises(VectorStoreError):
        await _resolve(memory.add("Switch port to 38888", user_id="u1"))
    memory.vector_store.delete.assert_not_called()

    # Partial insert failure (one fallback insert succeeds, second raises) skips DELETEs.
    memory.vector_store.insert.reset_mock()
    memory.vector_store.delete.reset_mock()
    insert_calls = 0

    def partial_insert_side_effect(**kwargs):
        nonlocal insert_calls
        insert_calls += 1
        if insert_calls in (1, 3):
            raise RuntimeError("partial insert failure")
        return None

    memory.vector_store.insert.side_effect = partial_insert_side_effect
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "Replacement A"}, {"text": "Replacement B"}]}',
        (
            '{"memory": ['
            '{"id": "0", "text": "Mem0 server runs on port 8000", "event": "DELETE"}, '
            '{"id": "1", "text": "Replacement A", "event": "ADD"}, '
            '{"id": "2", "text": "Replacement B", "event": "ADD"}'
            "]}"
        ),
    ]

    result = await _resolve(memory.add("Replace with A and B", user_id="u1"))

    assert result["results"] == [{"id": result["results"][0]["id"], "memory": "Replacement A", "event": "ADD"}]
    memory.vector_store.delete.assert_not_called()


@pytest.mark.asyncio
async def test_update_and_add_with_identical_text_deduplicates_add(memory):
    memory.custom_update_memory_prompt = "Update existing facts cleanly."
    existing_doc = Mock(
        id="uuid-port",
        payload={"data": "Port is 8000", "user_id": "u1", "hash": "hash-port"},
    )
    memory.vector_store.search.return_value = [existing_doc]
    memory.vector_store.get.return_value = existing_doc
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "Port is 38888"}]}',
        (
            '{"memory": ['
            '{"id": "0", "text": "Port is 38888", "event": "UPDATE", "old_memory": "Port is 8000"}, '
            '{"id": "1", "text": "Port is 38888", "event": "ADD"}'
            "]}"
        ),
    ]

    result = await _resolve(memory.add("Port is 38888", user_id="u1"))

    memory.vector_store.update.assert_called_once()
    memory.vector_store.insert.assert_not_called()
    assert result["results"] == [
        {
            "id": "uuid-port",
            "memory": "Port is 38888",
            "event": "UPDATE",
            "previous_memory": "Port is 8000",
        }
    ]


@pytest.mark.asyncio
async def test_converging_updates_deduplicate_without_leaving_stale_entry(memory):
    memory.custom_update_memory_prompt = "Merge converging updates."
    doc_0 = Mock(
        id="uuid-0",
        payload={"data": "Port 8000", "user_id": "u1", "hash": "hash-0"},
    )
    doc_1 = Mock(
        id="uuid-1",
        payload={"data": "Port 8080", "user_id": "u1", "hash": "hash-1"},
    )
    memory.vector_store.search.return_value = [doc_0, doc_1]
    memory.vector_store.get.side_effect = lambda vector_id: doc_0 if vector_id == "uuid-0" else doc_1
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "Port is 38888"}]}',
        (
            '{"memory": ['
            '{"id": "0", "text": "Port is 38888", "event": "UPDATE", "old_memory": "Port 8000"}, '
            '{"id": "1", "text": "Port is 38888", "event": "UPDATE", "old_memory": "Port 8080"}'
            "]}"
        ),
    ]

    result = await _resolve(memory.add("Port is 38888", user_id="u1"))

    memory.vector_store.update.assert_called_once()
    assert memory.vector_store.update.call_args.kwargs["vector_id"] == "uuid-0"
    memory.vector_store.delete.assert_called_once_with(vector_id="uuid-1")
    memory.vector_store.insert.assert_not_called()
    assert result["results"] == [
        {
            "id": "uuid-0",
            "memory": "Port is 38888",
            "event": "UPDATE",
            "previous_memory": "Port 8000",
        },
        {
            "id": "uuid-1",
            "memory": "Port 8080",
            "event": "DELETE",
        },
    ]


@pytest.mark.asyncio
async def test_update_collapsing_onto_temporary_active_memory_promotes_survivor_to_permanent(memory):
    policy = ExtractionPolicy(
        version=6,
        categories=[
            ExtractionCategory(name="temporary", description="Short-term notes", ttl_days=2),
            ExtractionCategory(name="permanent", description="Confirmed config"),
        ],
    )
    memory.custom_update_memory_prompt = "Promote surviving temporary entries to permanent."
    doc_temp = Mock(
        id="uuid-temp",
        payload={
            "data": "Port is 38888",
            "user_id": "u1",
            "categories": ["temporary"],
            "expiration_date": "2099-12-31",
            "created_at": "2026-12-15T01:00:00+00:00",
        },
    )
    doc_old = Mock(
        id="uuid-old",
        payload={
            "data": "Port is 8000",
            "user_id": "u1",
            "categories": ["temporary"],
            "expiration_date": "2099-12-31",
            "created_at": "2026-12-15T01:00:00+00:00",
        },
    )
    memory.vector_store.search.return_value = [doc_temp, doc_old]
    memory.vector_store.get.side_effect = lambda vector_id: doc_temp if vector_id == "uuid-temp" else doc_old
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "Port is 38888", "category": "permanent"}]}',
        (
            '{"memory": ['
            '{"id": "0", "text": "Port is 38888", "event": "NONE"}, '
            '{"id": "1", "text": "Port is 38888", "category": "permanent", "event": "UPDATE", "old_memory": "Port is 8000"}'
            "]}"
        ),
    ]

    call_order = []
    memory.vector_store.update.side_effect = lambda **kwargs: call_order.append(("update", kwargs["vector_id"]))
    memory.vector_store.delete.side_effect = lambda **kwargs: call_order.append(("delete", kwargs["vector_id"]))

    result = await _resolve(memory.add("Port is 38888 permanently", user_id="u1", extraction_policy=policy))

    assert call_order == [("update", "uuid-temp"), ("delete", "uuid-old")]
    memory.vector_store.insert.assert_not_called()
    update_payload = memory.vector_store.update.call_args.kwargs["payload"]
    assert update_payload["categories"] == ["permanent"]
    assert update_payload["expiration_date"] is None
    assert [item["event"] for item in result["results"]] == ["UPDATE", "DELETE"]


@pytest.mark.asyncio
async def test_converging_updates_with_mixed_policy_metadata_preserve_permanent_classification(memory):
    policy = ExtractionPolicy(
        version=7,
        categories=[
            ExtractionCategory(name="temporary", description="Short-term notes", ttl_days=2),
            ExtractionCategory(name="permanent", description="Confirmed config"),
        ],
    )
    memory.custom_update_memory_prompt = "Merge converging updates preserving permanent policy."
    doc_0 = Mock(
        id="uuid-0",
        payload={"data": "Port 8000", "user_id": "u1", "hash": "hash-0"},
    )
    doc_1 = Mock(
        id="uuid-1",
        payload={"data": "Port 8080", "user_id": "u1", "hash": "hash-1"},
    )
    memory.vector_store.search.return_value = [doc_0, doc_1]
    memory.vector_store.get.side_effect = lambda vector_id: doc_0 if vector_id == "uuid-0" else doc_1
    memory.llm.generate_response.side_effect = [
        (
            '{"memory": ['
            '{"text": "Port is 38888", "category": "temporary"}, '
            '{"text": "Port is 38888", "category": "permanent"}'
            "]}"
        ),
        (
            '{"memory": ['
            '{"id": "0", "text": "Port is 38888", "category": "temporary", "event": "UPDATE", "old_memory": "Port 8000"}, '
            '{"id": "1", "text": "Port is 38888", "category": "permanent", "event": "UPDATE", "old_memory": "Port 8080"}'
            "]}"
        ),
    ]

    result = await _resolve(memory.add("Port is 38888 permanently", user_id="u1", extraction_policy=policy))

    memory.vector_store.update.assert_called_once()
    assert memory.vector_store.update.call_args.kwargs["vector_id"] == "uuid-0"
    update_payload = memory.vector_store.update.call_args.kwargs["payload"]
    assert update_payload["categories"] == ["permanent"]
    assert update_payload["expiration_date"] is None
    memory.vector_store.delete.assert_called_once_with(vector_id="uuid-1")
    memory.vector_store.insert.assert_not_called()
    assert [item["event"] for item in result["results"]] == ["UPDATE", "DELETE"]


@pytest.mark.asyncio
async def test_update_and_add_with_mixed_policy_metadata_promote_surviving_update(memory):
    policy = ExtractionPolicy(
        version=8,
        categories=[
            ExtractionCategory(name="temporary", description="Short-term notes", ttl_days=2),
            ExtractionCategory(name="permanent", description="Confirmed config"),
        ],
    )
    memory.custom_update_memory_prompt = "Merge update and duplicate add metadata."
    doc_0 = Mock(
        id="uuid-0",
        payload={"data": "Port 8000", "user_id": "u1", "hash": "hash-0"},
    )
    memory.vector_store.search.return_value = [doc_0]
    memory.vector_store.get.return_value = doc_0
    memory.llm.generate_response.side_effect = [
        (
            '{"memory": ['
            '{"text": "Port is 38888", "category": "temporary"}, '
            '{"text": "Port is 38888", "category": "permanent"}'
            "]}"
        ),
        (
            '{"memory": ['
            '{"id": "0", "text": "Port is 38888", "category": "temporary", "event": "UPDATE", "old_memory": "Port 8000"}, '
            '{"id": "1", "text": "Port is 38888", "category": "permanent", "event": "ADD"}'
            "]}"
        ),
    ]

    result = await _resolve(memory.add("Port is 38888 permanently", user_id="u1", extraction_policy=policy))

    memory.vector_store.update.assert_called_once()
    assert memory.vector_store.update.call_args.kwargs["vector_id"] == "uuid-0"
    update_payload = memory.vector_store.update.call_args.kwargs["payload"]
    assert update_payload["categories"] == ["permanent"]
    assert update_payload["expiration_date"] is None
    memory.vector_store.insert.assert_not_called()
    assert result["results"] == [
        {
            "id": "uuid-0",
            "memory": "Port is 38888",
            "event": "UPDATE",
            "previous_memory": "Port 8000",
        }
    ]


@pytest.mark.asyncio
async def test_duplicate_adds_collapse_while_preserving_tenant_identity_and_policy_metadata(memory):
    policy = ExtractionPolicy(
        version=9,
        categories=[
            ExtractionCategory(name="temporary", description="Short-term notes", ttl_days=2),
            ExtractionCategory(name="permanent", description="Confirmed config"),
        ],
    )
    memory.custom_update_memory_prompt = "Merge duplicate adds while preserving tenant identity."
    existing_doc = Mock(
        id="uuid-existing",
        payload={"data": "Existing unrelated fact", "user_id": "u1", "agent_id": "a1", "run_id": "r1"},
    )
    memory.vector_store.search.return_value = [existing_doc]

    # Case 1: temporary ADD first, permanent ADD second -> promoted to permanent with tenant scope preserved.
    memory.llm.generate_response.side_effect = [
        (
            '{"memory": ['
            '{"text": "Port is 38888", "category": "temporary"}, '
            '{"text": "Port is 38888", "category": "permanent"}'
            "]}"
        ),
        (
            '{"memory": ['
            '{"id": "1", "text": "Port is 38888", "category": "temporary", "event": "ADD"}, '
            '{"id": "2", "text": "Port is 38888", "category": "permanent", "event": "ADD"}'
            "]}"
        ),
    ]

    result = await _resolve(
        memory.add("Port is 38888 permanently", user_id="u1", agent_id="a1", run_id="r1", extraction_policy=policy)
    )

    memory.vector_store.insert.assert_called_once()
    payloads = memory.vector_store.insert.call_args.kwargs["payloads"]
    assert len(payloads) == 1
    assert payloads[0]["user_id"] == "u1"
    assert payloads[0]["agent_id"] == "a1"
    assert payloads[0]["run_id"] == "r1"
    assert payloads[0]["categories"] == ["permanent"]
    assert "expiration_date" not in payloads[0]
    assert [item["event"] for item in result["results"]] == ["ADD"]

    # Case 2: permanent ADD first, temporary ADD second -> keeps permanent + tenant scope without downgrading.
    memory.vector_store.insert.reset_mock()
    memory.llm.generate_response.side_effect = [
        (
            '{"memory": ['
            '{"text": "Port is 38888", "category": "permanent"}, '
            '{"text": "Port is 38888", "category": "temporary"}'
            "]}"
        ),
        (
            '{"memory": ['
            '{"id": "1", "text": "Port is 38888", "category": "permanent", "event": "ADD"}, '
            '{"id": "2", "text": "Port is 38888", "category": "temporary", "event": "ADD"}'
            "]}"
        ),
    ]

    result_reverse = await _resolve(
        memory.add("Port is 38888 permanently", user_id="u1", agent_id="a1", run_id="r1", extraction_policy=policy)
    )

    memory.vector_store.insert.assert_called_once()
    reverse_payloads = memory.vector_store.insert.call_args.kwargs["payloads"]
    assert len(reverse_payloads) == 1
    assert reverse_payloads[0]["user_id"] == "u1"
    assert reverse_payloads[0]["agent_id"] == "a1"
    assert reverse_payloads[0]["run_id"] == "r1"
    assert reverse_payloads[0]["categories"] == ["permanent"]
    assert "expiration_date" not in reverse_payloads[0]
    assert [item["event"] for item in result_reverse["results"]] == ["ADD"]


@pytest.mark.asyncio
async def test_explicit_earlier_expiration_overrides_later_active_duplicate(memory):
    memory.custom_update_memory_prompt = "Collapse duplicates while honoring explicit expiration."
    doc_later = Mock(
        id="uuid-later",
        payload={
            "data": "Port is 38888",
            "user_id": "u1",
            "expiration_date": "2099-12-31",
            "created_at": "2026-12-15T01:00:00+00:00",
        },
    )
    doc_old = Mock(
        id="uuid-old",
        payload={
            "data": "Port is 8000",
            "user_id": "u1",
            "expiration_date": "2099-12-31",
            "created_at": "2026-12-15T01:00:00+00:00",
        },
    )
    memory.vector_store.search.return_value = [doc_later, doc_old]
    memory.vector_store.get.side_effect = lambda vector_id: doc_later if vector_id == "uuid-later" else doc_old
    memory.llm.generate_response.side_effect = [
        '{"memory": [{"text": "Port is 38888"}]}',
        (
            '{"memory": ['
            '{"id": "0", "text": "Port is 38888", "event": "NONE"}, '
            '{"id": "1", "text": "Port is 38888", "event": "UPDATE", "old_memory": "Port is 8000"}'
            "]}"
        ),
    ]

    call_order = []
    memory.vector_store.update.side_effect = lambda **kwargs: call_order.append(("update", kwargs["vector_id"]))
    memory.vector_store.delete.side_effect = lambda **kwargs: call_order.append(("delete", kwargs["vector_id"]))

    result = await _resolve(memory.add("Port is 38888 until 2027-01-01", user_id="u1", expiration_date="2027-01-01"))

    assert call_order == [("update", "uuid-later"), ("delete", "uuid-old")]
    memory.vector_store.insert.assert_not_called()
    update_payload = memory.vector_store.update.call_args.kwargs["payload"]
    assert update_payload["expiration_date"] == "2027-01-01"
    assert [item["event"] for item in result["results"]] == ["UPDATE", "DELETE"]
