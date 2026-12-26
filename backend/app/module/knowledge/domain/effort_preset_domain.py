"""Reasoning-effort presets for the chat models an AI endpoint commonly names.

An AI endpoint stores one default ``reasoning_effort``. The provider clients
send it verbatim: the Anthropic client as ``output_config.effort``, the
OpenAI-format client (provider kinds ``deepseek``, ``openai``, and
``openai-compatible``) as the Chat Completions ``reasoning_effort`` field, the
Responses client (provider kind ``openai-responses``) as ``reasoning.effort``,
the Gemini client (provider kind ``gemini``, the Interactions API) as
``generation_config.thinking_level`` on every Gemini model, the Mistral client
(provider kind ``mistral``) as ``reasoning_effort``, and the Z.ai client
(provider kind ``zai``) through GLM's ``thinking`` switch: ``none`` or
``disabled`` turns thinking off, ``enabled`` turns it on without a depth, and
any other value turns it on with that ``reasoning_effort``. An empty value
omits the field; on a ``deepseek`` endpoint the client then sends ``thinking: {"type": "disabled"}``
instead, so "omit" means "thinking off" there and "the provider's default"
everywhere else.

This table lists, per provider kind and model-id pattern, the effort values
the vendor documents for that model, in increasing order, plus the vendor's
own default when the field is omitted and the value the endpoint editor
preselects. It is the single source of truth: the endpoint save path validates
against it and the API exposes it so the editor can offer a dropdown. A model
no preset matches keeps today's free-text effort (1..32 characters).

Patterns are JavaScript-compatible regular expressions matched in full against
the normalized model id (see :func:`normalize_model_id`). The first matching
preset wins, so more specific patterns come first.

Sources (checked 2026-12-05):

* Anthropic: https://platform.claude.com/docs/en/build-with-claude/effort and
  https://platform.claude.com/docs/en/build-with-claude/adaptive-thinking
* OpenAI: https://developers.openai.com/api/docs/guides/reasoning and the
  per-model pages under https://developers.openai.com/api/docs/models
* Google Gemini (OpenAI compatibility): https://aistudio.google.com/docs/openai
* Google Gemini (native ``gemini`` kind, Interactions API, checked 2026-12-20):
  https://aistudio.google.com/docs/thinking
* xAI Grok: https://docs.grok.com/docs/guides/reasoning
* DeepSeek: https://api-docs.deepseek.com/guides/thinking_mode
* Mistral (native ``mistral`` kind, checked 2026-12-26):
  https://docs.mistral.ai/capabilities/reasoning/
* Z.ai GLM (native ``zai`` kind, checked 2026-12-26):
  https://docs.z.ai/guides/capabilities/thinking-mode and
  https://docs.z.ai/api-reference/llm/chat-completion
"""

import re
from dataclasses import dataclass
from functools import cache

ANTHROPIC = ("anthropic",)
# The OpenAI-format client serves these provider kinds; ``deepseek`` is also
# used for other OpenAI-compatible base URLs, and ``openai`` is OpenAI's own API.
OPENAI_WIRE = ("deepseek", "openai", "openai-compatible")
# OpenAI's and xAI's models document the same effort values on the Responses
# API (``reasoning.effort``), so their presets also cover ``openai-responses``.
OPENAI_REASONING_WIRE = (*OPENAI_WIRE, "openai-responses")
# The native Gemini client (``google-genai`` SDK, ``thinking_config``).
GEMINI_NATIVE = ("gemini",)
# The native Mistral client (``mistralai`` SDK, ``reasoning_effort``).
MISTRAL_NATIVE = ("mistral",)
# The native Z.ai client (``zai-sdk``, ``thinking`` and ``reasoning_effort``).
ZAI_NATIVE = ("zai",)

# Provider kinds whose client turns an omitted effort into "thinking disabled"
# rather than the provider's own default.
OMIT_DISABLES_THINKING_PROVIDERS: tuple[str, ...] = ("deepseek",)

