"""Strict JSON decoding; never repair or normalize model output."""
import json

MAX_RESPONSE_BYTES=256_000

class _ObjectPairs(list):
    """Keep object members until duplicate keys can be checked with their path."""


def parse_response(text: str) -> object:
    """Parse the entire response, with exact object boundaries and no wrapper."""
    if type(text) is not str or not text.startswith("{") or not text.endswith("}"):
        raise ValueError("$: response must start with '{' and end with '}', with nothing outside")
    return parse_json(text)


def parse_json(text: str) -> object:
    """Parse one JSON value, including stage arrays, rejecting duplicate keys and constants."""
    if type(text) is not str:
        raise ValueError("$: expected JSON text")
    def reject_constant(value):
        raise ValueError(f"$: {value} is not a JSON number")

    try:
        raw = json.loads(text, object_pairs_hook=_ObjectPairs,
                         parse_constant=reject_constant)
    except json.JSONDecodeError as exc:
        raise ValueError(f"$: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc

    def unpack(value, path):
        if isinstance(value, _ObjectPairs):
            result = {}
            for key, item in value:
                child = f"{path}.{key}"
                if key in result:
                    raise ValueError(f"{child}: duplicate key")
                result[key] = unpack(item, child)
            return result
        if isinstance(value, list):
            return [unpack(item, f"{path}[{index}]") for index, item in enumerate(value)]
        return value

    return unpack(raw, "$")


async def candidate(provider, messages, **kwargs):
    message = await provider.chat(messages, **kwargs)
    raw = message.get('content') if type(message) is dict else None
    if type(raw) is not str or len(raw) > MAX_RESPONSE_BYTES:
        return None, ''
    try:
        if len(raw.encode('utf-8')) > MAX_RESPONSE_BYTES or message.get('tool_calls'):
            return None, ''
        data = parse_response(raw)
        # JSON escapes can decode to lone surrogates even when raw bytes were UTF-8.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, RecursionError):
        return None, raw
    return data, raw

