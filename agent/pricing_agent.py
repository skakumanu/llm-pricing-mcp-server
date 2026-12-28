"""PricingAgent: high-level entry point for conversational and autonomous workflows."""
import asyncio
import logging
import unicodedata
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from agent.llm_backend import LLMBackend, create_llm_backend
from agent.tools import build_agent_tools, tools_for_caller
from agent.conversation import (
    SUPPORT_ID_PREFIX, ConversationHistory, ConversationStore, SQLiteConversationStore,
    init_conversation_store, get_conversation_store,
)
from agent.cost_over_time import ask_again, with_server_sum
from agent.coverage_note import with_coverage_note
from agent.pick_answer import asks_only_for_a_pick, with_shared_answer
from agent.react_loop import ReActLoop, bound_tool_result
from mcp.caller import ANONYMOUS, McpCaller
from mcp.tools.support_chat import client_address
from rag.pipeline import RAGPipeline
from src.services.chat_budget import get_chat_budget
from src.services.secret_text import redact_for_model, redact_for_storage

logger = logging.getLogger(__name__)


@dataclass
class AgentResponse:
    """Structured response returned by PricingAgent methods."""
    reply: str
    conversation_id: str
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    sources: List[str] = field(default_factory=list)


def _checked(question: str, reply: str, tool_calls: List[Dict[str, Any]]) -> str:
    """The AI model's reply, with what it has to say about a recommendation or a sum added where it is missing."""
    reply = with_server_sum(question, with_shared_answer(reply, tool_calls), tool_calls)
    return with_coverage_note(question, reply, tool_calls)


def _org(caller: McpCaller) -> Optional[str]:
    return caller.org_id if caller.is_customer else None


