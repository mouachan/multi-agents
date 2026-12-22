from typing import Any, Callable, Optional

from nemoguardrails.actions import action
from nemoguardrails.actions.rail_outcome import RailOutcome
from nemoguardrails.http import HTTPClient
from nemoguardrails.library.hf_classifier.actions import hf_classifier_check_input, \
hf_classifier_check_output
from torch import AcceleratorError

# NeMo's hf_classifier_check_input / _output read the text from the context only (user_message,
# bot_message) and ignore a text argument: each window goes to the classifier in a copy of the
# context. The OpenShift AI 3.6 preconfigured injection guardrail passes text=window instead, so each
# of its "windows" classified the whole text again (3 windows = 3 times the text).


def _sliding_windows(text: str, window_size: int, overlap: int) -> list[str]:
    if len(text) <= window_size:
        return [text]
    windows = []
    step = window_size - overlap
    start = 0
    while start < len(text):
        windows.append(text[start: start + window_size])
        if start + window_size >= len(text):
            break
        start += step
    return windows


async def _check_windows(
        check: Callable,
        key: str,
        classifier: str,
        config: Any | None,
        context: Optional[dict],
        text: Optional[str],
        http_client: HTTPClient | None,
        window_size: int,
        overlap: int,
        max_windows: int,
        **kwargs,
) -> RailOutcome:
    if text is None:
        text = (context.get(key) or "") if context else ""

    retries = 0
    while True:
        try:
            # bounded check time (CPU classifier): only the first max_windows windows
            for window in _sliding_windows(text, window_size, overlap)[:max_windows]:
                window_context = {**(context or {}), key: window}
                result = await check(classifier, config, window_context, http_client=http_client, **kwargs)
                if result != RailOutcome.allow():
                    return result

            return RailOutcome.allow()
        except AcceleratorError as e:
            if retries >= 3:
                raise e
            window_size = window_size // 2
            overlap = overlap // 2
            retries += 1


@action()
async def hf_classifier_check_input_windowed(
        classifier: str,
        config: Any | None = None,
        context: Optional[dict] = None,
        text: Optional[str] = None,
        http_client: HTTPClient | None = None,
        window_size: int = 2500,
        overlap: int = 500,
        max_windows: int = 3,
        **kwargs,
) -> RailOutcome:
    return await _check_windows(hf_classifier_check_input, "user_message", classifier, config, context, text,
                                http_client, window_size, overlap, max_windows, **kwargs)


@action()
async def hf_classifier_check_output_windowed(
        classifier: str,
        config: Any | None = None,
        context: Optional[dict] = None,
        text: Optional[str] = None,
        http_client: HTTPClient | None = None,
        window_size: int = 2500,
        overlap: int = 500,
        max_windows: int = 3,
        **kwargs,
) -> RailOutcome:
    return await _check_windows(hf_classifier_check_output, "bot_message", classifier, config, context, text,
                                http_client, window_size, overlap, max_windows, **kwargs)
