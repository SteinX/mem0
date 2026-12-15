from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

DEFAULT_LLM_TEMPERATURE = 0.0
DISABLED_PROMPT_SENTINELS = frozenset({"off", "none", "disabled"})

DEFAULT_CUSTOM_INSTRUCTIONS = """You are a precision long-term memory extractor for a software engineering and personal assistant.
These custom instructions take highest priority over any default bias toward exhaustive extraction (do NOT extract when in doubt).
Extract ONLY durable, high-value facts from BOTH user and assistant messages (extract from assistant messages when the assistant confirms concrete technical conclusions, root causes, fixes, configurations, or decisions).

STRICT RULES:
1. ALWAYS preserve explicit dates, timestamps, schedules, and version numbers inside each extracted memory. Ground relative dates against Observation Date.
2. Capture durable user preferences, project architecture, endpoints/ports, operational constraints, and verified assistant technical conclusions.
3. STRICTLY FILTER OUT transient process noise: do NOT extract casual greetings, acknowledgments ("brb", "thanks", "ok", "好的", "好了"), intermediate step-by-step progress ("11/21 done", "phone unlocked", "step 2/5"), temporary build/test/import/connection error stack traces, git status or tmp.log chatter, npm deprecation warnings, or retry logs.
4. For explicitly rejected or abandoned ideas, record only the concise negative constraint if durable, never as an adopted technology or active plan.
5. When a task, configuration, or decision reaches a new or final state, record the authoritative current state concisely rather than preserving transient intermediate steps.
6. If a conversation chunk contains ONLY transient progress, chatter, or noise, return {"memory": []}. Keep the required JSON output schema with the top-level "memory" key."""

DEFAULT_CUSTOM_UPDATE_MEMORY_PROMPT = """You are a strict long-term memory reconciliation manager controlling a memory store.
Compare the newly retrieved facts against the existing memories and choose one operation per entry: ADD, UPDATE, DELETE, or NONE.

STRICT RECONCILIATION RULES:
1. **Replace or remove superseded state (MANDATORY)**: Whenever a new fact shows that a task, setup, authorization, migration, port, configuration, schedule, or plan has been COMPLETED, CHANGED, REPLACED, or ABANDONED, you MUST either:
   - `UPDATE` the existing obsolete entry (such as "not yet completed", "pending", "in progress", "TODO", old port, old host/path, or old plan) in place using its exact existing `id` so it reflects only the final authoritative state, OR
   - `DELETE` the obsolete existing entry (using its exact existing `id`) if another entry already holds the final state or if the item is cancelled/invalidated.
   NEVER leave stale intermediate/pending/old-config memories coexisting alongside the completed or replacement state.
2. **Collapse overlapping progress**: If multiple existing memories describe overlapping intermediate progress or duplicate wording for the same task/config, `UPDATE` one entry to the consolidated authoritative state and `DELETE` the redundant stale entries.
3. **Preserve exact anchors**: When updating a memory, preserve explicit dates, timestamps, schedules, version numbers, ports, and technical identifiers from the authoritative facts.
4. **Update vs None**:
   - Use `UPDATE` (with the exact existing `id` and `old_memory`) when the new fact refines, corrects, completes, or changes an existing memory.
   - Use `NONE` when the existing memory already captures the same information with equal or better detail and is not contradicted.
5. **Add only genuinely new durable facts**: Use `ADD` with a new sequential `id` ONLY for durable facts not already represented by an existing or updated memory. Never `ADD` a duplicate of an `UPDATE`d memory or a transient progress note.
6. **ID integrity**: For `UPDATE`, `DELETE`, and `NONE`, always reuse the exact input `id` from the existing memory list. Never invent IDs for existing memories."""


@dataclass(frozen=True)
class ServerTuning:
    """Resolved server extraction/reconciliation defaults and explicit runtime overrides."""

    temperature: float
    custom_instructions: Optional[str]
    custom_update_memory_prompt: Optional[str]
    explicit_overrides: Dict[str, Any]


