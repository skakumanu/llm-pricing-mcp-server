"""How big small models are, so people can compare them as a group (v1.114.0).

A size is the total number of parameters: the whole model has to fit in memory, also when only part
of it works on each word. There is no agreed limit for "small". Fifteen billion keeps Phi-4, which
Microsoft itself calls a small language model.

Hand-maintained, like ``model_access.py``: every size was read on the maker's own page, never taken
from the model's name. Names mislead: ``gemma-4-E4B`` holds 8 billion parameters. A model with no
entry is *not recorded*, which does not mean it is large. Only models up to ``SMALL_MAX_BILLION`` are
entered. A released model's size doesn't change, so entries have no expiry date. The weekly
newest-models check warns when a listed name looks small and has no entry.
"""
import re
from dataclasses import dataclass
from typing import Any, Iterable, List, Optional, Tuple

from src.models.pricing import SMALL_MAX_BILLION, ModelSize
from src.services.model_names import names_same_model, strip_host

_HF = "https://huggingface.co/"
_READ_ON = "2026-12-26"

# A lower-precision copy of a model has the same number of parameters.
_PRECISION = re.compile(r"-fp(?:8|16)(?=-|$)")
# "-8b", "_3b", "3.7b": what a name claims, used only to spot models that still need an entry.
_NAMED_SIZE = re.compile(r"(?<![a-z0-9.])(\d+(?:\.\d+)?)b(?![a-z0-9])")


@dataclass(frozen=True)
class SizeEntry:
    billions: float
    models: Tuple[str, ...]  # the names it is sold under, without the host
    source: str
    read_on: str = _READ_ON


def _hf(billions: float, repo: str, *names: str) -> SizeEntry:
    """A size read from the parameter count on the maker's Hugging Face page."""
    return SizeEntry(billions=billions, models=names, source=_HF + repo)


ENTRIES: Tuple[SizeEntry, ...] = (
    # Meta
    _hf(1.2, "meta-llama/Llama-3.2-1B-Instruct", "llama-3.2-1b"),
    _hf(3.2, "meta-llama/Llama-3.2-3B-Instruct", "llama-3.2-3b"),
    _hf(8.0, "meta-llama/Meta-Llama-3-8B-Instruct", "llama-3-8b"),
    _hf(8.0, "meta-llama/Llama-3.1-8B-Instruct", "llama-3.1-8b", "llama-3-1-8b", "llama3.1-8b", "llama3-1-8b"),
    _hf(10.7, "meta-llama/Llama-3.2-11B-Vision-Instruct", "llama-3.2-11b", "llama-3.2-11b-vision"),
    _hf(8.0, "meta-llama/Llama-Guard-3-8B", "llama-guard-3-8b"),
    _hf(12.0, "meta-llama/Llama-Guard-4-12B", "llama-guard-4-12b"),
    # Mistral AI
    _hf(7.2, "mistralai/Mistral-7B-Instruct-v0.1", "mistral-7b-instruct-v0.1"),
    _hf(7.2, "mistralai/Mistral-7B-Instruct-v0.2", "mistral-7b-instruct-v0.2"),
    _hf(7.2, "mistralai/Mistral-7B-Instruct-v0.3", "mistral-7b"),  # also covers every other version
    _hf(8.0, "mistralai/Ministral-8B-Instruct-2410", "ministral-8b"),
    _hf(12.2, "mistralai/Mistral-Nemo-Instruct-2407", "mistral-nemo"),
    _hf(12.4, "mistralai/Pixtral-12B-2409", "pixtral-12b"),
    # Alibaba Qwen
    _hf(4.0, "Qwen/Qwen3-4B", "qwen3-4b"),
    _hf(8.2, "Qwen/Qwen3-8B", "qwen3-8b"),
    _hf(14.8, "Qwen/Qwen3-14B", "qwen3-14b", "qwen-3-14b"),
    _hf(8.8, "Qwen/Qwen3-VL-8B-Instruct", "qwen3-vl-8b"),
    _hf(9.7, "Qwen/Qwen3.5-9B", "qwen3.5-9b"),
    _hf(7.6, "Qwen/Qwen2.5-7B-Instruct", "qwen2.5-7b"),
    _hf(7.6, "Qwen/Qwen2.5-Coder-7B-Instruct", "qwen2.5-coder-7b"),
    _hf(8.3, "Qwen/Qwen2-VL-7B-Instruct", "qwen2-vl-7b"),
    # Google
    _hf(9.2, "google/gemma-2-9b-it", "gemma-2-9b", "gemma-2-9b-it"),
    _hf(4.3, "google/gemma-3-4b-it", "gemma-3-4b", "gemma-3-4b-it"),
    _hf(12.2, "google/gemma-3-12b-it", "gemma-3-12b", "gemma-3-12b-it"),
    _hf(8.0, "google/gemma-4-E4B-it", "gemma-4-e4b", "gemma-4-e4b-it"),
    # Microsoft
    _hf(3.8, "microsoft/Phi-3.5-mini-instruct", "phi-3.5-mini"),
    _hf(14.7, "microsoft/phi-4", "phi-4"),
    # DeepSeek
    _hf(8.2, "deepseek-ai/DeepSeek-R1-0528-Qwen3-8B", "deepseek-r1-0528-qwen3-8b"),
    _hf(14.8, "deepseek-ai/DeepSeek-R1-Distill-Qwen-14B", "deepseek-r1-distill-qwen-14b"),
    _hf(3.3, "deepseek-ai/DeepSeek-OCR", "deepseek-ocr"),
    _hf(3.4, "deepseek-ai/DeepSeek-OCR-2", "deepseek-ocr-2"),
    # NVIDIA
    _hf(8.9, "nvidia/NVIDIA-Nemotron-Nano-9B-v2", "nvidia-nemotron-nano-9b-v2"),
    _hf(4.3, "nvidia/Nemotron-3.5-Content-Safety", "nemotron-content-safety-3.5"),
    # Salesforce
    _hf(8.0, "Salesforce/Llama-xLAM-2-8b-fc-r", "xlam-2-8b-fc-r"),
    _hf(7.0, "Salesforce/xgen-7b-8k-inst", "xgen-7b-8k"),
    SizeEntry(7.0, ("codegen25-7b",), "https://www.salesforce.com/blog/codegen25/"),
    # Others
    _hf(8.3, "allenai/olmOCR-7B-0725", "olmocr-7b"),
    _hf(7.2, "HuggingFaceH4/zephyr-7b-beta", "zephyr-7b-beta"),
    _hf(8.0, "NousResearch/Hermes-2-Pro-Llama-3-8B", "hermes-2-pro-llama-3-8b"),
    _hf(8.0, "Sao10K/L3-8B-Lunaris-v1", "l3-8b-lunaris"),
    _hf(8.0, "Sao10K/L3-8B-Stheno-v3.2", "l3-8b-stheno-v3.2"),
    _hf(8.7, "openbmb/MiniCPM-V-4_5", "minicpm-v-4_5"),
    _hf(1.0, "PaddlePaddle/PaddleOCR-VL", "paddleocr-vl"),
    # AutoGLM's page counts wrongly (934 thousand). It says the design is identical to this model's.
    _hf(10.3, "zai-org/GLM-4.1V-9B-Thinking", "autoglm-phone-9b-multilingual"),
)

