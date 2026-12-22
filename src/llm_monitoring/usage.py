"""Converts provider token counts into Langfuse's non-overlapping usage buckets."""


def openai_usage(usage):
    """Chat Completions usage. OpenAI's prompt and completion counts include the details."""
    prompt = usage.prompt_tokens_details
    completion = usage.completion_tokens_details
    cached = (prompt.cached_tokens if prompt else 0) or 0
    reasoning = (completion.reasoning_tokens if completion else 0) or 0
    return {
        "input": usage.prompt_tokens - cached,
        "input_cached_tokens": cached,
        "output": usage.completion_tokens - reasoning,
        "output_reasoning_tokens": reasoning,
    }


def anthropic_usage(usage):
    """Messages usage. Anthropic's input_tokens already excludes cache reads and writes."""
    return {
        "input": usage.input_tokens,
        "cache_read_input_tokens": usage.cache_read_input_tokens or 0,
        "cache_creation_input_tokens": usage.cache_creation_input_tokens or 0,
        "output": usage.output_tokens,
    }