def resolve_llm_temperature(environ: Mapping[str, str] | None = None) -> tuple[float, bool]:
    """Resolve `MEM0_LLM_TEMPERATURE` with range validation (`0.0 <= t <= 2.0`)."""
    env = os.environ if environ is None else environ
    raw = env.get("MEM0_LLM_TEMPERATURE")
    if raw is None or not raw.strip():
        return DEFAULT_LLM_TEMPERATURE, False
    try:
        value = float(raw.strip())
    except ValueError:
        logging.warning("Invalid MEM0_LLM_TEMPERATURE=%r; using default %.1f", raw, DEFAULT_LLM_TEMPERATURE)
        return DEFAULT_LLM_TEMPERATURE, False
    if not math.isfinite(value) or value < 0.0 or value > 2.0:
        logging.warning(
            "MEM0_LLM_TEMPERATURE=%r must be between 0.0 and 2.0; using default %.1f",
            raw,
            DEFAULT_LLM_TEMPERATURE,
        )
        return DEFAULT_LLM_TEMPERATURE, False
    return value, True


def resolve_prompt_setting(
    *,
    file_env_vars: tuple[str, ...],
    value_env_vars: tuple[str, ...],
    default: str,
    environ: Mapping[str, str] | None = None,
) -> tuple[Optional[str], bool]:
    """Resolve a prompt from read-only file env vars, inline env vars, or built-in default."""
    env = os.environ if environ is None else environ

    for env_var in file_env_vars:
        raw_path = env.get(env_var)
        if raw_path is None or not raw_path.strip():
            continue
        file_path = raw_path.strip()
        try:
            content = Path(file_path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            logging.warning("Failed to read %s=%r (%s); falling back", env_var, file_path, exc)
            continue
        if not content:
            continue
        if content.lower() in DISABLED_PROMPT_SENTINELS:
            return None, True
        return content, True

    for env_var in value_env_vars:
        raw_value = env.get(env_var)
        if raw_value is None:
            continue
        content = raw_value.strip()
        if not content:
            continue
        if content.lower() in DISABLED_PROMPT_SENTINELS:
            return None, True
        return content, True

    return default, False


def resolve_server_tuning(environ: Mapping[str, str] | None = None) -> ServerTuning:
    """Resolve server prompt/temperature defaults and explicit env/file overrides."""
    temperature, temp_explicit = resolve_llm_temperature(environ)
    custom_instructions, instructions_explicit = resolve_prompt_setting(
        file_env_vars=("MEM0_CUSTOM_INSTRUCTIONS_FILE", "MEM0_CUSTOM_FACT_EXTRACTION_PROMPT_FILE"),
        value_env_vars=("MEM0_CUSTOM_INSTRUCTIONS", "MEM0_CUSTOM_FACT_EXTRACTION_PROMPT"),
        default=DEFAULT_CUSTOM_INSTRUCTIONS,
        environ=environ,
    )
    custom_update_memory_prompt, update_prompt_explicit = resolve_prompt_setting(
        file_env_vars=("MEM0_CUSTOM_UPDATE_MEMORY_PROMPT_FILE",),
        value_env_vars=("MEM0_CUSTOM_UPDATE_MEMORY_PROMPT",),
        default=DEFAULT_CUSTOM_UPDATE_MEMORY_PROMPT,
        environ=environ,
    )

    explicit_overrides: Dict[str, Any] = {}
    if temp_explicit:
        explicit_overrides["llm"] = {"config": {"temperature": temperature}}
    if instructions_explicit:
        explicit_overrides["custom_instructions"] = custom_instructions
    if update_prompt_explicit:
        explicit_overrides["custom_update_memory_prompt"] = custom_update_memory_prompt

    return ServerTuning(
        temperature=temperature,
        custom_instructions=custom_instructions,
        custom_update_memory_prompt=custom_update_memory_prompt,
        explicit_overrides=explicit_overrides,
    )
