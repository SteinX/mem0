"""Unit and contract tests for Round 2 server tuning and external overrides."""

import importlib
import json
import logging
import os
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = str(REPO_ROOT / "server")
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tuning  # noqa: E402


def test_default_server_tuning_enables_round2_prompts_and_zero_temperature():
    resolved = tuning.resolve_server_tuning({})

    assert resolved.temperature == 0.0
    assert resolved.explicit_overrides == {}

    instructions = resolved.custom_instructions
    assert instructions is not None
    assert "BOTH user and assistant" in instructions
    assert "dates, timestamps, schedules, and version numbers" in instructions
    assert "stack traces" in instructions
    assert '{"memory": []}' in instructions
    assert '{"facts": []}' not in instructions

    update_prompt = resolved.custom_update_memory_prompt
    assert update_prompt is not None
    assert "UPDATE" in update_prompt
    assert "DELETE" in update_prompt
    assert "NEVER leave stale intermediate/pending/old-config memories coexisting" in update_prompt


@pytest.mark.parametrize("raw_value, expected", [("0.3", 0.3), ("0", 0.0), ("1.5", 1.5), ("2.0", 2.0)])
def test_resolve_llm_temperature_accepts_valid_overrides(raw_value: str, expected: float):
    value, is_explicit = tuning.resolve_llm_temperature({"MEM0_LLM_TEMPERATURE": raw_value})
    assert value == pytest.approx(expected)
    assert is_explicit is True


@pytest.mark.parametrize("bad_value", ["abc", "-0.1", "2.1", "nan", "inf"])
def test_resolve_llm_temperature_rejects_invalid_values(bad_value: str, caplog):
    with caplog.at_level(logging.WARNING):
        value, is_explicit = tuning.resolve_llm_temperature({"MEM0_LLM_TEMPERATURE": bad_value})
    assert value == 0.0
    assert is_explicit is False
    assert "MEM0_LLM_TEMPERATURE" in caplog.text


def test_prompt_overrides_support_files_inline_env_aliases_and_sentinels(tmp_path: Path, caplog):
    custom_file = tmp_path / "custom_instructions.txt"
    custom_file.write_text("  File extraction prompt  \n", encoding="utf-8")

    # File override takes precedence over inline env var.
    resolved = tuning.resolve_server_tuning(
        {
            "MEM0_CUSTOM_INSTRUCTIONS_FILE": str(custom_file),
            "MEM0_CUSTOM_INSTRUCTIONS": "Inline extraction prompt",
        }
    )
    assert resolved.custom_instructions == "File extraction prompt"
    assert resolved.explicit_overrides == {"custom_instructions": "File extraction prompt"}

    # Empty file (e.g. /dev/null placeholder) falls through to inline env var.
    empty_file = tmp_path / "empty.txt"
    empty_file.write_text("   \n", encoding="utf-8")
    resolved_empty_file = tuning.resolve_server_tuning(
        {
            "MEM0_CUSTOM_INSTRUCTIONS_FILE": str(empty_file),
            "MEM0_CUSTOM_FACT_EXTRACTION_PROMPT": "Legacy inline alias",
            "MEM0_CUSTOM_UPDATE_MEMORY_PROMPT": "Inline update prompt",
            "MEM0_LLM_TEMPERATURE": "0.15",
        }
    )
    assert resolved_empty_file.custom_instructions == "Legacy inline alias"
    assert resolved_empty_file.custom_update_memory_prompt == "Inline update prompt"
    assert resolved_empty_file.temperature == pytest.approx(0.15)
    assert resolved_empty_file.explicit_overrides == {
        "llm": {"config": {"temperature": 0.15}},
        "custom_instructions": "Legacy inline alias",
        "custom_update_memory_prompt": "Inline update prompt",
    }

    # Missing file warns and falls back to inline / default.
    with caplog.at_level(logging.WARNING):
        resolved_missing = tuning.resolve_server_tuning(
            {"MEM0_CUSTOM_UPDATE_MEMORY_PROMPT_FILE": str(tmp_path / "missing.txt")}
        )
    assert resolved_missing.custom_update_memory_prompt == tuning.DEFAULT_CUSTOM_UPDATE_MEMORY_PROMPT
    assert resolved_missing.explicit_overrides == {}
    assert "MEM0_CUSTOM_UPDATE_MEMORY_PROMPT_FILE" in caplog.text

    # Sentinel disables prompt explicitly while keeping explicit_overrides set to None.
    disabled_file = tmp_path / "disabled.txt"
    disabled_file.write_text("OFF\n", encoding="utf-8")
    resolved_disabled = tuning.resolve_server_tuning(
        {
            "MEM0_CUSTOM_INSTRUCTIONS": "disabled",
            "MEM0_CUSTOM_UPDATE_MEMORY_PROMPT_FILE": str(disabled_file),
        }
    )
    assert resolved_disabled.custom_instructions is None
    assert resolved_disabled.custom_update_memory_prompt is None
    assert resolved_disabled.explicit_overrides == {
        "custom_instructions": None,
        "custom_update_memory_prompt": None,
    }


