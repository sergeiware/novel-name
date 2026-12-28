"""Industrial-scale multi-domain word and coinage corpus loader (50,000+ free local words)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from naming_engine.gates import DEFAULT_DOMAIN_ALLOWLIST
from naming_engine.index_snapshots import load_cached_frequency
from naming_engine.lexicon import cmu_entries, english

if TYPE_CHECKING:
    from naming_engine.storage.adapter import StorageAdapter

SYSTEM_WORDLIST_PATHS: tuple[Path, ...] = (
    Path("/usr/share/dict/words"),
    Path("/usr/share/dict/american-english"),
    Path("/usr/share/dict/linux.words"),
)

# Dignified structural, physics, condensed-matter, alignment, and craft roots for coined variants.
DEFAULT_COINAGE_ROOTS: tuple[tuple[str, str], ...] = (
    ("lattice", "crystalline ordered grid"),
    ("stratum", "layered foundational bed"),
    ("mantle", "protective structural shell"),
    ("fulcrum", "pivot point of leverage"),
    ("conduit", "directed channel or guide"),
    ("bastion", "fortified core structure"),
    ("plinth", "solid architectural base"),
    ("truss", "load-bearing structural frame"),
    ("stator", "stationary core of a rotary machine"),
    ("quorum", "aligned consensus threshold"),
    ("valence", "combining capacity and bond strength"),
    ("vector", "directed magnitude and alignment"),
    ("tensor", "multilinear shared-state object"),
    ("phonon", "collective lattice vibration quantum"),
    ("magnon", "collective spin-wave quasiparticle"),
    ("spinon", "spin-carrying quasiparticle"),
    ("phason", "quasicrystal phase-mode excitation"),
    ("polaron", "coupled charge-lattice quasiparticle"),
    ("soliton", "self-reinforcing solitary wave"),
    ("roton", "superfluid rotational excitation"),
    ("caliper", "precision measuring gauge"),
    ("vernier", "fine alignment scale"),
    ("capstan", "rotating tension winch"),
    ("corbel", "structural load bracket"),
    ("trestle", "modular support frame"),
    ("caisson", "watertight foundation chamber"),
    ("ballast", "stabilizing core weight"),
    ("keelson", "longitudinal structural spine"),
    ("tenon", "interlocking joinery tongue"),
    ("mortise", "precision joinery recess"),
    ("ferrule", "reinforcing metal collar"),
    ("heddle", "loom warp-alignment eye"),
    ("spindle", "central rotating axis"),
    ("mandrel", "core shaft for shaping work"),
    ("cadence", "rhythmic coordinated pulse"),
    ("canton", "autonomous modular division"),
    ("foundry", "precision casting workshop"),
    ("atrium", "central shared court"),
    ("chassis", "modular structural base frame"),
    ("cohere", "bind into a unified state"),
    ("matrix", "enclosing formative substrate"),
    ("vertex", "converging structural point"),
    ("nexus", "central connecting link"),
    ("synapse", "signal-bridging junction"),
    ("datum", "fixed reference baseline"),
    ("meridian", "primary alignment arc"),
    ("azimuth", "directional bearing angle"),
    ("gantry", "overhead modular bridge frame"),
    ("baffle", "flow-directing plate"),
    ("coupler", "precision linking fitting"),
)

_VOWEL_SWAPS: tuple[tuple[str, str], ...] = (
    ("e", "i"),
    ("i", "e"),
    ("o", "a"),
    ("a", "o"),
    ("u", "o"),
)
_CLEAN_ENDINGS: tuple[str, ...] = ("a", "o", "i", "ta", "to", "st", "on", "is")


def _clean_word(raw: str) -> str | None:
    word = raw.strip().lower()
    if not word or not word.isalpha() or not word.isascii():
        return None
    return word


def build_coined_candidates(
    roots: Sequence[tuple[str, str]] | None = None,
    *,
    min_length: int = 4,
    max_length: int = 7,
) -> list[tuple[str, str]]:
    """Generate deterministic two-root blends (no lazy 1-letter swaps or single-root riffs)."""
    source_roots = list(roots) if roots is not None else list(DEFAULT_COINAGE_ROOTS)
    cleaned_roots: list[tuple[str, str]] = []
    for root, gloss in source_roots:
        base = _clean_word(root)
        if base is not None and len(base) >= 4:
            cleaned_roots.append((base, gloss))

    seen: set[str] = set()
    used_pairs: set[tuple[str, str]] = set()
    out: list[tuple[str, str]] = []

    def _emit(word: str, meaning: str) -> None:
        w = _clean_word(word)
        if w is None or w in seen:
            return
        if not (min_length <= len(w) <= max_length):
            return
        seen.add(w)
        out.append((w, meaning))

    # Clear two-root blends only (prefix of root A + suffix of root B), max 1 per root pair.
    for i, (r1, g1) in enumerate(cleaned_roots):
        prefix = r1[:3]
        for j, (r2, g2) in enumerate(cleaned_roots):
            if i == j or r1[:3] == r2[:3]:
                continue
            pair = (r1, r2)
            if pair in used_pairs:
                continue
            suffix = r2[-3:]
            blend = prefix + suffix
            # Require at least one vowel and no awkward triple consonants at the seam.
            if (
                min_length <= len(blend) <= max_length
                and any(c in "aeiouy" for c in blend)
                and prefix[-1] != suffix[0]
                and (prefix[-1] in "aeiouy" or suffix[0] in "aeiouy")
            ):
                used_pairs.add(pair)
                _emit(blend, f"blend of '{r1}' ({g1}) + '{r2}' ({g2})")
    return out


def build_industrial_corpus(
    *,
    words_override: Sequence[str] | None = None,
    cache_dir: Path | None = None,
    include_system_dict: bool = True,
    include_coined: bool = True,
    extra_roots: Sequence[tuple[str, str]] | None = None,
    min_length: int = 3,
    max_length: int = 12,
) -> list[str]:
    """Return a deterministic deduplicated word + coinage list for large-scale sweeps."""
    return [
        w
        for w, _ in build_industrial_corpus_with_meanings(
            words_override=words_override,
            cache_dir=cache_dir,
            include_system_dict=include_system_dict,
            include_coined=include_coined,
            extra_roots=extra_roots,
            min_length=min_length,
            max_length=max_length,
        )
    ]


def _interleave_by_source(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Round-robin lexical_corpus rows by (source, language) so no single dump dominates sweeps."""
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        key = (str(row.get("source") or ""), str(row.get("language") or ""))
        buckets.setdefault(key, []).append(row)
    keys = sorted(buckets.keys())
    out: list[dict[str, Any]] = []
    idx = 0
    while keys:
        next_keys: list[tuple[str, str]] = []
        for k in keys:
            bucket = buckets[k]
            if idx < len(bucket):
                out.append(bucket[idx])
                if idx + 1 < len(bucket):
                    next_keys.append(k)
        keys = next_keys
        idx += 1
    return out