_DATE_SUFFIX = r"(?:[-@]\d{8})?"

ANTHROPIC_SOURCE = "https://platform.claude.com/docs/en/build-with-claude/effort"
OPENAI_SOURCE = "https://developers.openai.com/api/docs/guides/reasoning"
GEMINI_SOURCE = "https://aistudio.google.com/docs/openai"
GEMINI_NATIVE_SOURCE = "https://aistudio.google.com/docs/thinking"
GROK_SOURCE = "https://docs.grok.com/docs/guides/reasoning"
DEEPSEEK_SOURCE = "https://api-docs.deepseek.com/guides/thinking_mode"
MISTRAL_SOURCE = "https://docs.mistral.ai/capabilities/reasoning/"
ZAI_SOURCE = "https://docs.z.ai/guides/capabilities/thinking-mode"

_CLAUDE_ALL = ("low", "medium", "high", "xhigh", "max")
_CLAUDE_46 = ("low", "medium", "high", "max")
_CLAUDE_45 = ("low", "medium", "high")


@dataclass(frozen=True)
class EffortPreset:
    """The documented effort values of one model family on one wire format.

    ``efforts`` is empty for a known model that accepts no effort at all: the
    only valid choice is then to omit the field. ``provider_default`` is what
    the vendor applies when the field is omitted (``None`` when undocumented),
    and ``recommended`` is the editor's preselection.
    """

    key: str
    family: str
    providers: tuple[str, ...]
    pattern: str
    efforts: tuple[str, ...]
    provider_default: str | None
    recommended: str | None
    source_url: str