def test_server_state_layers_runtime_overrides_over_db_overrides_without_clobbering_models(tmp_path: Path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import db as server_db
    import models as server_models
    import server_state

    engine = create_engine(f"sqlite:///{tmp_path / 'settings.db'}")
    server_db.Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    with session_factory() as session:
        session.add(
            server_models.Settings(
                key="config_overrides",
                value=json.dumps(
                    {
                        "llm": {"config": {"model": "gpt-5.6-luna", "temperature": 0.2}},
                        "embedder": {"provider": "openai", "config": {"model": "bge-m3"}},
                        "custom_instructions": "Persisted DB instructions",
                    }
                ),
            )
        )
        session.commit()

    prompt_file = tmp_path / "override_instructions.txt"
    prompt_file.write_text("Mounted RO instructions", encoding="utf-8")

    server_tuning = tuning.resolve_server_tuning(
        {
            "MEM0_LLM_TEMPERATURE": "0.0",
            "MEM0_CUSTOM_INSTRUCTIONS_FILE": str(prompt_file),
        }
    )
    default_config = {
        "version": "v1.1",
        "llm": {"provider": "openai", "config": {"model": "gpt-5-mini", "temperature": server_tuning.temperature}},
        "embedder": {"provider": "openai", "config": {"model": "text-embedding-3-small"}},
        "custom_instructions": server_tuning.custom_instructions,
        "custom_update_memory_prompt": server_tuning.custom_update_memory_prompt,
    }

    previous_factory = server_state._session_factory
    with patch.object(server_state, "Memory") as mock_memory_cls:
        server_state.set_session_factory(session_factory)
        server_state.set_runtime_overrides(server_tuning.explicit_overrides)
        try:
            server_state.initialize_state(default_config)
            applied = mock_memory_cls.from_config.call_args.args[0]
            # Explicit env/file overrides win over stale DB overrides...
            assert applied["llm"]["config"]["temperature"] == 0.0
            assert applied["custom_instructions"] == "Mounted RO instructions"
            # ...while DB model/embedder overrides and built-in default update prompt stay intact.
            assert applied["llm"]["config"]["model"] == "gpt-5.6-luna"
            assert applied["embedder"]["config"]["model"] == "bge-m3"
            assert applied["custom_update_memory_prompt"] == tuning.DEFAULT_CUSTOM_UPDATE_MEMORY_PROMPT

            # When no explicit prompt env/file is set, DB custom_instructions is preserved
            # alongside built-in default custom_update_memory_prompt.
            no_explicit = tuning.resolve_server_tuning({})
            server_state.set_runtime_overrides(no_explicit.explicit_overrides)
            server_state.initialize_state(default_config)
            applied_without_override = mock_memory_cls.from_config.call_args.args[0]
            assert applied_without_override["custom_instructions"] == "Persisted DB instructions"
            assert (
                applied_without_override["custom_update_memory_prompt"]
                == tuning.DEFAULT_CUSTOM_UPDATE_MEMORY_PROMPT
            )
        finally:
            server_state.set_runtime_overrides(None)
            server_state.set_session_factory(previous_factory)


def test_server_main_loads_round2_defaults_into_memory_from_config():
    mock_instance = MagicMock()
    env = {
        "AUTH_DISABLED": "true",
        "JWT_SECRET": "test-only-jwt-secret",
        "OPENAI_API_KEY": "fake-key",
        "ADMIN_API_KEY": "",
    }
    clean_keys = (
        "MEM0_LLM_TEMPERATURE",
        "MEM0_CUSTOM_INSTRUCTIONS",
        "MEM0_CUSTOM_INSTRUCTIONS_FILE",
        "MEM0_CUSTOM_FACT_EXTRACTION_PROMPT",
        "MEM0_CUSTOM_FACT_EXTRACTION_PROMPT_FILE",
        "MEM0_CUSTOM_UPDATE_MEMORY_PROMPT",
        "MEM0_CUSTOM_UPDATE_MEMORY_PROMPT_FILE",
    )
    with patch.dict(os.environ, env, clear=False):
        for key in clean_keys:
            os.environ.pop(key, None)
        with patch("mem0.Memory.from_config", return_value=mock_instance) as from_config:
            import main as server_main

            importlib.reload(server_main)

    assert server_main.DEFAULT_CONFIG["llm"]["config"]["temperature"] == 0.0
    assert server_main.DEFAULT_CONFIG["custom_instructions"] == tuning.DEFAULT_CUSTOM_INSTRUCTIONS
    assert server_main.DEFAULT_CONFIG["custom_update_memory_prompt"] == tuning.DEFAULT_CUSTOM_UPDATE_MEMORY_PROMPT

    loaded_cfg = from_config.call_args.args[0]
    assert loaded_cfg["llm"]["config"]["temperature"] == 0.0
    assert loaded_cfg["custom_instructions"] == tuning.DEFAULT_CUSTOM_INSTRUCTIONS
    assert loaded_cfg["custom_update_memory_prompt"] == tuning.DEFAULT_CUSTOM_UPDATE_MEMORY_PROMPT


def test_unraid_deployment_templates_align_with_tuning_and_contain_no_secrets():
    compose = (REPO_ROOT / "deploy" / "docker-compose.unraid.yaml").read_text(encoding="utf-8")
    env_example = (REPO_ROOT / "deploy" / ".env.example").read_text(encoding="utf-8")

    assert "MEM0_LLM_TEMPERATURE: ${MEM0_LLM_TEMPERATURE:-0.0}" in compose
    assert "MEM0_CUSTOM_INSTRUCTIONS_FILE: ${MEM0_CUSTOM_INSTRUCTIONS_FILE:-/run/config/custom_instructions.txt}" in compose
    assert (
        "MEM0_CUSTOM_UPDATE_MEMORY_PROMPT_FILE: "
        "${MEM0_CUSTOM_UPDATE_MEMORY_PROMPT_FILE:-/run/config/custom_update_memory_prompt.txt}"
    ) in compose
    assert ":ro" in compose
    assert "/run/config/custom_instructions.txt:ro" in compose
    assert "/run/config/custom_update_memory_prompt.txt:ro" in compose

    assert "MEM0_LLM_TEMPERATURE=0.0" in env_example
    assert "MEM0_CUSTOM_INSTRUCTIONS_FILE_HOST=/dev/null" in env_example
    assert "MEM0_CUSTOM_UPDATE_MEMORY_PROMPT_FILE_HOST=/dev/null" in env_example
    assert not re.search(r"\b(sk-|m0-|ghp_|gho_)[A-Za-z0-9_-]{10,}", env_example)
