"""OpenAI Chat Completions transport with an explicit, testable model boundary."""

import json
from typing import Any

import httpx

from app.agent.system_prompt import instructions
from app.agent.tool_schemas import tool_definitions
from app.config import Settings
from app.db.models.conversation import ConversationMemory
from app.domain.agent_types import AgentContext, AgentExchange, AgentReply, ToolCall
from app.integrations.http_response import request_bounded_json


class AgentRetryLater(RuntimeError):
    """GPT could not be reached and nothing was saved: the inbox keeps the
    message and tries it again later instead of replying "cannot process"."""


class AgentProviderUnavailableError(RuntimeError):
    pass


def _replace_server_media_value(message: str, value: str, note: str) -> tuple[str, bool]:
    """Replace the worker-injected media value with one labelled server note.

    The inbox worker currently includes the extracted value in ``message`` so
    the deterministic tools and conversation memory see the same text as the
    model. Replace only a leading value, which is the worker's contract, so an
    incidental mention in user-authored text is never relabelled.
    """
    if not value or not message.startswith(value):
        return message, False
    return f"{note}{message[len(value):]}", True


def _user_content(context: AgentContext) -> str:
    """Build model content with media-derived values labelled exactly once."""
    message = context.message
    media_text = (context.media_text or "").strip()
    media_caption = (context.media_caption or "").strip()

    if context.media_kind == "voice" and media_text:
        message, replaced = _replace_server_media_value(
            message, media_text, f"[Server transcript: {media_text[:500]}]"
        )
        if not replaced:
            message = f"{message}\n[Server transcript: {media_text[:500]}]"
        if media_caption and media_caption not in message:
            message = f"{message}\n[Voice caption: {media_caption[:180]}]"
    elif context.media_kind == "voice_caption_only" and media_caption:
        message, replaced = _replace_server_media_value(
            message, media_caption, f"[Voice caption (no transcript): {media_caption[:180]}]"
        )
        if not replaced:
            message = f"{message}\n[Voice caption (no transcript): {media_caption[:180]}]"
    elif context.media_kind == "photo" and media_text:
        message, replaced = _replace_server_media_value(
            message, media_text, f"[Photo interpretation: {media_text[:500]}]"
        )
        if not replaced:
            message = f"{message}\n[Photo interpretation: {media_text[:500]}]"

    return message


MAX_SAVED_FOODS_IN_PROMPT = 300


FINAL_SAVE_NOTE = (
    "You have run out of steps for this message. In this one call, CREATE every food the user mentioned in their "
    "latest message that is not logged yet: use a quoteId from an estimate above when there is one, otherwise your "
    "own calorie estimate with nutritionConfidence estimate. Use the date the user meant. Do not CREATE anything "
    "already logged in this turn or earlier."
)


def saved_foods_message(saved_foods: list) -> str:
    """Render the user's saved foods (aliases) so the model can match them by meaning, not only exact name."""
    lines = []
    for food in saved_foods[:MAX_SAVED_FOODS_IN_PROMPT]:
        if food.fixed_calories is not None:
            value = f"{food.fixed_calories} kcal"
        elif food.calories_per_100g is not None:
            value = f"{food.calories_per_100g} kcal per 100 g/ml"
        else:
            value = "no calories saved"
        detail = f" = {food.canonical_name}" if food.canonical_name and food.canonical_name.lower() != food.alias.lower() else ""
        lines.append(f"- {food.alias}{detail}: {value}")
    return (
        "This user's saved foods, with their own calorie values. When the user mentions one of these, even in other words "
        "(\"my latte\", \"mum's curry\"), use this value as trusted nutrition without searching, scaled to the amount eaten, "
        "and say it came from their saved foods. Do not show a range for these.\n" + "\n".join(lines)
    )


class OpenAiJournalAgentModel:
    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._http = http or httpx.AsyncClient(
            base_url=settings.openai_base_url, timeout=httpx.Timeout(connect=5.0, read=60.0, write=30.0, pool=5.0)
        )

    async def next(
        self, context: AgentContext, memory: list[ConversationMemory], exchanges: list[AgentExchange], feedback: list | None = None,
        qa_notes: list[str] | None = None, saved_foods: list | None = None, final_save: bool = False,
    ) -> AgentReply | None:
        if not self._settings.openai_api_key:
            return AgentReply(None, [])

        messages: list[dict[str, Any]] = [{"role": "system", "content": instructions()}]
        if feedback:
            tips = "\n".join(f"- {f.kind}: {f.message}" for f in feedback[-5:])
            messages.append({"role": "system", "content": f"Recent feedback from this user — learn from it and avoid repeating these mistakes:\n{tips}"})
        if saved_foods:
            messages.append({"role": "system", "content": saved_foods_message(saved_foods)})
        if qa_notes:
            notes = "\n\n".join(qa_notes)
            messages.append({"role": "system", "content": f"An independent quality check rejected your draft reply. Fix the problem before replying: re-search or re-estimate, and EDIT or DELETE any entry you logged wrongly. Reply with the corrected reply only: do not include or repeat the rejected draft.\n{notes}"})
        for turn in memory:
            messages.append({"role": turn.role, "content": turn.content})
        messages.append({"role": "user", "content": _user_content(context)})
        for exchange in exchanges:
            messages.append(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": exchange.call.id,
                            "type": "function",
                            "function": {"name": exchange.call.name, "arguments": exchange.call.arguments},
                        }
                    ],
                }
            )
            messages.append({"role": "tool", "tool_call_id": exchange.call.id, "content": self._result_json(exchange)})

        tools = tool_definitions()
        tool_choice: Any = "auto"
        if final_save:
            tools = [t for t in tools if t["function"]["name"] == "apply_journal_actions"]
            tool_choice = {"type": "function", "function": {"name": "apply_journal_actions"}}
            messages.append({"role": "system", "content": FINAL_SAVE_NOTE})
        body = {
            "model": self._settings.openai_model,
            "messages": messages,
            "tools": tools,
            "tool_choice": tool_choice,
        }
        if self._settings.openai_reasoning_effort:
            body["reasoning_effort"] = self._settings.openai_reasoning_effort
        try:
            payload = await request_bounded_json(
                self._http,
                "POST",
                "/chat/completions",
                headers={"Authorization": f"Bearer {self._settings.openai_api_key}"},
                json=body,
            )
            message = payload["choices"][0]["message"]
            calls = [
                ToolCall(
                    id=call["id"],
                    name=call["function"]["name"],
                    arguments=call["function"].get("arguments") or "{}",
                )
                for call in (message.get("tool_calls") or [])
            ]
            return AgentReply(message.get("content"), calls)
        except Exception as failure:
            raise AgentProviderUnavailableError("Agent provider unavailable") from failure

    @staticmethod
    def _result_json(exchange: AgentExchange) -> str:
        try:
            return json.dumps(exchange.result.to_json_dict())
        except Exception:  # noqa: BLE001
            return '{"ok":false,"code":"TEMPORARY_FAILURE","data":{},"userHint":null}'

    async def close(self) -> None:
        await self._http.aclose()