EFFORT_PRESETS: tuple[EffortPreset, ...] = (
    # --- Anthropic Messages API (output_config.effort) ---------------------
    EffortPreset(
        key="claude-fable-5",
        family="Claude Fable 5.x / Mythos 5.x",
        providers=ANTHROPIC,
        pattern=r"claude-(?:fable|mythos)-5(?:-\d+)?" + _DATE_SUFFIX,
        efforts=_CLAUDE_ALL,
        provider_default="high",
        recommended="high",
        source_url=ANTHROPIC_SOURCE,
    ),
    EffortPreset(
        key="claude-opus-5-5",
        family="Claude Opus 5.5",
        providers=ANTHROPIC,
        pattern=r"claude-opus-5-5" + _DATE_SUFFIX,
        efforts=_CLAUDE_ALL,
        provider_default="medium",
        recommended="medium",
        source_url=ANTHROPIC_SOURCE,
    ),
    EffortPreset(
        key="claude-sonnet-5-5",
        family="Claude Sonnet 5.5",
        providers=ANTHROPIC,
        pattern=r"claude-sonnet-5-5" + _DATE_SUFFIX,
        efforts=_CLAUDE_ALL,
        provider_default="high",
        recommended="medium",
        source_url=ANTHROPIC_SOURCE,
    ),
    EffortPreset(
        key="claude-haiku-5-5",
        family="Claude Haiku 5.5",
        providers=ANTHROPIC,
        pattern=r"claude-haiku-5-5" + _DATE_SUFFIX,
        efforts=_CLAUDE_ALL,
        provider_default="medium",
        recommended="medium",
        source_url=ANTHROPIC_SOURCE,
    ),
    EffortPreset(
        key="claude-5",
        family="Claude Opus 5 / Sonnet 5",
        providers=ANTHROPIC,
        pattern=r"claude-(?:opus|sonnet)-5" + _DATE_SUFFIX,
        efforts=_CLAUDE_ALL,
        provider_default="high",
        recommended="high",
        source_url=ANTHROPIC_SOURCE,
    ),
    EffortPreset(
        key="claude-opus-4-7",
        family="Claude Opus 4.7 / 4.8",
        providers=ANTHROPIC,
        pattern=r"claude-opus-4-[78]" + _DATE_SUFFIX,
        efforts=_CLAUDE_ALL,
        provider_default="high",
        recommended="high",
        source_url=ANTHROPIC_SOURCE,
    ),
    EffortPreset(
        key="claude-4-6",
        family="Claude Opus 4.6 / Sonnet 4.6",
        providers=ANTHROPIC,
        pattern=r"claude-(?:opus|sonnet)-4-6" + _DATE_SUFFIX,
        efforts=_CLAUDE_46,
        provider_default="high",
        recommended="high",
        source_url=ANTHROPIC_SOURCE,
    ),
    EffortPreset(
        key="claude-opus-4-5",
        family="Claude Opus 4.5",
        providers=ANTHROPIC,
        pattern=r"claude-opus-4-5" + _DATE_SUFFIX,
        efforts=_CLAUDE_45,
        provider_default="high",
        recommended="high",
        source_url=ANTHROPIC_SOURCE,
    ),
    EffortPreset(
        # Effort errors on these models; the field must be omitted.
        key="claude-no-effort",
        family="Claude Sonnet 4.5 / Haiku 4.5 and older",
        providers=ANTHROPIC,
        pattern=r"claude-(?:sonnet-4-5|haiku-4-5|opus-4-1|opus-4|sonnet-4|3-\S+)" + _DATE_SUFFIX,
        efforts=(),
        provider_default=None,
        recommended=None,
        source_url=ANTHROPIC_SOURCE,
    ),
    # --- DeepSeek (OpenAI format: reasoning_effort) ------------------------
    EffortPreset(
        key="deepseek-v4",
        family="DeepSeek Flash / V4",
        providers=OPENAI_WIRE,
        pattern=r"deepseek-(?:flash|v4-pro|v4-flash)",
        efforts=("low", "high", "max"),
        provider_default="high",
        recommended="high",
        source_url=DEEPSEEK_SOURCE,
    ),
    # --- OpenAI (reasoning_effort) ------------------------------------------
    EffortPreset(
        key="gpt-6-none",
        family="GPT-6 Luna / GPT-6.1 Terra",
        providers=OPENAI_REASONING_WIRE,
        pattern=r"gpt-(?:6-luna|6\.1-terra)(?:-[\w.-]+)?",
        efforts=("none", "low", "medium", "high", "xhigh", "max"),
        provider_default="medium",
        recommended="medium",
        source_url=OPENAI_SOURCE,
    ),
    EffortPreset(
        key="gpt-6",
        family="GPT-6.x (Astra, Sol)",
        providers=OPENAI_REASONING_WIRE,
        pattern=r"gpt-6(?:\.\d+)?(?:-[\w.-]+)?",
        efforts=("low", "medium", "high", "xhigh", "max"),
        provider_default="medium",
        recommended="medium",
        source_url=OPENAI_SOURCE,
    ),
    EffortPreset(
        key="gpt-5-5",
        family="GPT-5.5",
        providers=OPENAI_REASONING_WIRE,
        pattern=r"gpt-5\.5(?:-[\w.-]+)?",
        efforts=("none", "low", "medium", "high", "xhigh"),
        provider_default="medium",
        recommended="medium",
        source_url="https://developers.openai.com/api/docs/models/gpt-5.5",
    ),
    EffortPreset(
        key="gpt-5-2",
        family="GPT-5.2 / GPT-5.4",
        providers=OPENAI_REASONING_WIRE,
        pattern=r"gpt-5\.[24](?:-[\w.-]+)?",
        efforts=("none", "low", "medium", "high", "xhigh"),
        provider_default="none",
        recommended="medium",
        source_url="https://developers.openai.com/api/docs/models/gpt-5.4",
    ),
    EffortPreset(
        key="gpt-5-1",
        family="GPT-5.1",
        providers=OPENAI_REASONING_WIRE,
        pattern=r"gpt-5\.1(?:-[\w.-]+)?",
        efforts=("none", "low", "medium", "high"),
        provider_default="none",
        recommended="medium",
        source_url="https://developers.openai.com/api/docs/models/gpt-5.1",
    ),
    EffortPreset(
        key="gpt-5",
        family="GPT-5 (mini, nano)",
        providers=OPENAI_REASONING_WIRE,
        pattern=r"gpt-5(?:-(?:mini|nano))?" + _DATE_SUFFIX,
        efforts=("minimal", "low", "medium", "high"),
        provider_default="medium",
        recommended="medium",
        source_url="https://developers.openai.com/api/docs/models/gpt-5",
    ),
    EffortPreset(
        key="openai-o-series",
        family="OpenAI o1 / o3 / o4-mini",
        providers=OPENAI_REASONING_WIRE,
        pattern=r"o(?:1|3|4)(?:-(?:mini|pro))?" + _DATE_SUFFIX,
        efforts=("low", "medium", "high"),
        provider_default="medium",
        recommended="medium",
        source_url=OPENAI_SOURCE,
    ),
    # --- Google Gemini (OpenAI compatibility) -------------------------------
    EffortPreset(
        key="gemini-4-xhigh",
        family="Gemini 4 Neon / Hydrogen",
        providers=OPENAI_WIRE,
        pattern=r"gemini-4-(?:neon|hydrogen)(?:-[\w.-]+)?",
        efforts=("low", "medium", "high", "xhigh"),
        provider_default=None,
        recommended="medium",
        source_url=GEMINI_SOURCE,
    ),
    EffortPreset(
        key="gemini-4",
        family="Gemini 4",
        providers=OPENAI_WIRE,
        pattern=r"gemini-4(?:\.\d+)?-[\w.-]+",
        efforts=("low", "medium", "high"),
        provider_default=None,
        recommended="medium",
        source_url=GEMINI_SOURCE,
    ),
    EffortPreset(
        key="gemini-3-flash",
        family="Gemini 3 Flash / 3.1 Flash-Lite",
        providers=OPENAI_WIRE,
        pattern=r"gemini-3(?:\.1)?-flash(?:-lite)?(?:-[\w.-]+)?",
        efforts=("minimal", "low", "medium", "high"),
        provider_default=None,
        recommended="medium",
        source_url=GEMINI_SOURCE,
    ),
    EffortPreset(
        key="gemini-2-5",
        family="Gemini 2.5",
        providers=OPENAI_WIRE,
        pattern=r"gemini-2\.5-[\w.-]+",
        efforts=("none", "minimal", "low", "medium", "high"),
        provider_default=None,
        recommended="medium",
        source_url=GEMINI_SOURCE,
    ),
    # --- Google Gemini (native gemini kind: thinking_config) ----------------
    # Levels and defaults from the Gemini thinking guide's per-model table.
    EffortPreset(
        key="gemini-native-4-carbon",
        family="Gemini 4 Carbon",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-4-carbon(?:-[\w.-]+)?",
        efforts=("low", "medium", "high"),
        provider_default="medium",
        recommended="medium",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    EffortPreset(
        key="gemini-native-4-xhigh",
        family="Gemini 4 Neon / Hydrogen",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-4-(?:neon|hydrogen)(?:-[\w.-]+)?",
        efforts=("low", "medium", "high", "xhigh"),
        provider_default="high",
        recommended="medium",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    EffortPreset(
        key="gemini-native-helium",
        family="Gemini Helium",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-helium(?:-[\w.-]+)?",
        efforts=("minimal", "low", "medium", "high", "xhigh"),
        provider_default="high",
        recommended="medium",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    EffortPreset(
        key="gemini-native-3-8-flash",
        family="Gemini 3.8 Flash",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-3\.8-flash(?:-[\w.-]+)?",
        efforts=("low", "medium", "high"),
        provider_default="medium",
        recommended="medium",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    EffortPreset(
        key="gemini-native-3-pro",
        family="Gemini 3 Pro",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-3-pro(?:-[\w.-]+)?",
        efforts=("low", "high"),
        provider_default="high",
        recommended="high",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    EffortPreset(
        key="gemini-native-3-1-pro",
        family="Gemini 3.1 Pro",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-3\.1-pro(?:-[\w.-]+)?",
        efforts=("low", "medium", "high"),
        provider_default="high",
        recommended="medium",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    EffortPreset(
        key="gemini-native-3-flash-lite",
        family="Gemini 3.1 / 3.5 Flash-Lite",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-3\.[15]-flash-lite(?:-[\w.-]+)?",
        efforts=("minimal", "low", "medium", "high"),
        provider_default="minimal",
        recommended="minimal",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    EffortPreset(
        key="gemini-native-3-6-flash",
        family="Gemini 3.6 Flash",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-3\.6-flash(?:-[\w.-]+)?",
        efforts=("minimal", "low", "medium", "high"),
        provider_default="medium",
        recommended="medium",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    EffortPreset(
        key="gemini-native-3-flash",
        family="Gemini 3 Flash",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-3-flash(?:-[\w.-]+)?",
        efforts=("minimal", "low", "medium", "high"),
        provider_default="high",
        recommended="medium",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    EffortPreset(
        # 2.5 Pro cannot turn thinking off.
        key="gemini-native-2-5-pro",
        family="Gemini 2.5 Pro",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-2\.5-pro(?:-[\w.-]+)?",
        efforts=("low", "medium", "high"),
        provider_default=None,
        recommended="medium",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    EffortPreset(
        # The Interactions API has no token budget, so thinking cannot be
        # turned off by effort; Flash-Lite's default is off.
        key="gemini-native-2-5",
        family="Gemini 2.5 Flash / Flash-Lite",
        providers=GEMINI_NATIVE,
        pattern=r"gemini-2\.5-[\w.-]+",
        efforts=("low", "medium", "high"),
        provider_default=None,
        recommended="medium",
        source_url=GEMINI_NATIVE_SOURCE,
    ),
    # --- Mistral (native mistral kind: reasoning_effort) --------------------
    EffortPreset(
        key="mistral-large-4",
        family="Mistral Large 4",
        providers=MISTRAL_NATIVE,
        pattern=r"mistral-large-4(?:-[\w.-]+)?",
        efforts=("low", "medium", "high"),
        provider_default="high",
        recommended="high",
        source_url=MISTRAL_SOURCE,
    ),
    EffortPreset(
        # Reasoning is on at ``high`` and off at ``none``.
        key="mistral-small-4",
        family="Mistral Small 4 / Medium 3.5",
        providers=MISTRAL_NATIVE,
        pattern=r"mistral-(?:small-(?:2603|4(?:-[\w.-]+)?)|medium-3-5(?:-[\w.-]+)?)",
        efforts=("none", "high"),
        provider_default=None,
        recommended="high",
        source_url=MISTRAL_SOURCE,
    ),
    EffortPreset(
        # GLM served on Mistral's platform; thinking cannot be turned off.
        key="mistral-zai-glm-5-3",
        family="GLM 5.3 on Mistral",
        providers=MISTRAL_NATIVE,
        pattern=r"zai-glm-5-3(?:-[\w.-]+)?",
        efforts=("low", "high", "max"),
        provider_default=None,
        recommended="high",
        source_url=MISTRAL_SOURCE,
    ),
    # --- Z.ai GLM (native zai kind: thinking + reasoning_effort) ------------
    EffortPreset(
        # Forced thinking: ``none`` is refused, depth is the effort.
        key="glm-5-3",
        family="GLM-5.4 / GLM-5.3 / GLM-5.3-Flash",
        providers=ZAI_NATIVE,
        pattern=r"glm-5\.[34](?:-flashx?)?(?:-[\w.-]+)?",
        efforts=("low", "high", "max"),
        provider_default="max",
        recommended="max",
        source_url=ZAI_SOURCE,
    ),
    EffortPreset(
        key="glm-5-2",
        family="GLM-5.2",
        providers=ZAI_NATIVE,
        pattern=r"glm-5\.2(?:-[\w.-]+)?",
        efforts=("none", "minimal", "low", "medium", "high", "xhigh", "max"),
        provider_default="max",
        recommended="max",
        source_url=ZAI_SOURCE,
    ),
    EffortPreset(
        # No ``reasoning_effort`` before GLM-5.2: thinking is on or off.
        key="glm-thinking-switch",
        family="GLM-5.1 / GLM-5 / GLM-4.7 / GLM-4.6",
        providers=ZAI_NATIVE,
        pattern=r"glm-(?:5\.1|5|4\.[67])(?:-[\w.-]+)?",
        efforts=("disabled", "enabled"),
        provider_default="enabled",
        recommended="enabled",
        source_url=ZAI_SOURCE,
    ),
    # --- xAI Grok -----------------------------------------------------------
    EffortPreset(
        key="grok-4-6",
        family="Grok 4.6 / 4.7",
        providers=OPENAI_REASONING_WIRE,
        pattern=r"grok-4\.[67](?:-[\w.-]+)?",
        efforts=("low", "medium", "high", "xhigh"),
        provider_default="high",
        recommended="high",
        source_url=GROK_SOURCE,
    ),
    EffortPreset(
        key="grok-4-5",
        family="Grok 4.5",
        providers=OPENAI_REASONING_WIRE,
        pattern=r"grok-4\.5(?:-[\w.-]+)?",
        efforts=("low", "medium", "high"),
        provider_default="high",
        recommended="high",
        source_url=GROK_SOURCE,
    ),
    EffortPreset(
        key="grok-4-3",
        family="Grok 4.3",
        providers=OPENAI_REASONING_WIRE,
        pattern=r"grok-4\.3(?:-[\w.-]+)?",
        efforts=("none", "low", "medium"),
        provider_default="low",
        recommended="low",
        source_url=GROK_SOURCE,
    ),
)


def normalize_model_id(provider: str, model: str) -> str:
    """Return the id a preset pattern is matched against.

    The id is trimmed and lower-cased. A gateway vendor prefix such as
    ``openai/`` or ``anthropic/`` is dropped (the last ``/`` segment is kept),
    and on an Anthropic endpoint anything before ``claude-`` (a Bedrock
    ``us.anthropic.`` prefix, say) is dropped too. The frontend mirrors this
    function exactly.
    """
    name = model.strip().lower()
    name = name.rsplit("/", 1)[-1]
    if provider == "anthropic":
        start = name.find("claude-")
        if start > 0:
            name = name[start:]
    return name


@cache
def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def effort_preset_for(provider: str, model: str | None) -> EffortPreset | None:
    """Return the first preset matching ``provider`` and ``model``, or ``None``."""
    if not model or not model.strip():
        return None
    name = normalize_model_id(provider, model)
    for preset in EFFORT_PRESETS:
        if provider in preset.providers and _compiled(preset.pattern).fullmatch(name):
            return preset
    return None


def lowest_effort(provider: str, model: str | None) -> str:
    """Return the model's lowest documented effort, or ``""`` (omit) when unknown.

    Used for short, capped calls on providers where an omitted effort means
    the model's default rather than "thinking off" (OpenAI, Gemini).
    """
    preset = effort_preset_for(provider, model)
    if preset is None or not preset.efforts:
        return ""
    return preset.efforts[0]


def omit_disables_thinking(provider: str) -> bool:
    """Whether an omitted effort turns thinking off on this provider kind."""
    return provider in OMIT_DISABLES_THINKING_PROVIDERS


__all__ = [
    "EFFORT_PRESETS",
    "OMIT_DISABLES_THINKING_PROVIDERS",
    "OPENAI_REASONING_WIRE",
    "EffortPreset",
    "effort_preset_for",
    "lowest_effort",
    "normalize_model_id",
    "omit_disables_thinking",
]
