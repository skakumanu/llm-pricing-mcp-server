"""Token counting utilities using tiktoken."""
import logging
from typing import Optional


logger = logging.getLogger(__name__)

# cl100k_base is GPT-4's encoding and an approximation for every other model. Claude 4.7 and later make
# about 30% more tokens of the same text: see tokens_x() in cost_calculator.py.
_ENCODING_NAME = "cl100k_base"


def count_tokens(text: str) -> int:
    """Count tokens in text using the cl100k_base encoding."""
    try:
        import tiktoken
        enc = tiktoken.get_encoding(_ENCODING_NAME)
        return len(enc.encode(text))
    except Exception as e:
        logger.warning("tiktoken unavailable, falling back to word-count estimate: %s", e)
        return max(1, len(text.split()) * 4 // 3)


def compute_cache_savings(
    input_tokens: int,
    cost_per_input_token: float,
    cost_per_cached_input_token: Optional[float],
    cache_hit_ratio: float,
) -> float:
    """Return USD savings from prompt caching for one call.

    Uses the model's own published price for reused input. Before v1.94.0 this
    assumed one discount per provider (10% of the input price for every Claude
    model, while Fable 5.2's is 2.5%). A model with no published cached price
    gets no savings rather than a guessed one.
    """
    if cache_hit_ratio <= 0 or cost_per_cached_input_token is None:
        return 0.0
    # Both rates are already dollars-per-single-token.
    saved_per_token = max(0.0, cost_per_input_token - cost_per_cached_input_token)
    return round(cache_hit_ratio * input_tokens * saved_per_token, 8)
