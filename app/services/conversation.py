import asyncio
import json
import logging
from collections.abc import AsyncIterator
from uuid import UUID

from app.core.config import settings
from app.exceptions.provider import LLMProviderError, LLMProviderTransientError
from app.exceptions.tool import (
    ToolExecutionError,
    ToolLoopLimitError,
    ToolNotFoundError,
)
from app.providers.llm import LLMProvider
from app.schemas.llm import (
    LLMMessage,
    LLMMessageRole,
    LLMRequest,
    LLMResponse,
    LLMStreamChunk,
    LLMUsage,
)
from app.schemas.message import MessageCreate, MessageRead
from app.schemas.tool import ToolCall
from app.services.chat import ChatService
from app.services.conversation_context import (
    ContextBuildResult,
    ConversationContextBuilder,
    estimate_message_tokens,
    estimate_tokens,
)
from app.services.conversation_summary import (
    ConversationSummaryService,
)
from app.services.message import MessageService
from app.services.rate_limit import RateLimitService
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


class ConversationOrchestratorService:
    MAX_TOOL_ITERATIONS = 3
    MAX_PROVIDER_RETRIES = 2

    def __init__(
        self,
        chat_service: ChatService,
        message_service: MessageService,
        provider: LLMProvider,
        tool_registry: ToolRegistry,
        context_builder: ConversationContextBuilder,
        summary_service: ConversationSummaryService,
        system_prompt: str,
        rate_limit_service: RateLimitService,
    ) -> None:
        self.chat_service = chat_service
        self.message_service = message_service
        self.provider = provider
        self.tool_registry = tool_registry
        self.context_builder = context_builder
        self.summary_service = summary_service
        self.system_prompt = system_prompt
        self.rate_limit_service = rate_limit_service

    async def _prepare_conversation(
        self,
        chat_id: UUID,
        user_id: UUID,
        content: str,
    ) -> ContextBuildResult:
        await self.chat_service.get_chat(
            chat_id=chat_id,
            user_id=user_id,
        )

        await self.message_service.create_user_message(
            chat_id=chat_id,
            user_id=user_id,
            data=MessageCreate(content=content),
        )

        messages = await self.message_service.get_llm_messages(
            chat_id=chat_id,
            user_id=user_id,
        )

        summary = await self.chat_service.get_summary(
            chat_id=chat_id,
            user_id=user_id,
        )

        return self.context_builder.build(
            messages=messages,
            system_prompt=self.system_prompt,
            summary=summary,
        )

    async def _update_summary_if_needed(
        self,
        *,
        chat_id: UUID,
        user_id: UUID,
        context: ContextBuildResult,
    ) -> ContextBuildResult:
        if not context.should_summarize:
            return context

        if not context.omitted_messages:
            return context

        existing_summary = await self.chat_service.get_summary(
            chat_id=chat_id,
            user_id=user_id,
        )

        new_summary = await self.summary_service.summarize(
            user_id=user_id,
            messages=context.omitted_messages,
            existing_summary=existing_summary,
        )

        if new_summary and new_summary != existing_summary:
            await self.chat_service.update_summary(
                chat_id=chat_id,
                user_id=user_id,
                summary=new_summary,
            )
        else:
            new_summary = existing_summary

        # Rebuild context using the latest summary.
        messages = await self.message_service.get_llm_messages(
            chat_id=chat_id,
            user_id=user_id,
        )

        return self.context_builder.build(
            messages=messages,
            system_prompt=self.system_prompt,
            summary=new_summary,
        )

    async def _execute_tool_call(
        self,
        tool_call: ToolCall,
    ) -> str:
        tool = self.tool_registry.get(tool_call.tool_name)

        if tool is None:
            logger.error("Tool not found", extra={"tool_name": tool_call.tool_name})
            raise ToolNotFoundError()

        try:
            result = await tool.execute(tool_call.arguments)
        except Exception as ex:
            logger.exception(
                "Tool execution failed", extra={"tool_name": tool_call.tool_name}
            )
            raise ToolExecutionError() from ex

        return result.content

    async def _generate_with_retry(self, request: LLMRequest) -> LLMResponse:
        for attempt in range(self.MAX_PROVIDER_RETRIES + 1):
            try:
                return await self.provider.generate(request=request)
            except LLMProviderTransientError:
                logger.warning(
                    "Transient LLM provider error",
                    extra={
                        "attempt": attempt + 1,
                        "max_attempts": self.MAX_PROVIDER_RETRIES + 1,
                    },
                )

                if attempt >= self.MAX_PROVIDER_RETRIES:
                    raise

                await asyncio.sleep(2**attempt)
            except LLMProviderError:
                logger.exception("LLM provider error")
                raise

        raise LLMProviderError(message="LLM provider retry loop ended unexpectedly.")

    async def _generate_with_tools(
        self,
        *,
        user_id: UUID,
        context: ContextBuildResult,
    ) -> LLMResponse:
        conversation = list(context.messages)
        tools = self.tool_registry.definitions()

        for _ in range(self.MAX_TOOL_ITERATIONS):
            request = LLMRequest(messages=conversation, tools=tools)

            estimated_input_tokens = sum(
                estimate_message_tokens(message) for message in conversation
            )

            reservation = await self.rate_limit_service.check_cost_token_limit(
                user_id=user_id,
                input_tokens=estimated_input_tokens,
                max_output_tokens=settings.ai.max_output_tokens,
            )

            try:
                response = await self._generate_with_retry(request=request)
            except Exception:
                await self.rate_limit_service.release_usage(
                    user_id=user_id, reservation=reservation
                )
                raise

            input_tokens, output_tokens = self._resolve_usage(
                response=response, input_tokens=estimated_input_tokens
            )

            await self.rate_limit_service.record_provider_usage(
                user_id=user_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                reservation=reservation,
            )

            if not response.tool_calls:
                return response

            # Preserve the model's tool-call decision
            # inside the in-memory conversation.
            conversation.append(
                LLMMessage(
                    role=LLMMessageRole.ASSISTANT,
                    content=response.content or "",
                    tool_calls=response.tool_calls,
                )
            )

            for tool_call in response.tool_calls:
                result = await self._execute_tool_call(tool_call=tool_call)

                conversation.append(
                    LLMMessage(
                        role=LLMMessageRole.TOOL,
                        content=result,
                        tool_name=tool_call.tool_name,
                        tool_call_id=tool_call.id,
                    )
                )

        raise ToolLoopLimitError()

    def _resolve_usage(
        self, response: LLMResponse, input_tokens: int
    ) -> tuple[int, int]:
        if response.usage is not None:
            return (response.usage.input_tokens, response.usage.output_tokens)

        output_tokens = estimate_tokens(response.content or "")

        return input_tokens, output_tokens

    async def send_message(
        self,
        chat_id: UUID,
        user_id: UUID,
        content: str,
    ) -> MessageRead:
        await self.rate_limit_service.consume_request(user_id=user_id)

        context = await self._prepare_conversation(
            chat_id=chat_id,
            user_id=user_id,
            content=content,
        )

        context = await self._update_summary_if_needed(
            chat_id=chat_id,
            user_id=user_id,
            context=context,
        )

        try:
            response = await self._generate_with_tools(
                user_id=user_id,
                context=context,
            )
        except Exception:
            logger.exception(
                "Conversation generation failed",
                extra={"chat_id": str(chat_id), "user_id": str(user_id)},
            )
            raise

        if not response.content:
            raise LLMProviderError()

        return await self.message_service.create_assistant_message(
            chat_id=chat_id,
            user_id=user_id,
            content=response.content,
        )

    def _sse_event(self, data: str) -> str:
        lines = data.splitlines() or [""]
        return "".join(f"data: {line}\n" for line in lines) + "\n"

    def _sse_error(self, code: str, message: str) -> str:
        payload = json.dumps({"error": {"code": code, "message": message}})

        return f"event: error\ndata: {payload}\n\n"

    async def _stream_with_retry(
        self, request: LLMRequest
    ) -> AsyncIterator[LLMStreamChunk]:
        for attempt in range(self.MAX_PROVIDER_RETRIES + 1):
            started = False

            try:
                async for chunk in self.provider.generate_stream(request):
                    started = True
                    yield chunk

                return

            except LLMProviderTransientError:
                if started or attempt >= self.MAX_PROVIDER_RETRIES:
                    raise

                logger.warning(
                    "Transient streaming provider error", extra={"attempt": attempt + 1}
                )

                await asyncio.sleep(2**attempt)

    async def stream_message(
        self,
        chat_id: UUID,
        user_id: UUID,
        content: str,
    ) -> AsyncIterator[str]:
        await self.rate_limit_service.consume_request(user_id=user_id)

        context = await self._prepare_conversation(
            chat_id=chat_id,
            user_id=user_id,
            content=content,
        )

        context = await self._update_summary_if_needed(
            chat_id=chat_id,
            user_id=user_id,
            context=context,
        )

        reservation = await self.rate_limit_service.check_cost_token_limit(
            user_id=user_id,
            input_tokens=context.estimated_tokens,
            max_output_tokens=settings.ai.max_output_tokens,
        )

        provider_usage: LLMUsage | None = None
        buffer: list[str] = []

        try:
            async for chunk in self._stream_with_retry(
                request=LLMRequest(
                    messages=context.messages,
                    tools=self.tool_registry.definitions(),
                ),
            ):
                if chunk.content:
                    buffer.append(chunk.content)
                    yield self._sse_event(chunk.content)

                if chunk.usage is not None:
                    provider_usage = chunk.usage

        except asyncio.CancelledError:
            await self.rate_limit_service.release_usage(
                user_id=user_id, reservation=reservation
            )

            logger.info(
                "AI stream cancelled by client",
                extra={"chat_id": str(chat_id), "user_id": str(user_id)},
            )
            raise
        except LLMProviderTransientError as ex:
            await self.rate_limit_service.release_usage(
                user_id=user_id, reservation=reservation
            )

            logger.exception(
                "AI streaming failed",
                extra={"chat_id": str(chat_id), "user_id": str(user_id)},
            )
            yield self._sse_error(code=ex.code, message=ex.message)
            return

        except LLMProviderError as ex:
            await self.rate_limit_service.release_usage(
                user_id=user_id, reservation=reservation
            )
            yield self._sse_error(code=ex.code, message=ex.message)
            return

        except Exception:
            await self.rate_limit_service.release_usage(
                user_id=user_id, reservation=reservation
            )

            logger.exception(
                "Unexpected streaming error",
                extra={"chat_id": str(chat_id), "user_id": str(user_id)},
            )

            yield self._sse_error(
                code="AI_STREAM_ERROR",
                message="The AI response stream was interrupted.",
            )
            return

        if not buffer:
            await self.rate_limit_service.release_usage(
                user_id=user_id, reservation=reservation
            )
            yield self._sse_error(
                code="AI_EMPTY_RESPONSE",
                message="The AI provider returned an empty response.",
            )
            return

        final_content = "".join(buffer)

        if not final_content:
            await self.rate_limit_service.release_usage(
                user_id=user_id, reservation=reservation
            )
            logger.error(
                "AI stream completed without content",
                extra={"chat_id": str(chat_id), "user_id": str(user_id)},
            )

            yield self._sse_error(
                code="AI_EMPTY_RESPONSE",
                message="The AI provider returned an empty response.",
            )
            return

        if provider_usage is not None:
            input_tokens = provider_usage.input_tokens
            output_tokens = provider_usage.output_tokens
        else:
            input_tokens = context.estimated_tokens
            output_tokens = estimate_tokens(final_content)

        await self.rate_limit_service.record_provider_usage(
            user_id=user_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            reservation=reservation,
        )

        await self.message_service.create_assistant_message(
            chat_id=chat_id,
            user_id=user_id,
            content=final_content,
        )
