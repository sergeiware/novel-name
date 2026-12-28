"""Industrial-scale multi-domain word corpus loader (50,000+ free local words)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from naming_engine.gates import DEFAULT_DOMAIN_ALLOWLIST
from naming_engine.index_snapshots import load_cached_frequency
from naming_engine.lexicon import cmu_entries, english

SYSTEM_WORDLIST_PATHS: tuple[Path, ...] = (
    Path("/usr/share/dict/words"),
    Path("/usr/share/dict/american-english"),
    Path("/usr/share/dict/linux.words"),
)


def _clean_word(raw: str) -> str | None:
    word = raw.strip().lower()
    if not word or not word.isalpha() or not word.isascii():
        return None
    return word


def build_industrial_corpus(
    *,
    words_override: Sequence[str] | None = None,
    cache_dir: Path | None = None,
    include_system_dict: bool = True,
    min_length: int = 3,
    max_length: int = 12,
) -> list[str]:
    """Return a deterministic deduplicated word list for large-scale sweeps.

    When *words_override* is supplied (for deterministic tests or custom lists),
    only those words are returned. Otherwise combines free local sources:
    domain allowlist, cached 50k English frequency list, CMU Pronouncing Dictionary,
    Open English WordNet noun lemmas, and system dictionary wordlists (50,000+ words).
    """
    seen: set[str] = set()
    ordered: list[str] = []

    def _add(raw: str) -> None:
        w = _clean_word(raw)
        if w is None or w in seen:
            return
        if not (min_length <= len(w) <= max_length):
            return
        seen.add(w)
        ordered.append(w)

    if words_override is not None:
        for raw in words_override:
            _add(raw)
        return ordered

    for term in sorted(DEFAULT_DOMAIN_ALLOWLIST):
        _add(term)

    freq = load_cached_frequency(cache_dir)
    if freq:
        for word, _rank in sorted(freq.items(), key=lambda kv: (kv[1], kv[0])):
            _add(word)

    cmu = cmu_entries()
    for word in sorted(cmu.keys()):
        _add(word)

    wn_en = english()
    for synset in wn_en.synsets(pos="n"):
        for lemma in synset.lemmas():
            _add(lemma)

    if include_system_dict:
        for path in SYSTEM_WORDLIST_PATHS:
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not line or line[0].isupper():
                    continue
                _add(line)
            break

    return ordered
