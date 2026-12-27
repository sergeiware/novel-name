"""Frame vocabulary and traversal shared by the creative generators."""

import re
from collections import deque
from collections.abc import Iterable, Iterator
from typing import Any

from naming_engine.relevance import clean_seeds

WORD = re.compile(r"[a-z]+")


def round_robin[T](streams: Iterable[Iterable[T]]) -> Iterator[T]:
    pending = deque(map(iter, streams))
    while pending:
        stream = pending.popleft()
        for item in stream:
            pending.append(stream)
            yield item
            break


def frame_words(raw: Any) -> tuple[str, ...]:
    return tuple(word for word in clean_seeds(raw) if WORD.fullmatch(word))


def frame_domains(
    frame: dict[str, Any], defaults: dict[str, tuple[str, ...]]
) -> tuple[dict[str, tuple[str, ...]], set[str], set[str]]:
    excluded_domains = set(clean_seeds(frame.get("banned_surface_domains")))
    excluded_words = set(clean_seeds(frame.get("banned_words")))
    domains = frame.get("domains")
    lexicon = {
        str(domain).strip().lower(): frame_words(words)
        for domain, words in (defaults if domains is None else domains).items()
    }
    for domain in excluded_domains:
        excluded_words.update(lexicon.pop(domain, ()))
    lexicon = {
        domain: tuple(word for word in words if word not in excluded_words)
        for domain, words in lexicon.items()
    }
    return lexicon, excluded_domains, excluded_words
