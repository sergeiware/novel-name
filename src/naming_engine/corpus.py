"""Industrial-scale multi-domain word and coinage corpus loader (50,000+ free local words)."""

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
    """Generate deterministic crisp clippings and 1-letter phonetic riffs with meanings."""
    source_roots = list(roots) if roots is not None else list(DEFAULT_COINAGE_ROOTS)
    seen: set[str] = set()
    out: list[tuple[str, str]] = []

    def _emit(word: str, meaning: str) -> None:
        w = _clean_word(word)
        if w is None or w in seen:
            return
        if not (min_length <= len(w) <= max_length):
            return
        seen.add(w)
        out.append((w, meaning))

    for root, gloss in source_roots:
        base = _clean_word(root)
        if base is None:
            continue
        if min_length <= len(base) <= max_length:
            _emit(base, f"domain root '{base}' ({gloss})")
        # Crisp 4-6 letter clippings + clean endings
        for cut in (4, 5, 6):
            if cut < len(base):
                stem = base[:cut]
                _emit(stem, f"clipping of '{base}' ({gloss})")
                if stem[-1] not in "aeiouy":
                    for end in _CLEAN_ENDINGS:
                        _emit(stem + end, f"coined from '{base}' ({gloss})")
        # Single-vowel riffs on short stems (e.g. bento -> binto style)
        short = base[:6] if len(base) > 6 else base
        for i, ch in enumerate(short):
            for src, dst in _VOWEL_SWAPS:
                if ch == src:
                    riffed = short[:i] + dst + short[i + 1 :]
                    if riffed != base:
                        _emit(riffed, f"phonetic riff of '{base}' ({gloss})")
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


def build_industrial_corpus_with_meanings(
    *,
    words_override: Sequence[str] | None = None,
    cache_dir: Path | None = None,
    include_system_dict: bool = True,
    include_coined: bool = True,
    extra_roots: Sequence[tuple[str, str]] | None = None,
    min_length: int = 3,
    max_length: int = 12,
) -> list[tuple[str, str]]:
    """Return deterministic (word, meaning_hint) pairs combining coined and dictionary words."""
    seen: set[str] = set()
    ordered: list[tuple[str, str]] = []

    def _add(raw: str, meaning: str = "") -> None:
        w = _clean_word(raw)
        if w is None or w in seen:
            return
        if not (min_length <= len(w) <= max_length):
            return
        seen.add(w)
        ordered.append((w, meaning))

    if words_override is not None:
        for raw in words_override:
            _add(raw)
        return ordered

    for term in sorted(DEFAULT_DOMAIN_ALLOWLIST):
        _add(term)

    if include_coined:
        roots = list(DEFAULT_COINAGE_ROOTS)
        if extra_roots:
            roots.extend(extra_roots)
        for coined, meaning in build_coined_candidates(roots):
            _add(coined, meaning)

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