# Read too, but the maker's own pages state no size: Ministral 3B is the October 2024 model.
NOT_STATED = ("ministral-3b", "mythomax-l2-13b")


def find_size(model_name: str) -> Optional[SizeEntry]:
    """The entry for this model, whatever host, date or precision its name carries."""
    name = _PRECISION.sub("", strip_host(model_name))
    for entry in ENTRIES:
        if any(names_same_model(name, m) for m in entry.models):
            return entry
    return None


def attach_sizes(models: Iterable) -> None:
    """Set ``size`` on every model the table covers."""
    for m in models:
        entry = find_size(m.model_name)
        if entry is not None:
            m.size = ModelSize(billion_parameters=entry.billions, source=entry.source, read_on=entry.read_on)


def within_size(model, max_billion: float) -> bool:
    """True when the model's size is recorded and at most ``max_billion``. An unrecorded size never fits."""
    size = getattr(model, "size", None)
    return size is not None and size.billion_parameters <= max_billion


def parse_max_size(value: Any) -> Optional[float]:
    """A tool's ``max_size_billion`` argument as a number, or None when it was not given."""
    if value is None or value == "":
        return None
    limit = float(value)
    if not 0 < limit <= SMALL_MAX_BILLION:
        raise ValueError(
            f"max_size_billion must be above 0 and at most {SMALL_MAX_BILLION}: "
            "sizes are recorded for small models only"
        )
    return limit


def unrecorded_small_names(names: Iterable[str]) -> List[str]:
    """Listed names that claim a small size but were never looked up, so someone can read the maker's page."""
    found = set()
    for name in names:
        own = strip_host(name)
        claimed = [float(n) for n in _NAMED_SIZE.findall(own)]
        if claimed and max(claimed) <= SMALL_MAX_BILLION and own not in NOT_STATED and find_size(name) is None:
            found.add(own)
    return sorted(found)