def build_industrial_corpus_with_provenance(
    *,
    words_override: Sequence[str] | None = None,
    cache_dir: Path | None = None,
    include_system_dict: bool = True,
    include_coined: bool = True,
    extra_roots: Sequence[tuple[str, str]] | None = None,
    store: StorageAdapter | None = None,
    languages: Sequence[str] | None = None,
    fields: Sequence[str] | None = None,
    min_length: int = 3,
    max_length: int = 12,
) -> list[dict[str, Any]]:
    """Return deduplicated corpus records with meaning, language, field, source, and roots."""
    seen: set[str] = set()
    ordered: list[dict[str, Any]] = []

    def _add(
        raw: str,
        *,
        meaning: str = "",
        source: str = "industrial_sweep",
        language: str = "en",
        field: str = "general",
        license_name: str = "",
        sound_spelling: str = "",
        roots_json: dict[str, Any] | None = None,
    ) -> None:
        w = _clean_word(raw)
        if w is None or w in seen:
            return
        if not (min_length <= len(w) <= max_length):
            return
        seen.add(w)
        ordered.append(
            {
                "word": w,
                "meaning": meaning,
                "source": source,
                "language": language,
                "field": field,
                "license": license_name,
                "sound_spelling": sound_spelling,
                "roots_json": dict(roots_json or {}),
            }
        )

    if words_override is not None:
        for raw in words_override:
            _add(raw)
        return ordered

    if store is not None:
        db_rows = store.iter_lexical_corpus(
            languages=list(languages) if languages else None,
            fields=list(fields) if fields else None,
            include_coined=include_coined,
        )
        for row in _interleave_by_source(db_rows):
            _add(
                str(row.get("word") or ""),
                meaning=str(row.get("meaning") or ""),
                source=str(row.get("source") or "lexical_corpus"),
                language=str(row.get("language") or "en"),
                field=str(row.get("field") or "general"),
                license_name=str(row.get("license") or ""),
                sound_spelling=str(row.get("sound_spelling") or ""),
                roots_json=row.get("roots_json") or {},
            )

    for term in sorted(DEFAULT_DOMAIN_ALLOWLIST):
        _add(term, source="domain_allowlist")

    if include_coined:
        roots = list(DEFAULT_COINAGE_ROOTS)
        if extra_roots:
            roots.extend(extra_roots)
        for coined, meaning in build_coined_candidates(roots):
            _add(coined, meaning=meaning, source="coined", license_name="derived")

    freq = load_cached_frequency(cache_dir)
    if freq:
        for word, _rank in sorted(freq.items(), key=lambda kv: (kv[1], kv[0])):
            _add(word, source="frequency_list")

    cmu = cmu_entries()
    for word in sorted(cmu.keys()):
        _add(word, source="cmudict")

    wn_en = english()
    for synset in wn_en.synsets(pos="n"):
        for lemma in synset.lemmas():
            _add(lemma, source="oewn", license_name="CC-BY-4.0")

    if include_system_dict:
        for path in SYSTEM_WORDLIST_PATHS:
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not line or line[0].isupper():
                    continue
                _add(line, source="system_dict")
            break

    return ordered


