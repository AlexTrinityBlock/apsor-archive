"""Database-backed global agent runtime settings.

The settings row is a global singleton. Reads lazily create it with the domain
defaults so a fresh installation has a deterministic config immediately;
``update`` and ``reset`` always write a full, validated snapshot. Only the
root-guarded settings router may mutate it, and normal accounts never receive it
directly. Provider and model selection live in the existing AI settings service,
not here.
"""

from datetime import datetime

from app.module.agent.domain.agent_config_domain import AgentRuntimeConfig
from app.module.agent.model.agent_config_model import AgentConfigModel
from app.module.agent.protocol.agent_config_repository_protocol import (
    AgentConfigRepositoryProtocol,
)
from app.module.agent.schema.settings_schema import (
    AgentSettingsReadSchema,
    AgentSettingsSource,
    AgentSettingsUpdateSchema,
    AgentSettingsValuesSchema,
)
from app.shared.time import utcnow

SINGLETON_ID = 1


class AgentSettingsService:
    """Read, replace, and reset the singleton runtime configuration."""

    def __init__(self, repository: AgentConfigRepositoryProtocol) -> None:
        self.repository = repository

    async def get_settings(self) -> AgentSettingsReadSchema:
        """Return the effective config, creating or repairing the row if needed."""
        config, row, source = await self._effective()
        return _read_schema(config, row, source)

    async def get_runtime_config(self) -> AgentRuntimeConfig:
        """Return an immutable snapshot for one request/run."""
        config, _row, _source = await self._effective()
        return config

    async def peek_runtime_config(self) -> AgentRuntimeConfig:
        """Return the stored snapshot without creating or repairing the row.

        Any account's session may call this (``agent_config`` is read-all,
        root-write): the schedules read their instruction limit here, and an
        absent or unreadable row means the domain defaults.
        """
        row = await self.repository.get_singleton()
        if row is None:
            return AgentRuntimeConfig()
        try:
            return _config_from_model(row)
        except ValueError:
            return AgentRuntimeConfig()

    async def update_settings(
        self,
        values: AgentSettingsUpdateSchema,
    ) -> AgentSettingsReadSchema:
        """Replace every stored limit with one validated request payload."""
        config = AgentRuntimeConfig(**values.model_dump())
        row = await self.repository.get_singleton()
        if row is None:
            row = AgentConfigModel(id=SINGLETON_ID)
        _apply_config(row, config, now=utcnow())
        await self.repository.save(row)
        return _read_schema(config, row, "database")

    async def reset_settings(self) -> AgentSettingsReadSchema:
        """Write the domain defaults back to the singleton row."""
        config = AgentRuntimeConfig()
        row = await self.repository.get_singleton()
        if row is None:
            row = AgentConfigModel(id=SINGLETON_ID)
        _apply_config(row, config, now=utcnow())
        await self.repository.save(row)
        return _read_schema(config, row, "database")

    async def _effective(
        self,
    ) -> tuple[AgentRuntimeConfig, AgentConfigModel, AgentSettingsSource]:
        """Load the row, creating defaults or repairing invalid stored values."""
        row = await self.repository.get_singleton()
        if row is None:
            config = AgentRuntimeConfig()
            row = AgentConfigModel(id=SINGLETON_ID)
            _apply_config(row, config, now=utcnow())
            await self.repository.save(row)
            return config, row, "default"
        try:
            return _config_from_model(row), row, "database"
        except ValueError:
            # The table constraints make this unreachable in normal operation,
            # but a manually edited row must not break every agent request.
            config = AgentRuntimeConfig()
            _apply_config(row, config, now=utcnow())
            await self.repository.save(row)
            return config, row, "default"


def _config_from_model(row: AgentConfigModel) -> AgentRuntimeConfig:
    return AgentRuntimeConfig(
        compaction_threshold_tokens=row.compaction_threshold_tokens,
        max_parallel_tools=row.max_parallel_tools,
        max_page_context_chars=row.max_page_context_chars,
        compaction_budget_chars=row.compaction_budget_chars,
        compaction_last_user_percent=row.compaction_last_user_percent,
        compaction_display_summary_chars=row.compaction_display_summary_chars,
        compaction_trigger_percent=row.compaction_trigger_percent,
        model_escalation_enabled=row.model_escalation_enabled,
        auto_compaction_enabled=row.auto_compaction_enabled,
        parallel_tools_enabled=row.parallel_tools_enabled,
        save_memory_requires_approval=row.save_memory_requires_approval,
        max_plot_points=row.max_plot_points,
        max_plot_bytes=row.max_plot_bytes,
        max_plot_nodes=row.max_plot_nodes,
        schedule_instruction_max_chars=row.schedule_instruction_max_chars,
    )


def _apply_config(
    row: AgentConfigModel,
    config: AgentRuntimeConfig,
    *,
    now: datetime,
) -> None:
    row.compaction_threshold_tokens = config.compaction_threshold_tokens
    row.max_parallel_tools = config.max_parallel_tools
    row.max_page_context_chars = config.max_page_context_chars
    row.compaction_budget_chars = config.compaction_budget_chars
    row.compaction_last_user_percent = config.compaction_last_user_percent
    row.compaction_display_summary_chars = config.compaction_display_summary_chars
    row.compaction_trigger_percent = config.compaction_trigger_percent
    row.model_escalation_enabled = config.model_escalation_enabled
    row.auto_compaction_enabled = config.auto_compaction_enabled
    row.parallel_tools_enabled = config.parallel_tools_enabled
    row.save_memory_requires_approval = config.save_memory_requires_approval
    row.max_plot_points = config.max_plot_points
    row.max_plot_bytes = config.max_plot_bytes
    row.max_plot_nodes = config.max_plot_nodes
    row.schedule_instruction_max_chars = config.schedule_instruction_max_chars
    row.updated_at = now


def _values_schema(config: AgentRuntimeConfig) -> AgentSettingsValuesSchema:
    return AgentSettingsValuesSchema(
        compaction_threshold_tokens=config.compaction_threshold_tokens,
        max_parallel_tools=config.max_parallel_tools,
        max_page_context_chars=config.max_page_context_chars,
        compaction_budget_chars=config.compaction_budget_chars,
        compaction_last_user_percent=config.compaction_last_user_percent,
        compaction_display_summary_chars=config.compaction_display_summary_chars,
        compaction_trigger_percent=config.compaction_trigger_percent,
        model_escalation_enabled=config.model_escalation_enabled,
        auto_compaction_enabled=config.auto_compaction_enabled,
        parallel_tools_enabled=config.parallel_tools_enabled,
        save_memory_requires_approval=config.save_memory_requires_approval,
        max_plot_points=config.max_plot_points,
        max_plot_bytes=config.max_plot_bytes,
        max_plot_nodes=config.max_plot_nodes,
        schedule_instruction_max_chars=config.schedule_instruction_max_chars,
    )


def _read_schema(
    config: AgentRuntimeConfig,
    row: AgentConfigModel,
    source: AgentSettingsSource,
) -> AgentSettingsReadSchema:
    return AgentSettingsReadSchema(
        config=_values_schema(config),
        defaults=_values_schema(AgentRuntimeConfig()),
        source=source,
        updated_at=row.updated_at,
    )


__all__ = ["AgentSettingsService"]