class PricingAgent:
    """Conversational + autonomous LLM pricing agent.

    Wraps a RAGPipeline, a configurable LLM backend, and a set of MCP tool
    wrappers.  Call ``initialize()`` once before using ``chat()`` or
    ``run_task()``.
    """

    def __init__(self, tool_manager=None):
        self._tool_manager = tool_manager
        self._rag: Optional[RAGPipeline] = None
        self._llm_backend: Optional[LLMBackend] = None
        self._conversation_store: Optional[ConversationStore] = None
        self._tools: List[Any] = []
        self._initialized = False

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        """Build RAG index, create LLM backend, and wire up tools."""
        if self._initialized:
            return

        # Lazy import to avoid circular imports
        from src.config.settings import settings

        try:
            self._conversation_store = get_conversation_store()
            logger.info("Conversation store: using shared singleton")
        except RuntimeError:
            # Not yet initialized (e.g. tests that bypass startup) — create one here
            await init_conversation_store(
                settings.conversation_db_path, settings.agent_max_history_turns,
                settings.conversation_retention_days,
            )
            self._conversation_store = get_conversation_store()
            logger.info("Conversation store: initialized by agent")

        # LLM backend
        api_key = self._get_api_key(settings)
        self._llm_backend = create_llm_backend(
            provider=settings.agent_llm_provider,
            api_key=api_key,
            model=settings.agent_model,
        )
        logger.info(
            "LLM backend: provider=%s model=%s",
            settings.agent_llm_provider,
            settings.agent_model,
        )

        # RAG pipeline
        self._rag = RAGPipeline(
            docs_path=settings.rag_docs_path,
            top_k=settings.rag_top_k,
        )
        try:
            from src.services.pricing_aggregator import PricingAggregatorService
            pricing_service = PricingAggregatorService()
            pricing_data = await pricing_service.get_all_pricing()
            await self._rag.build_index(pricing_data)
            logger.info("RAG index built with %d pricing models", len(pricing_data))
        except Exception as exc:
            logger.warning("Could not load live pricing for RAG index: %s", exc)
            await self._rag.build_index([])

        # Tools
        if self._tool_manager and self._rag:
            self._tools = build_agent_tools(self._tool_manager, self._rag)
        else:
            self._tools = []
        logger.info("PricingAgent ready with %d tools", len(self._tools))

        self._initialized = True

    @staticmethod
    def _sanitize_input(text: str) -> str:
        """Sanitize user input to prevent prompt injection and null-byte attacks.

        - NFKC-normalizes Unicode (prevents homoglyph attacks)
        - Strips null bytes and ASCII control characters (0x00–0x1F except \\t, \\n, \\r)
        """
        # NFKC normalization collapses visually identical but distinct Unicode code-points
        normalized = unicodedata.normalize("NFKC", text)
        # Remove null bytes and non-printable control characters while keeping tabs/newlines
        sanitized = "".join(
            ch for ch in normalized
            if ch in ("\t", "\n", "\r") or (ord(ch) >= 0x20)
        )
        return sanitized

    @staticmethod
    def _messages_for_turn(history, message: str) -> List[Dict[str, Any]]:
        """History for the LLM, ending with this turn's message as ``redact_for_model`` leaves it.

        v1.81.0 (Q6): history stores the user turn with alert_tokens redacted, but the
        model must see the real token for this turn only (e.g. "delete my alert, token ...").
        """
        messages = history.to_messages()
        if messages and messages[-1].get("role") == "user":
            messages[-1] = {"role": "user", "content": redact_for_model(message)}
        return messages

    @staticmethod
    def _get_api_key(settings) -> str:
        provider = settings.agent_llm_provider
        key = (
            settings.anthropic_api_key
            if provider == "anthropic"
            else settings.openai_api_key
        )
        if not key:
            raise ValueError(
                f"API key for provider '{provider}' is not configured. "
                f"Set {'ANTHROPIC_API_KEY' if provider == 'anthropic' else 'OPENAI_API_KEY'} "
                "in your environment or .env file."
            )
        return key

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def chat(
        self, message: str, conversation_id: Optional[str] = None, caller: McpCaller = ANONYMOUS
    ) -> AgentResponse:
        """Handle a conversational message, maintaining per-session history.

        A customer ``caller`` (v1.99.5) links the conversation, and any price alert registered in it, to
        that account. It changes nothing else: the chat reads no account data.

        A question that only asks which model to use for some work gets the shared answer, with no LLM call
        and nothing taken from the allowance (v1.120.0).

        Raises ChatLimitReached when today's allowance is used up (v1.105.0), before any LLM call.
        """
        await self._ensure_initialized()

        message = self._sanitize_input(message)
        conv_id, history = await self._open_conversation(conversation_id, caller)
        first_turn = not history.to_messages()
        history.add("user", redact_for_storage(message))

        tool_calls = await self._shared_pick(message, first_turn)
        if tool_calls:
            reply = tool_calls[0]["result"]["answer"]
        else:
            from src.config.settings import settings
            loop = ReActLoop(
                llm_backend=self._llm_backend,
                tools=tools_for_caller(self._tools, self._tool_manager, caller),
                max_iterations=settings.agent_max_iterations,
                ask_again=partial(ask_again, message),
            )
            async with self._paid_turn(loop, caller):
                result = await loop.run(self._messages_for_turn(history, message))
            tool_calls = result.tool_calls
            reply = _checked(message, result.final_answer, tool_calls)

        # v1.81.0 (Q6): the live reply keeps any alert_token; the stored turn never does.
        history.add("assistant", redact_for_storage(reply))
        await self._conversation_store.save(conv_id, history, org_id=_org(caller))

        return AgentResponse(
            reply=reply,
            conversation_id=conv_id,
            tool_calls=tool_calls,
            sources=self._extract_sources(tool_calls),
        )

    async def chat_stream(
        self, message: str, conversation_id: Optional[str] = None, caller: McpCaller = ANONYMOUS
    ) -> AsyncIterator[Dict[str, Any]]:
        """Stream ReAct loop events for a conversational message. Raises ChatLimitReached like ``chat``."""
        await self._ensure_initialized()

        message = self._sanitize_input(message)
        conv_id, history = await self._open_conversation(conversation_id, caller)
        first_turn = not history.to_messages()
        history.add("user", redact_for_storage(message))

        shared = await self._shared_pick(message, first_turn)
        if shared:
            call = shared[0]
            answer = call["result"]["answer"]
            yield {"type": "tool_call", "tool": call["tool"], "args": call["args"]}
            yield {"type": "tool_result", "tool": call["tool"], "ok": True}
            yield {"type": "token", "text": answer}
            yield {"type": "answer", "text": answer, "tool_calls": shared, "usage": {"input_tokens": 0, "output_tokens": 0},
                   "conversation_id": conv_id, "sources": []}
            history.add("assistant", redact_for_storage(answer))
            await self._conversation_store.save(conv_id, history, org_id=_org(caller))
            return

        from src.config.settings import settings
        loop = ReActLoop(
            llm_backend=self._llm_backend,
            tools=tools_for_caller(self._tools, self._tool_manager, caller),
            max_iterations=settings.agent_max_iterations,
            ask_again=partial(ask_again, message),
        )

        final_answer = ""
        all_tool_calls: List[Dict[str, Any]] = []
        async with self._paid_turn(loop, caller):
            async for event in loop.stream(self._messages_for_turn(history, message)):
                if event["type"] == "answer":
                    all_tool_calls = event.get("tool_calls", [])
                    final_answer = _checked(message, event["text"], all_tool_calls)
                    if final_answer != event["text"]:  # for readers who only collect tokens
                        yield {"type": "token", "text": final_answer[len(event["text"].rstrip()):]}
                    yield {
                        **event,
                        "text": final_answer,
                        "conversation_id": conv_id,
                        "sources": self._extract_sources(all_tool_calls),
                    }
                else:
                    yield event

        if final_answer:
            # v1.81.0 (Q6): streamed events keep any alert_token; the stored turn never does.
            history.add("assistant", redact_for_storage(final_answer))
            await self._conversation_store.save(conv_id, history, org_id=_org(caller))

    async def run_task(self, task: str, caller: McpCaller = ANONYMOUS) -> AgentResponse:
        """Run an autonomous multi-step task without conversation history."""
        await self._ensure_initialized()

        task = self._sanitize_input(task)
        from src.config.settings import settings
        loop = ReActLoop(
            llm_backend=self._llm_backend,
            tools=tools_for_caller(self._tools, self._tool_manager, caller),
            max_iterations=settings.agent_max_iterations,
            ask_again=partial(ask_again, task),
        )
        async with self._paid_turn(loop, caller):
            result = await loop.run([{"role": "user", "content": redact_for_model(task)}])
        reply = _checked(task, result.final_answer, result.tool_calls)

        return AgentResponse(
            reply=reply,
            conversation_id=str(uuid.uuid4()),
            tool_calls=result.tool_calls,
            sources=self._extract_sources(result.tool_calls),
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _shared_pick(self, message: str, first_turn: bool) -> List[Dict[str, Any]]:
        """The recommend_model call that answers this message by itself, or nothing (v1.120.0)."""
        tool = next((t for t in self._tools if t.name == "recommend_model"), None)
        if tool is None or not asks_only_for_a_pick(message, first_turn):
            return []
        args = {"description": message}
        result = await tool.execute(args)
        if not result.get("success") or not result.get("answer"):
            return []
        return [{"id": "", "tool": tool.name, "args": args, "result": bound_tool_result(result)}]

    @staticmethod
    @asynccontextmanager
    async def _paid_turn(loop: ReActLoop, caller: McpCaller) -> AsyncIterator[None]:
        """Keep one question inside the daily limits, and count what it used even when it fails."""
        from src.config.settings import settings
        budget = get_chat_budget(settings)
        key = await budget.start(caller, client_address.get())
        abandoned = False
        try:
            yield
        except (asyncio.CancelledError, GeneratorExit):  # timed out, or the reader left
            abandoned = True
            raise
        finally:
            # Shielded: a reader who leaves cancels this task, and the cost must still be counted
            await asyncio.shield(asyncio.ensure_future(budget.finish(key, loop.usage, abandoned)))

    async def _open_conversation(
        self, conversation_id: Optional[str], caller: McpCaller = ANONYMOUS
    ) -> Tuple[str, ConversationHistory]:
        """The pricing conversation to continue, or a new one.

        Pricing and support conversations are separate (v1.99.2). An id that isn't a pricing one starts a
        new conversation, whose id goes back to the caller. So does one linked to an account, unless that
        account's key came with the request (v1.99.5).
        """
        store = self._conversation_store
        if conversation_id:
            owner = await store.owner_of(conversation_id)
            if conversation_id.startswith(SUPPORT_ID_PREFIX) or (owner and owner != _org(caller)):
                conversation_id = None
        conv_id, history = await store.get_or_create(conversation_id, org_id=_org(caller))
        history.rewrite(redact_for_storage)  # turns kept by an earlier version follow today's rules too
        return conv_id, history

    async def _ensure_initialized(self) -> None:
        if not self._initialized:
            await self.initialize()

    @staticmethod
    def _extract_sources(tool_calls: List[Dict[str, Any]]) -> List[str]:
        """Collect unique RAG source references from tool call results."""
        sources: List[str] = []
        for tc in tool_calls:
            if tc.get("tool") == "rag_retrieve":
                for chunk in tc.get("result", {}).get("chunks", []):
                    src = chunk.get("source", "")
                    if src and src not in sources:
                        sources.append(src)
        return sources