_INFLECTION_GLOSS_MARKERS: tuple[str, ...] = (
    "plural of ",
    "inflection of ",
    "subjunctive",
    "indicative",
    "participle of ",
    "genitive",
    "dative",
    "accusative",
    "connegative",
    "first-person",
    "second-person",
    "third-person",
    "past tense of ",
    "feminine of ",
    "masculine of ",
    "imperative of ",
    "conjugation of ",
    "declension of ",
    "alternative spelling of ",
    "alternative form of ",
    "obsolete spelling of ",
    "misspelling of ",
    "diminutive of ",
    "augmentative of ",
)


def is_inflection_gloss(meaning: str) -> bool:
    """Return True when a dictionary gloss describes a grammatical form-of/inflection."""
    low = meaning.strip().lower()
    if not low:
        return False
    return any(marker in low for marker in _INFLECTION_GLOSS_MARKERS)


def prerank_corpus_for_brief(
    entries: Sequence[dict[str, Any]],
    *,
    brief_tokens: Sequence[str],
) -> list[dict[str, Any]]:
    """Drop grammatical inflections and rank corpus entries by brief-keyword overlap."""
    token_set = {t.strip().lower() for t in brief_tokens if len(t.strip()) >= 3}
    filtered: list[dict[str, Any]] = []
    for entry in entries:
        meaning = str(entry.get("meaning") or "")
        if is_inflection_gloss(meaning):
            continue
        filtered.append(entry)
    if not token_set:
        return filtered

    import re

    word_re = re.compile(r"[a-z]{3,}")

    def _rank_key(entry: dict[str, Any]) -> tuple[int, int, int, str]:
        w = str(entry.get("word") or "")
        text = f"{w} {entry.get('field') or ''} {entry.get('meaning') or ''}".lower()
        hits = len(token_set.intersection(word_re.findall(text)))
        src = str(entry.get("source") or "")
        src_bonus = (
            2 if src in ("domain_allowlist", "wikipedia:glossary") else (1 if src == "oewn" else 0)
        )
        len_bonus = 1 if 4 <= len(w) <= 7 else 0
        return (-hits, -src_bonus, -len_bonus, w)

    filtered.sort(key=_rank_key)
    return filtered


def build_industrial_corpus_with_meanings(
    *,
    words_override: Sequence[str] | None = None,
    cache_dir: Path | None = None,
    include_system_dict: bool = True,
    include_coined: bool = True,
    extra_roots: Sequence[tuple[str, str]] | None = None,
    store: StorageAdapter | None = None,
    min_length: int = 3,
    max_length: int = 12,
) -> list[tuple[str, str]]:
    """Return deterministic (word, meaning_hint) pairs combining coined and dictionary words."""
    rows = build_industrial_corpus_with_provenance(
        words_override=words_override,
        cache_dir=cache_dir,
        include_system_dict=include_system_dict,
        include_coined=include_coined,
        extra_roots=extra_roots,
        store=store,
        min_length=min_length,
        max_length=max_length,
    )
    return [(r["word"], r["meaning"]) for r in rows]
